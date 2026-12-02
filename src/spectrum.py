"""Spectral estimates with explicit sample support for each continuous run."""

import numpy as np
from scipy import signal, special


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
    clip_rows = [[] for _ in range(3)]
    if track.clipping:
        kept = []
        for axis, clipped in enumerate(track.clipping):
            if source_ids is not None:
                positions = np.searchsorted(source_ids, clipped)
                ok = positions < len(source_ids)
                positions = positions[ok]
                positions = positions[source_ids[positions] == clipped[ok]]
            else:
                positions = clipped
            # One marker per occupied display bucket, never count padding or
            # draw an event at an invented/interpolated timestamp.
            if len(positions):
                _, first = np.unique(positions // step, return_index=True)
                clip_rows[axis] = positions[first]
                kept.extend(positions[first])
        if kept:
            ids = np.union1d(ids, kept)
    segments = np.searchsorted(
        track.breaks, ids if source_ids is None else source_ids[ids], side="right"
    )
    data = np.column_stack((t[ids], xyz[ids])).tolist()
    if any(len(rows) for rows in clip_rows):
        flags = np.zeros(len(ids), dtype=int)
        for axis, rows in enumerate(clip_rows):
            if len(rows):
                flags[np.searchsorted(ids, rows)] |= 1 << axis
        for i in np.flatnonzero(flags):
            data[i].append(int(flags[i]))
    # Insert a separator even when display reduction skips the exact boundary.
    edges = np.flatnonzero(np.diff(segments)) + 1
    for i in edges[::-1]:
        data.insert(i, [data[i][0], None, None, None])
    return data


def welch_density(x, fs, length, overlap, window="hann", detrend="constant"):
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
            window=window,
            nperseg=length,
            noverlap=overlap,
            detrend=detrend,
            scaling="density",
            axis=0,
        )
        if size == count:
            return freq, power, count
        if total is None:
            total = np.zeros_like(power)
        total += size * power
    return freq, total / count, count


def continuous_runs(track, start, end, strategy="strict"):
    """Return source-array slices; a break or an excluded row always ends a run."""
    ids = np.flatnonzero((track.t >= start) & (track.t <= end))
    if not len(ids):
        return []
    breaks = track.analysis_breaks if strategy == "standard" else track.breaks
    cut = np.flatnonzero((np.diff(ids) != 1) | np.isin(ids[1:], breaks)) + 1
    starts, ends = ids[np.r_[0, cut]], ids[np.r_[cut, len(ids)] - 1] + 1
    return [slice(int(a), int(b)) for a, b in zip(starts, ends)]


def automatic_length(lengths, overlap, strategy, min_windows=2):
    longest = max(lengths, default=0)
    if strategy == "strict":
        lengths = [longest]
    n = 1024
    while n > 8:
        hop = n - int(n * overlap)
        if sum(1 + (size - n) // hop for size in lengths if size >= n) >= min_windows:
            break
        n //= 2
    return n


def welch_uncertainty(counts, n, hop, window="hann"):
    """Equivalent DOF for independent runs of Hann-windowed Gaussian white noise."""
    w = signal.get_window(window, n)
    lags = np.arange(1, min(max(counts), (n - 1) // hop + 1))
    total = sum(counts)
    variance = float(total)
    if len(lags):
        if len(lags) <= 8:
            corr = np.array([np.dot(w[k:], w[:-k]) for k in lags * hop])
        else:
            corr = signal.correlate(w, w, mode="full", method="fft")[n - 1 + lags * hop]
        pairs = sum(np.maximum(0, k - lags) for k in counts)
        variance += 2 * np.dot(pairs, (corr / np.dot(w, w)) ** 2)
    dof = 2 * total**2 / variance
    return float(dof), (dof / special.chdtri(dof, [0.05, 0.95])).tolist()


def bin_edges(f, upper):
    """One-sided cells; each SciPy bin carries density times df, including endpoints."""
    return np.r_[0.0, (f[:-1] + f[1:]) / 2, upper]


def align_density(f, power, fs, target, upper):
    if len(f) == len(target) and np.allclose(f, target, rtol=1e-12, atol=0):
        return power
    df = f[1]
    edges = bin_edges(f, fs / 2)
    dest = bin_edges(target, upper)
    # Integrate source cells at the destination edges without subtracting
    # large cumulative sums (which would erase a small floor beside a tone).
    left = np.searchsorted(edges, dest[:-1], side="right") - 1
    right = np.searchsorted(edges, dest[1:], side="left") - 1
    density = power * (df / np.diff(edges))[:, None]
    result = np.zeros((len(target), power.shape[1]))
    for offset in range(int(max(right - left)) + 1):
        idx = np.minimum(left + offset, len(f) - 1)
        width = np.maximum(
            0, np.minimum(edges[idx + 1], dest[1:]) - np.maximum(edges[idx], dest[:-1])
        )
        result += density[idx] * (width * (left + offset <= right))[:, None]
    return result / target[1]


def sinc_sample(t, x, grid, fs):
    """Local Lanczos reconstruction with nonuniform quadrature weights, within one run."""
    out = np.empty((len(grid), x.shape[1]))
    spacing = np.gradient(t) * fs
    radius = 12
    offsets = np.arange(-radius, radius + 1)
    probe_min, probe_max = np.inf, 0.0
    for first in range(0, len(grid), 2048):
        g = grid[first : first + 2048]
        idx = np.searchsorted(t, g)[:, None] + offsets
        valid = (idx >= 0) & (idx < len(t))
        idx = np.clip(idx, 0, len(t) - 1)
        lag = (t[idx] - g[:, None]) * fs
        w = (
            np.sinc(lag)
            * np.sinc(lag / radius)
            * (abs(lag) < radius)
            * valid
            * spacing[idx]
        )
        w /= w.sum(axis=1)[:, None]
        out[first : first + len(g)] = np.einsum("ij,ijk->ik", w, x[idx])
        gain = abs(np.sum(w * np.exp(2j * np.pi * 0.4 * lag), axis=1))
        probe_min, probe_max = min(probe_min, gain.min()), max(probe_max, gain.max())
    return out, (20 * np.log10(np.maximum([probe_min, probe_max], 1e-15))).tolist()


def uniform_samples(track, run, fit=None, bandlimited=True):
    t = track.t[run]
    x = track.xyz[run].astype(float)
    if fit:
        first, _, offset, period, residual = fit
        fs = 1 / period
        grid = (
            track.t[first] + offset + (run.start - first + np.arange(len(t))) * period
        )
    else:
        fs = (len(t) - 1) / (t[-1] - t[0])
        grid = np.linspace(t[0], t[-1], len(t))
    deviation = float(np.max(abs(t - grid)) * fs)
    resampled = fit is None and deviation > 1e-5
    probe = None
    if resampled:
        if bandlimited:
            x, probe = sinc_sample(t, x, grid, fs)
        else:
            x = np.column_stack([np.interp(grid, t, y) for y in x.T])
    return grid, x, fs, deviation, resampled, probe


def segment_spectrum(
    track,
    run,
    method,
    n,
    overlap,
    fit=None,
    bandlimited=False,
    taper="hann",
    detrend="constant",
):
    grid, x, fs, deviation, resampled, probe = uniform_samples(
        track, run, fit, bandlimited
    )
    if method == "fft":
        window = signal.get_window(taper, len(x))
        values = (
            np.abs(
                np.fft.rfft(
                    signal.detrend(x, axis=0, type=detrend) * window[:, None], axis=0
                )
            )
            / window.sum()
        )
        values[1 : (-1 if len(x) % 2 == 0 else None)] *= 2
        freq = np.fft.rfftfreq(len(x), 1 / fs)
        windows, used = 1, len(x)
    else:
        noverlap = int(n * overlap)
        freq, values, windows = welch_density(x, fs, n, noverlap, taper, detrend)
        used = n + (windows - 1) * (n - noverlap)
    support = dict(
        start=grid[0],
        end=grid[used - 1],
        used=used,
        fs=fs,
        windows=windows,
        resampled=resampled,
        probe_04fs_gain_db=probe,
        clock_model="fifo_anchor_fit" if fit else "source",
        grid_offset_max_samples=deviation,
        anchor_residual_max_samples=fit[4] if fit else None,
        odr_deviation_pct=100 * (fs * track.nominal_dt - 1) if fit else None,
        clipping_xyz=[
            int(np.searchsorted(a, run.start + used) - np.searchsorted(a, run.start))
            for a in track.clipping
        ]
        or None,
    )
    return freq, values, support


def estimate(
    track,
    start,
    end,
    method="welch",
    nperseg=1024,
    overlap=0.5,
    strategy="strict",
    arrays=False,
    taper="hann",
    detrend="constant",
):
    if not np.isfinite([start, end, overlap]).all() or end <= start:
        raise ValueError("分析时间必须为有限值，且起点小于终点")
    if (
        method not in ("fft", "welch")
        or taper not in ("hann", "flattop", "blackmanharris")
        or detrend not in ("constant", "linear")
        or strategy not in ("standard", "strict")
        or not 0 <= overlap < 1
    ):
        raise ValueError("无效的频谱参数")
    runs = continuous_runs(track, start, end, strategy)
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
    fits = iter(track.clock_fits if strategy == "standard" else [])
    fit = next(fits, None)
    clocks, rates = [], []
    for run in candidates:
        while fit and fit[1] <= run.start:
            fit = next(fits, None)
        model = fit if fit and fit[0] <= run.start and run.stop <= fit[1] else None
        clocks.append(model)
        rates.append(
            1 / model[3]
            if model
            else (run.stop - run.start - 1)
            / (track.t[run.stop - 1] - track.t[run.start])
        )
    upper = min(rates) / 2
    if len(candidates) > 1:
        freq = np.fft.rfftfreq(n, 1 / max(rates))
        ceiling = (n // 2) * min(rates) / n
        freq = freq[freq <= ceiling + 32 * np.finfo(float).eps * max(rates)]
        if len(freq) < 2:
            return dict(out, error="各段采样率差异过大，共同频带不足两个频点。")
        upper = min(upper, freq[-1] + freq[1] / 2)
        values = np.zeros((len(freq), 3))
    for run, model in zip(candidates, clocks):
        f, power, part = segment_spectrum(
            track,
            run,
            method,
            n,
            overlap,
            model,
            strategy == "standard",
            taper,
            detrend,
        )
        if len(candidates) == 1:
            freq, values = f, power
        else:
            values += part["windows"] * align_density(f, power, part["fs"], freq, upper)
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
    if any(clocks):
        out["notes"].append("多样本 FIFO 按包锚点拟合时钟，保留原始样值")
    if track.clipping:
        counts = np.sum([p["clipping_xyz"] for p in parts], axis=0).tolist()
        out["clipping_xyz"] = counts
        if any(counts):
            out["notes"].append(f"{track.clipping_source} X/Y/Z：{counts}")
    if method == "welch":
        dof, ci = welch_uncertainty(
            [p["windows"] for p in parts], n, n - int(n * overlap), taper
        )
        w = signal.get_window(taper, n)
        common_grid = np.isclose(min(rates), max(rates), rtol=1e-10)
        out["enbw_hz"] = (
            float(max(rates) * np.dot(w, w) / w.sum() ** 2) if common_grid else None
        )
        out["edof"] = dof
        out["psd_ci90_factors"] = ci if common_grid and not out["resampled"] else None
    if out["resampled"]:
        offset = max(p["grid_offset_max_samples"] for p in parts if p["resampled"])
        probes = [p["probe_04fs_gain_db"] for p in parts if p["probe_04fs_gain_db"]]
        if probes:
            out["notes"].append(
                f"0.4 fs 单音插值探针增益 {min(p[0] for p in probes):+.3f} 至 {max(p[1] for p in probes):+.3f} dB（含边缘）"
            )
        out["notes"].append(
            f"{'窗化 sinc' if strategy == 'standard' else '线性'}重采样；最大校时 {offset:.3f} 个采样周期"
        )
    if method == "welch" and out["windows"] == 1:
        out["notes"].append("仅 1 个 Welch 窗，谱估计稳定性有限")
    elif method == "welch" and out["windows"] < 8:
        out["notes"].append("平均窗较少，短时谱峰易受随机波动影响")
    return dict(
        out,
        upper_hz=upper,
        freq=freq if arrays else freq.tolist(),
        values=values.T if arrays else values.T.tolist(),
        df=float(freq[1]),
    )


def peak_stats(
    freq, values, target, radius, method, upper=None, taper="hann", enbw=None
):
    """Select highest interior local maximum; use flanking mean as reference."""
    f, y = np.asarray(freq), np.asarray(values)
    if radius <= 0 or target < 0 or not np.isfinite([target, radius]).all():
        raise ValueError("目标频率应 ≥ 0，搜索半宽应 > 0")
    width = {"hann": 2, "flattop": 5, "blackmanharris": 4}[taper]
    inner = max(3.0, width * (f[1] - f[0]))
    out = dict(
        target=target,
        radius=radius,
        frequency=None,
        value=None,
        background=None,
        band_power=None,
        band_rms=None,
        lobe_rms=None,
        band_complete=False,
        prominence_db=None,
        background_bands=[],
        background_bins=0,
        reason="",
    )
    if target < f[0] or target > f[-1]:
        return dict(out, reason="目标超出可用频率")
    df = f[1] - f[0]
    if method == "welch":
        ceiling = f[-1] if upper is None else upper
        edges = bin_edges(f, ceiling)
        lo, hi = target - radius, target + radius
        weights = np.maximum(
            0, np.minimum(edges[1:], hi) - np.maximum(edges[:-1], lo)
        ) / np.diff(edges)
        power = float(np.dot(weights, y) * df)
        out.update(
            band_power=power,
            band_rms=np.sqrt(power),
            band_complete=bool(lo >= 0 and hi <= ceiling),
        )
    candidates = signal.find_peaks(y)[0]
    candidates = candidates[abs(f[candidates] - target) <= radius]
    if not candidates.size:
        return dict(out, reason="邻域内没有局部峰")
    i = candidates[np.argmax(y[candidates])]
    if method == "welch" and width <= i < len(f) - width:
        out["lobe_rms"] = float(np.sqrt(y[i - width : i + width + 1].sum() * df))
    if method == "fft" and taper == "hann" and 1 < i < len(f) - 2:
        a, b, c = y[i - 1 : i + 2]
        delta = 2 * (c - a) / (a + 2 * b + c)
        if abs(delta) <= 0.5:
            out.update(
                interpolated_hz=float(f[i] + delta * df),
                interpolated_amplitude=float(b * (1 - delta**2) / np.sinc(delta)),
            )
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
    bg = float(np.mean(y[mask]))
    out["background"] = bg
    if enbw and bg > 0 and out["lobe_rms"] and method == "welch":
        out["lobe_to_noise_db"] = float(
            10 * np.log10(out["lobe_rms"] ** 2 / (bg * enbw))
        )
    if bg > 0 and y[i] > 0:
        out["prominence_db"] = (10 if method == "welch" else 20) * np.log10(y[i] / bg)
    else:
        out["reason"] = "零背景或零峰值，dB 比值无定义"
    return out
