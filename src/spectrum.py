"""Offline spectral estimates on one auditable continuous run per selection."""

import numpy as np
from scipy import signal


def waveform(track, budget=1400, start=None, end=None):
    """Retain extrema of each axis per display bucket, with explicit breaks."""
    t, xyz = track.t, track.xyz
    source_ids = None
    if start is not None and end is not None:
        source_ids = np.flatnonzero((t >= start) & (t <= end))
        t, xyz = t[source_ids], xyz[source_ids]
    n = len(t)
    if n == 0:
        return []
    step = max(1, int(np.ceil(n / budget)))
    if step == 1:
        ids = np.arange(n)
    else:
        count = n // step
        blocks = xyz[: count * step].reshape(count, step, 3)
        base = np.arange(count)[:, None] * step
        ids = np.unique(
            np.r_[
                0,
                (base + blocks.argmin(axis=1)).ravel(),
                (base + blocks.argmax(axis=1)).ravel(),
                np.arange(count * step, n),
                n - 1,
            ]
        )
    segments = np.searchsorted(
        track.breaks, ids if source_ids is None else source_ids[ids], side="right"
    )
    data = np.column_stack((t[ids], xyz[ids])).tolist()
    # Insert a separator even when display reduction skips the exact boundary.
    edges = np.flatnonzero(np.diff(segments)) + 1
    for i in edges[::-1]:
        data.insert(i, [data[i][0], None, None, None])
    return data


def welch_density(x, fs, length, overlap):
    """Group whole Welch windows to keep SciPy's strided view valid on wasm32."""
    hop = length - overlap
    count = 1 + (len(x) - length) // hop
    # SciPy constructs a unit-stride view before subsampling the starts by hop.
    # Bound its logical size, even though the view itself shares the input.
    bytes_per_start = length * x.shape[1] * x.itemsize
    max_starts = (1 << 30) // bytes_per_start
    batch = max(1, 1 + (max_starts - 1) // hop)
    total = None
    for first in range(0, count, batch):
        size = min(batch, count - first)
        stop = (first + size - 1) * hop + length
        freq, power = signal.welch(
            x[first * hop : stop],
            fs=fs,
            window="hann",
            nperseg=length,
            noverlap=overlap,
            detrend="constant",
            scaling="density",
            axis=0,
        )
        if size == count:
            return freq, power, count
        if total is None:
            total = np.zeros_like(power)
        total += size * power
    return freq, total / count, count


def estimate(track, start, end, method="welch", nperseg=1024, overlap=0.5):
    if not np.isfinite([start, end, overlap]).all() or end <= start:
        raise ValueError("分析时间必须为有限值，且起点小于终点")
    if (
        method not in ("fft", "welch")
        or not 8 <= nperseg <= 1048576
        or not 0 <= overlap < 1
    ):
        raise ValueError("无效的频谱参数")
    t = track.t
    ids = np.flatnonzero((t >= start) & (t <= end))
    out = dict(
        selected=len(ids),
        used=0,
        intervals=0,
        windows=0,
        notes=[],
        fs=None,
        used_range=None,
        resampled=False,
    )
    if not ids.size:
        return dict(out, error="选区内没有有效样本")
    cut = np.flatnonzero((np.diff(ids) != 1) | np.isin(ids[1:], track.breaks)) + 1
    edges = np.r_[0, cut, len(ids)]
    pos = int(np.argmax(np.diff(edges)))
    run = ids[edges[pos] : edges[pos + 1]]
    out.update(intervals=len(edges) - 1, longest=len(run))
    if cut.size:
        out["notes"].append(f"选区被分为 {len(edges) - 1} 段，采用最长连续片段")
    minimum = nperseg if method == "welch" else 8
    if len(run) < minimum:
        return dict(out, error=f"最长连续片段仅 {len(run)} 点，需要至少 {minimum} 点")
    x = track.xyz[run].astype(float)
    t = t[run]
    fs = (len(t) - 1) / (t[-1] - t[0])
    out.update(fs=fs, used=len(t), used_range=[t[0], t[-1]])
    uniform = np.linspace(t[0], t[-1], len(t))
    if np.max(abs(t - uniform)) * fs > 1e-5:
        x = np.column_stack([np.interp(uniform, t, y) for y in x.T])
        out["resampled"] = True
        out["notes"].append("连续片段内已线性重采样")
    if method == "fft":
        window = signal.windows.hann(len(t), sym=False)
        values = (
            np.abs(np.fft.rfft((x - x.mean(axis=0)) * window[:, None], axis=0))
            / window.sum()
        )
        values[1 : (-1 if len(t) % 2 == 0 else None)] *= 2
        freq = np.fft.rfftfreq(len(t), 1 / fs)
        out["windows"] = 1
    else:
        noverlap = int(nperseg * overlap)
        freq, values, out["windows"] = welch_density(x, fs, nperseg, noverlap)
        # scipy discards a trailing partial Welch window. Report actual support.
        used = nperseg + (out["windows"] - 1) * (nperseg - noverlap)
        out.update(used=used, used_range=[uniform[0], uniform[used - 1]])
        if out["windows"] == 1:
            out["notes"].append("仅 1 个 Welch 窗，估计方差较大")
    return dict(out, freq=freq.tolist(), values=values.T.tolist(), df=float(freq[1]))


def peak_stats(freq, values, target, radius, method):
    """Select highest interior local maximum; use flanking median as reference."""
    f, y = np.asarray(freq), np.asarray(values)
    if radius <= 0 or target < 0 or not np.isfinite([target, radius]).all():
        raise ValueError("目标频率应 ≥ 0，搜索半宽应 > 0")
    inner = max(radius, 2 * (f[1] - f[0]))
    out = dict(
        target=target,
        radius=radius,
        frequency=None,
        value=None,
        background=None,
        prominence_db=None,
        background_bands=[],
        background_bins=0,
        reason="",
    )
    if target < f[0] or target > f[-1]:
        return dict(out, reason="目标超出可用频率")
    candidates = signal.find_peaks(y)[0]
    candidates = candidates[abs(f[candidates] - target) <= radius]
    if not candidates.size:
        return dict(out, reason="邻域内没有局部峰")
    i = candidates[np.argmax(y[candidates])]
    dist = abs(f - f[i])
    mask = (dist > inner) & (dist <= 3 * inner)
    bands = [
        [max(f[0], a), min(f[-1], b)]
        for a, b in [(f[i] - 3 * inner, f[i] - inner), (f[i] + inner, f[i] + 3 * inner)]
        if b > f[0] and a < f[-1]
    ]
    out.update(
        frequency=float(f[i]),
        value=float(y[i]),
        background_bands=bands,
        background_bins=int(mask.sum()),
    )
    if mask.sum() < 3:
        return dict(out, reason="背景频点不足")
    bg = float(np.median(y[mask]))
    out["background"] = bg
    if bg > 0 and y[i] > 0:
        out["prominence_db"] = (10 if method == "welch" else 20) * np.log10(y[i] / bg)
    else:
        out["reason"] = "零背景或零峰值，dB 比值无定义"
    return out
