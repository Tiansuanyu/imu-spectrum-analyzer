"""On-demand vibration diagnostics on explicitly supported continuous samples."""

from fractions import Fraction

import numpy as np
from scipy import signal

from spectrum import automatic_length, continuous_runs, sinc_sample, uniform_samples


def runs(track, start, end, offset):
    return [
        r
        for r in continuous_runs(track, start - offset, end - offset, "standard")
        if r.stop - r.start >= 8
    ]


def samples(track, run, axis, offset):
    fit = next(
        (f for f in track.clock_fits if f[0] <= run.start and run.stop <= f[1]), None
    )
    grid, x, fs, *_ = uniform_samples(track, run, fit)
    return grid + offset, x[:, axis], fs


def paired(xtrack, ytrack, start, end, xo, yo, axis):
    if (
        xtrack.kind != ytrack.kind
        or xtrack.unit != ytrack.unit
        or xtrack.unit == "UNKNOWN"
    ):
        raise ValueError("配对测量需要相同物理量及已知且一致的单位")

    def intervals(track, offset):
        parts = [
            (track.t[r.start] + offset, track.t[r.stop - 1] + offset, r)
            for r in runs(track, start, end, offset)
        ]
        parts.sort(key=lambda part: part[0])
        if any(b[0] <= a[1] for a, b in zip(parts, parts[1:])):
            raise ValueError("时钟倒退造成连续段重叠，请缩短选区")
        return parts

    a, b = intervals(xtrack, xo), intervals(ytrack, yo)
    i = j = 0
    best = 0
    chosen = None
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if hi - lo > best:
            best = hi - lo
            chosen = (a[i][2], b[j][2])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    if not chosen:
        raise ValueError("没有同时连续的输入输出样本")
    traces = [
        samples(t, r, axis, o) for t, r, o in zip((xtrack, ytrack), chosen, (xo, yo))
    ]
    fs = min(v[2] for v in traces)
    prepared = []
    for t, x, rate in traces:
        if rate > fs * 1.000001:
            ratio = Fraction(fs / rate).limit_denominator(1024)
            if ratio.numerator == 0:
                raise ValueError("两路采样率相差过大")
            x = signal.resample_poly(x, ratio.numerator, ratio.denominator)
            rate *= ratio.numerator / ratio.denominator
            tt = t[0] + np.arange(len(x)) / rate
            # Discard polyphase filter transients at both ends.
            guard = 12 / fs
            ok = (tt >= t[0] + guard) & (tt <= t[-1] - guard)
            t, x = tt[ok], x[ok]
        if len(x) < 8:
            raise ValueError("抗混叠滤波后共同样本不足")
        prepared.append((t, x, rate))
    lo = max(v[0][0] for v in prepared)
    hi = min(v[0][-1] for v in prepared)
    count = int(np.floor((hi - lo) * fs)) + 1
    if count < 16:
        raise ValueError("共同连续窗口不足 16 点")
    grid = lo + np.arange(count) / fs
    aligned = []
    for t, x, rate in prepared:
        if len(t) == count and np.max(abs(t - grid)) * fs < 1e-6:
            aligned.append(x)
        else:
            aligned.append(sinc_sample(t, x[:, None], grid, rate)[0][:, 0])
    return grid, *aligned, fs


def curve(name, x, y, unit):
    if len(x) > 4000:
        keep = [0, len(x) - 1]
        step = int(np.ceil(len(x) / 1200))
        for i in range(0, len(x), step):
            block = y[i : i + step]
            finite = np.isfinite(block)
            if finite.any():
                keep.extend([i + np.nanargmin(block), i + np.nanargmax(block)])
            if not finite.all():
                keep.append(i + np.flatnonzero(~finite)[0])
        ids = np.unique(keep)
        x, y = np.asarray(x)[ids], np.asarray(y)[ids]
    return dict(
        name=name,
        unit=unit,
        xy=[[float(a), float(b) if np.isfinite(b) else None] for a, b in zip(x, y)],
    )


def transfer(x, y, fs, n, overlap, taper, detrend):
    opts = dict(
        fs=fs, window=taper, nperseg=n, noverlap=int(n * overlap), detrend=detrend
    )
    k = 1 + (len(x) - n) // (n - opts["noverlap"])
    if k < 3:
        raise ValueError("传递函数需要至少 3 个共同 Welch 窗，请缩短 N 或延长选区")
    hop = n - opts["noverlap"]
    # Bound both the logical strided view (wasm32) and SciPy's working FFTs.
    batch = max(1, min(32, 1 + ((1 << 28) // (n * 8) - 1) // hop))
    xx = yy = xy = 0
    for first in range(0, k, batch):
        count = min(batch, k - first)
        span = slice(first * hop, (first + count - 1) * hop + n)
        f, px = signal.welch(x[span], **opts)
        _, py = signal.welch(y[span], **opts)
        _, cross = signal.csd(x[span], y[span], **opts)
        xx = xx + px * (count / k)
        yy = yy + py * (count / k)
        xy = xy + cross * (count / k)
    with np.errstate(divide="ignore", invalid="ignore"):
        h = xy / xx
        coh = np.clip(abs(xy) ** 2 / (xx * yy), 0, 1)
        mag = 20 * np.log10(abs(h))
    valid = (
        (xx > xx.max() * 1e-10)
        & (f > 0)
        & (f <= 0.4 * fs)
        & (coh >= 0.8)
        & np.isfinite(mag)
    )
    phase = np.full(len(f), np.nan)
    delay = phase.copy()
    for group in np.split(
        np.flatnonzero(valid), np.flatnonzero(np.diff(np.flatnonzero(valid)) > 1) + 1
    ):
        if len(group):
            phi = np.unwrap(np.angle(h[group]))
            phase[group] = np.rad2deg(phi)
            if len(group) >= 3:
                delay[group[1:-1]] = (
                    -1000 * np.gradient(phi, 2 * np.pi * f[group])[1:-1]
                )
    mag[~valid] = np.nan
    return [
        curve("H1 增益", f, mag, "dB"),
        curve("相位", f, phase, "°"),
        curve("群延迟", f, delay, "ms"),
        curve("幅值平方相干", f, coh, "1"),
    ], k


def alignment(x, y, fs):
    # Normalize each lag on its actual shared interval, including local means.
    x, y = x - x.mean(), y - y.mean()
    n = len(x)
    lags = np.arange(-(n // 4), n // 4 + 1)
    c = signal.correlate(y, x, method="fft")[n - 1 + lags]
    a = np.maximum(0, -lags)
    b = np.maximum(0, lags)
    count = n - abs(lags)

    def sums(v, j):
        prefix = np.r_[0, np.cumsum(v)]
        return prefix[j + count] - prefix[j]

    sx, sy = sums(x, a), sums(y, b)
    den = np.sqrt(
        np.maximum(0, sums(x * x, a) - sx * sx / count)
        * np.maximum(0, sums(y * y, b) - sy * sy / count)
    )
    corr = np.divide(c - sx * sy / count, den, out=np.zeros_like(c), where=den > 0)
    i = int(np.argmax(corr))
    peaks = signal.find_peaks(corr)[0]
    other = np.r_[0, peaks[peaks != i], len(lags) - 1]
    unique = (
        0 < i < len(lags) - 1 and corr[i] > 0.5 and corr[i] - np.max(corr[other]) > 0.05
    )
    return float(-lags[i] / fs) if unique else None, curve(
        "归一化互相关", lags / fs, corr, "1"
    )


def allan(x, fs, unit):
    prefix = np.r_[0, np.cumsum(x - x.mean())]
    sizes = np.unique(np.geomspace(1, len(x) // 10, 36).astype(int))
    if len(sizes) < 3:
        raise ValueError("Allan 分析需要更长的静置连续记录")
    avar = []
    for m in sizes:
        diff = (prefix[2 * m :] - 2 * prefix[m:-m] + prefix[: -2 * m]) / m
        avar.append(np.mean(diff**2) / 2)
    dev = np.sqrt(avar)
    tau = sizes / fs
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = np.gradient(np.log(dev), np.log(tau))

    def plateau(target):
        valid = abs(slope - target) < 0.12
        return np.flatnonzero(valid[:-2] & valid[1:-1] & valid[2:]) + 1

    white, flat = plateau(-0.5), plateau(0)
    notes = [
        "重叠 Allan 偏差；每个聚合时长至少覆盖 10 个非重叠块。以下参数仅适用于静置平稳记录。"
    ]
    if len(white):
        notes.append(
            f"−½ 斜率段估计单边白噪声密度 {np.median(dev[white] * np.sqrt(2 * tau[white])):.4g} {unit}/√Hz"
        )
    if len(flat):
        notes.append(f"平台候选偏置不稳定性 {np.median(dev[flat]) / 0.664:.4g} {unit}")
    if not len(flat):
        notes.append("未识别连续的平台斜率，无法估计偏置不稳定性。")
    return [
        curve("Allan 偏差", tau, dev, unit),
        curve("Allan 方差", tau, avar, "(" + unit + ")²"),
    ], notes


def stft(x, t, fs, n, hop, taper, detrend, band):
    # Display a bounded number of actual window centers and frequency cells.
    starts = np.arange(0, len(x) - n + 1, hop)
    idx = np.unique(np.linspace(0, len(starts) - 1, min(220, len(starts))).astype(int))
    starts = starts[idx]
    f = np.fft.rfftfreq(n, 1 / fs)
    bins = np.flatnonzero((f >= band[0]) & (f <= band[1]))
    if not len(bins):
        raise ValueError("当前频段没有 STFT 频点")
    groups = np.array_split(bins, min(180, len(bins)))
    # Row-wise FFT avoids a frames × n allocation on a large manual window.
    z = []
    has_power = False
    for first in starts:
        _, p = signal.periodogram(
            x[first : first + n], fs=fs, window=taper, detrend=detrend
        )
        has_power |= bool(np.any(p[bins] > 0))
        z.append(
            (
                10
                * np.log10(
                    np.maximum(
                        np.maximum.reduceat(
                            p[bins], np.cumsum([0] + [len(g) for g in groups[:-1]])
                        ),
                        1e-300,
                    )
                )
            ).tolist()
        )
    if not has_power:
        raise ValueError("所选 STFT 频带功率为零，没有可显示的能量。")
    centers = t[starts] + (n - 1) / (2 * fs)
    time_edges = np.r_[
        max(t[0], centers[0] - hop / (2 * fs)),
        (centers[:-1] + centers[1:]) / 2,
        min(t[-1], centers[-1] + hop / (2 * fs)),
    ]
    freq_edges = np.r_[
        np.maximum(0, [f[g[0]] - fs / (2 * n) for g in groups]),
        min(fs / 2, f[bins[-1]] + fs / (2 * n)),
    ]
    return dict(
        time_edges=time_edges.tolist(),
        freq_edges=freq_edges.tolist(),
        hop_s=hop / fs,
        df=fs / n,
        time=(t[starts] + (n - 1) / (2 * fs)).tolist(),
        freq=[float(f[g].mean()) for g in groups],
        db=z,
        total_windows=int(1 + (len(x) - n) // hop),
    )


def diagnostic(rec, track, ref, p):
    start, end = p["start"], p["end"]
    xo = p["offset"]
    axis = p["axis"]
    mode = p["mode"]
    if mode in ("transfer", "align"):
        t, x, y, fs = paired(ref, track, start, end, p["ref_offset"], xo, axis)
    else:
        parts = runs(track, start, end, xo)
        if not parts:
            raise ValueError("选区没有至少 8 点的连续段")
        t, x, fs = samples(track, max(parts, key=lambda r: r.stop - r.start), axis, xo)
    n = p["nperseg"]
    if n == "auto":
        n = automatic_length(
            [len(x)],
            p["overlap"],
            "strict",
            min_windows=8 if mode == "transfer" else p["min_windows"],
        )
    out = dict(
        notes=[f"连续支持 {t[0]:.5f}–{t[-1]:.5f} s · {len(x)} 点 · {fs:.4f} Hz"],
        curves=[],
    )
    if mode == "allan":
        if len(x) < 32:
            raise ValueError("Allan 分析至少需要 32 点")
        out["curves"], notes = allan(x, fs, track.unit)
        out["notes"] += notes
    elif mode == "align":
        out["offset_delta"], c = alignment(x, y, fs)
        out["curves"] = [c]
        out["notes"].append(
            "相关峰有歧义或过弱，请手动对齐。"
            if out["offset_delta"] is None
            else f"输出数据集现有偏移可加 {out['offset_delta']:.6f} s。请核对同一事件。"
        )
    else:
        if not isinstance(n, int) or not 8 <= n <= len(x):
            raise ValueError("手动 N 超出共同连续样本数")
        out["notes"].append(f"{p['taper']} · N={n} · Δf {fs / n:.4g} Hz")
        if mode == "transfer":
            out["curves"], k = transfer(
                x, y, fs, n, p["overlap"], p["taper"], p["detrend"]
            )
            out["notes"].append(
                f"{k} 窗；H1=输入输出互谱/输入自谱。相干低于 0.8、激励过弱或高于 0.4 fs 的增益与相位留空。"
            )
        elif mode == "stft":
            out["heat"] = stft(
                x,
                t,
                fs,
                n,
                n - int(n * p["overlap"]),
                p["taper"],
                p["detrend"],
                p["band"],
            )
            out["notes"].append(
                f"完整窗 {out['heat']['total_windows']}；每个显示频带保留最大 PSD（dB re 1 ({track.unit})²/Hz）。"
            )
            if p.get("telemetry") in rec.telemetry:
                tt, v = rec.telemetry[p["telemetry"]]
                tt = tt + xo
                ids = np.flatnonzero((tt >= t[0]) & (tt <= t[-1]))
                ids = ids[
                    np.unique(
                        np.linspace(0, len(ids) - 1, min(len(ids), 3000)).astype(int)
                    )
                ]
                out["curves"] = [curve(p["telemetry"], tt[ids], v[ids], "")]
        else:
            raise ValueError("未知专项分析")
    return out


def noise_test(result, axis, p, peak_stats):
    if "freq" not in result or p["method"] != "welch":
        raise ValueError("请选择有效的 Welch PSD")
    if result["resampled"] or not result["psd_ci90_factors"]:
        raise ValueError("该白噪声检验要求同一频率网格且未插值的样本")
    n = result["nperseg"]
    fs = result["fs"]
    args = (
        p["target"],
        p["radius"],
        "welch",
        result["upper_hz"],
        p["taper"],
        result["enbw_hz"],
    )
    obs = peak_stats(result["freq"], result["values"][axis], *args).get(
        "lobe_to_noise_db"
    )
    if obs is None:
        raise ValueError("目标频带无完整主瓣或可用背景")
    k = result["windows"]
    if k * n > 160000:
        raise ValueError("模拟规模过大，请缩短检验选区")
    rng = np.random.default_rng(47231)
    trials = 999
    scores = []
    for first in range(0, trials, 8):
        size = min(8, trials - first)
        density = 0
        for seg in result["segments"]:
            x = rng.standard_normal((size, seg["used"]))
            f, y = signal.welch(
                x,
                fs,
                window=p["taper"],
                nperseg=n,
                noverlap=int(n * p["overlap"]),
                detrend=p["detrend"],
            )
            density = density + y * (seg["windows"] / k)
        for y in density:
            value = peak_stats(f, y, *args).get("lobe_to_noise_db")
            scores.append(-np.inf if value is None else value)
    prob = (1 + np.count_nonzero(np.asarray(scores) >= obs)) / (trials + 1)
    threshold = float(np.sort(scores)[989])
    label = "达到" if prob <= 0.01 else "未达到"
    threshold_text = f"{threshold:.2f} dB" if np.isfinite(threshold) else "无峰"
    return dict(
        curves=[],
        notes=[
            f"主瓣 / (平均背景 × ENBW) {obs:.2f} dB；白噪声模拟 99% 分位 {threshold_text}；p={prob:.3f}，{label} 1% 阈值。",
            "999 次平稳高斯白噪声模拟，复用选区各段窗数、窗型、重叠和寻峰规则。仅针对预先指定的一轴一频带，浏览多组后的筛选仍有多重比较偏差。",
        ],
    )
