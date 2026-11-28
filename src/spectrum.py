"""Spectral estimates with explicit sample support for each continuous run."""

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


def continuous_runs(track, start, end):
    """Return source-array slices; a break or an excluded row always ends a run."""
    ids = np.flatnonzero((track.t >= start) & (track.t <= end))
    if not len(ids):
        return []
    cut = np.flatnonzero((np.diff(ids) != 1) | np.isin(ids[1:], track.breaks)) + 1
    starts, ends = ids[np.r_[0, cut]], ids[np.r_[cut, len(ids)] - 1] + 1
    return [slice(int(a), int(b)) for a, b in zip(starts, ends)]


def automatic_length(lengths, overlap, strategy):
    longest = max(lengths, default=0)
    if strategy == "strict":
        lengths = [longest]
    n = 1024
    while n > 8:
        hop = n - int(n * overlap)
        if sum(1 + (size - n) // hop for size in lengths if size >= n) >= 2:
            break
        n //= 2
    return n


def segment_spectrum(track, run, method, n, overlap):
    t = track.t[run]
    x = track.xyz[run].astype(float)
    fs = (len(t) - 1) / (t[-1] - t[0])
    grid = np.linspace(t[0], t[-1], len(t))
    resampled = bool(np.max(abs(t - grid)) * fs > 1e-5)
    if resampled:
        x = np.column_stack([np.interp(grid, t, y) for y in x.T])
    if method == "fft":
        window = signal.windows.hann(len(t), sym=False)
        values = (
            np.abs(np.fft.rfft((x - x.mean(axis=0)) * window[:, None], axis=0))
            / window.sum()
        )
        values[1 : (-1 if len(t) % 2 == 0 else None)] *= 2
        freq = np.fft.rfftfreq(len(t), 1 / fs)
        windows, used = 1, len(t)
    else:
        noverlap = int(n * overlap)
        freq, values, windows = welch_density(x, fs, n, noverlap)
        used = n + (windows - 1) * (n - noverlap)
    support = dict(
        start=grid[0],
        end=grid[used - 1],
        used=used,
        fs=fs,
        windows=windows,
        resampled=resampled,
    )
    return freq, values, support


def estimate(
    track, start, end, method="welch", nperseg=1024, overlap=0.5, strategy="strict"
):
    if not np.isfinite([start, end, overlap]).all() or end <= start:
        raise ValueError("分析时间必须为有限值，且起点小于终点")
    if (
        method not in ("fft", "welch")
        or strategy not in ("standard", "strict")
        or not 0 <= overlap < 1
    ):
        raise ValueError("无效的频谱参数")
    runs = continuous_runs(track, start, end)
    lengths = [r.stop - r.start for r in runs]
    longest = max(lengths, default=0)
    n = nperseg
    if method == "welch":
        if n == "auto":
            n = automatic_length(lengths, overlap, strategy)
        if not isinstance(n, int) or not 8 <= n <= 1048576:
            raise ValueError("无效的 Welch 分段长度")
    minimum = n if method == "welch" else 8
    out = dict(
        selected=sum(lengths),
        longest=longest,
        intervals=len(runs),
        used=0,
        segments=[],
        used_segments=0,
        used_duration=0.0,
        windows=0,
        notes=[],
        fs=None,
        used_range=None,
        resampled=False,
        nperseg=n if method == "welch" else None,
    )
    if not runs:
        return dict(
            out, error=f"选区 {end - start:.2f} s 内没有有效样本，请调整时间范围。"
        )
    if longest < minimum:
        need = f"当前 N={n}" if method == "welch" else "FFT"
        return dict(
            out,
            error=(
                f"选区 {end - start:.2f} s，共 {sum(lengths)} 点，最长连续段 {longest} 点。"
                f"{need} 需要至少 {minimum} 点。"
                + (
                    "可试自动分段，或延长选区。"
                    if method == "welch" and n > 8 and longest >= 8
                    else "请延长选区或检查数据缺口。"
                )
            ),
        )
    if method == "fft" or strategy == "strict":
        candidates = [runs[lengths.index(longest)]]
    else:
        candidates = [r for r, size in zip(runs, lengths) if size >= n]

    # Each segment uses its own measured clock. Average densities at common
    # frequencies, never extrapolating beyond the slowest segment's last bin.
    rates = [
        (r.stop - r.start - 1) / (track.t[r.stop - 1] - track.t[r.start])
        for r in candidates
    ]
    if len(candidates) > 1:
        freq = np.fft.rfftfreq(n, 1 / max(rates))
        ceiling = (n // 2) * min(rates) / n
        freq = freq[freq <= ceiling + 32 * np.finfo(float).eps * max(rates)]
        values = np.zeros((len(freq), 3))
    for run in candidates:
        f, power, part = segment_spectrum(track, run, method, n, overlap)
        if len(candidates) == 1:
            freq, values = f, power
        else:
            for axis in range(3):
                values[:, axis] += part["windows"] * np.interp(freq, f, power[:, axis])
        out["segments"].append(part)
        out["windows"] += part["windows"]
        out["used"] += part["used"]
        out["used_duration"] += part["end"] - part["start"]
        out["resampled"] |= part["resampled"]
    if len(candidates) > 1:
        values /= out["windows"]
    parts = out["segments"]
    out.update(
        used_segments=len(parts),
        fs=max(rates),
        fs_min=min(rates),
        used_range=[min(p["start"] for p in parts), max(p["end"] for p in parts)],
    )
    if len(parts) < len(runs):
        out["notes"].append(f"未采用其余 {len(runs) - len(parts)} 段")
    if out["resampled"]:
        out["notes"].append("连续段内已线性重采样")
    if method == "welch" and out["windows"] == 1:
        out["notes"].append("仅 1 个 Welch 窗，谱估计稳定性有限")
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
