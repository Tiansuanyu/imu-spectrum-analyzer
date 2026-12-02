"""Read offline IMU recordings. Each stream keeps its own source clock samples."""

from dataclasses import dataclass, field
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
import re

import numpy as np
from pyulog import ULog

TOPICS = (
    "sensor_combined",
    "sensor_gyro_fifo",
    "sensor_accel_fifo",
    "vehicle_angular_velocity",
    "vehicle_acceleration",
)
TIME_UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}


@dataclass
class Track:
    kind: str
    topic: str
    instance: int
    device: str
    unit: str
    t: np.ndarray
    xyz: np.ndarray
    clock: str
    nominal_dt: float = 0.0
    invalid: int = 0
    key: str = ""
    quality: dict = field(default_factory=dict)
    breaks: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))

    invalid_boundaries: np.ndarray = field(
        default_factory=lambda: np.empty(0, dtype=int)
    )

    # Each accepted fit stores (first row, exclusive end, offset from source
    # timestamp at first row, seconds per sample, max anchor residual in samples).
    clock_fits: list = field(default_factory=list)
    analysis_breaks: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))
    clipping: tuple = ()
    clipping_source: str = ""

    def inspect(self):
        delta = np.diff(self.t)
        positive = delta[delta > 0]
        median = float(np.median(positive)) if positive.size else 0.0
        ref = self.nominal_dt or median
        # Split even isolated missing samples. Strongly irregular intervals also
        # bound a run, so that interpolation is limited to mild local jitter.
        gaps = delta > 1.5 * ref
        irregular = (delta > 0) & ~gaps & (abs(delta - ref) > 0.20 * ref)
        self.breaks = np.flatnonzero((delta <= 0) | gaps | irregular) + 1
        self.breaks = np.union1d(self.breaks, self.invalid_boundaries)
        self.analysis_breaks = self.breaks
        if self.clock_fits:
            keep = np.ones(len(self.t), dtype=bool)
            for first, end, *_ in self.clock_fits:
                keep[first + 1 : end] = False
            edges = [
                i for fit in self.clock_fits for i in fit[:2] if 0 < i < len(self.t)
            ]
            self.analysis_breaks = np.union1d(
                self.breaks[keep[self.breaks]], np.array(edges, dtype=int)
            )
        bounds = np.r_[0, self.breaks, len(self.t)]
        i = int(np.argmax(np.diff(bounds)))
        a, b = int(bounds[i]), int(bounds[i + 1] - 1)
        self.quality = dict(
            samples=len(self.t),
            clock_fit_count=len(self.clock_fits),
            clipping_source=self.clipping_source,
            clipping_xyz=[len(a) for a in self.clipping] or None,
            invalid=self.invalid,
            fs=1 / median if median else None,
            reference_dt=ref,
            median_dt=median,
            min_dt=float(delta.min()) if delta.size else None,
            max_dt=float(delta.max()) if delta.size else None,
            gaps=int(gaps.sum()),
            nominal_dt=self.nominal_dt or None,
            # Largest gaps retain exact endpoints for visible annotations.
            largest_gaps=[
                [float(self.t[i]), float(self.t[i + 1])]
                for i in sorted(
                    np.flatnonzero(gaps), key=delta.__getitem__, reverse=True
                )[:10]
            ],
            irregular=int(irregular.sum()),
            duplicates=(
                (len(self.t) - len(np.unique(self.t))) if (delta <= 0).any() else 0
            ),
            backwards=int((delta < 0).sum()),
            longest=[float(self.t[a]), float(self.t[b])],
            longest_n=b - a + 1,
            start=float(self.t.min()),
            end=float(self.t.max()),
        )

    def meta(self):
        return {
            k: getattr(self, k)
            for k in (
                "key",
                "kind",
                "topic",
                "instance",
                "device",
                "unit",
                "clock",
                "quality",
            )
        }


@dataclass
class Recording:
    name: str
    tracks: list
    origin: str
    notes: list

    def prepare(self):
        if not self.tracks:
            raise ValueError("没有支持的有效 IMU 通道")
        for i, track in enumerate(self.tracks):
            track.key = str(i)
            track.inspect()
        return self


def columns(data, names):
    missing = [n for n in names if n not in data]
    if missing:
        raise ValueError("缺字段 " + ", ".join(missing))
    return [data[n] for n in names]


def fifo_clock_fits(stamps_us, counts, periods_us):
    """Fit multi-sample packet runs whose anchors agree with a constant period."""
    if len(counts) < 8 or not np.all(counts >= 2):
        return []
    ends = np.cumsum(counts) - 1
    stamps = stamps_us.astype(float)
    fits = []
    # Estimate rate over several packets to suppress alternating IRQ jitter.
    # Split a rate change before fitting; never infer a clock through a dropout.
    for group in np.split(
        np.arange(len(ends)), np.flatnonzero(np.diff(periods_us) != 0) + 1
    ):
        if len(group) < 8:
            continue
        k, t = ends[group], stamps[group]
        rate = np.median((t[4:] - t[:-4]) / (k[4:] - k[:-4]))
        if abs(rate / periods_us[group[0]] - 1) > 0.03:
            continue
        cuts = np.flatnonzero(abs(np.diff(t) / rate - np.diff(k)) >= 0.5) + 1
        for packets in np.split(group, cuts):
            if len(packets) < 8:
                continue
            x = ends[packets] - ends[packets[0]]
            y = stamps[packets] - stamps[packets[0]]
            xc, yc = x - x.mean(), y - y.mean()
            period = np.dot(xc, yc) / np.dot(xc, xc)
            if abs(period / periods_us[packets[0]] - 1) > 0.03:
                continue
            intercept = np.median(y - period * x)
            residual = (y - intercept - period * x) / period
            if np.ptp(residual) > 0.60 or np.max(abs(residual)) >= 0.45:
                continue
            a, b = packets[0], packets[-1]
            offset = intercept + (counts[a] - 1) * (periods_us[a] - period)
            fits.append(
                (
                    int(ends[a] + 1 - counts[a]),
                    int(ends[b] + 1),
                    float(offset * 1e-6),
                    float(period * 1e-6),
                    float(np.max(abs(residual))),
                )
            )
    return fits


def fifo_streams(data, topic, instance):
    stamp, dt, scale, count = columns(
        data, ["timestamp_sample", "dt", "scale", "samples"]
    )
    if count.dtype.kind != "u" or stamp.dtype.kind != "u":
        raise ValueError("不支持的 samples 或 timestamp_sample 字段类型")
    count = count.astype(int)
    axes = []
    for axis in "xyz":
        fields = sorted(
            int(m.group(1)) for k in data if (m := re.fullmatch(axis + r"\[(\d+)\]", k))
        )
        if (
            not fields
            or fields != list(range(len(fields)))
            or (axes and len(fields) != axes[0].shape[1])
        ):
            raise ValueError(f"{axis} FIFO 数组不完整")
        raw = np.column_stack(columns(data, [f"{axis}[{i}]" for i in fields]))
        if raw.dtype.kind != "i" or raw.dtype.itemsize != 2:
            raise ValueError(f"不支持的 {axis} 原始计数类型，应为 int16")
        axes.append(raw)
    if np.any((count < 0) | (count > axes[0].shape[1])):
        raise ValueError("samples 超出 FIFO 数组容量")
    valid = count > 0
    if np.any(
        valid
        & (
            (stamp <= 0)
            | ~np.isfinite(dt)
            | (dt <= 0)
            | ~np.isfinite(scale)
            | (scale <= 0)
        )
    ):
        raise ValueError("FIFO 时间戳、dt 或 scale 无效")
    ids = data.get("device_id", np.full(len(count), -1))
    kind = "gyro" if topic == TOPICS[1] else "accel"
    for device in np.unique(ids):
        rows = np.flatnonzero((ids == device) & valid)
        if not rows.size:
            continue
        r, j = np.where(np.arange(axes[0].shape[1]) < count[rows, None])
        r = rows[r]
        t = stamp[r].astype(np.float64) - (count[r] - 1 - j) * dt[r]
        raw_xyz = np.column_stack([a[r, j] for a in axes])
        xyz = raw_xyz * scale[r, None].astype(float)
        yield Track(
            kind,
            topic,
            instance,
            str(device) if device != -1 else "UNKNOWN",
            "rad/s" if kind == "gyro" else "m/s²",
            t * 1e-6,
            xyz,
            "PX4 timestamp_sample − (samples−1−i)·dt",
            float(np.median(dt[r])) * 1e-6,
            clock_fits=fifo_clock_fits(stamp[rows], count[rows], dt[rows]),
            clipping=tuple(
                np.flatnonzero((axis == -32768) | (axis == 32767)) for axis in raw_xyz.T
            ),
            clipping_source="FIFO int16 端值（疑似饱和）",
        )


def combined_streams(data, topic, instance):
    stamp, offset = columns(data, ["timestamp", "accelerometer_timestamp_relative"])
    for kind, base, unit in [
        ("gyro", "gyro_rad", "rad/s"),
        ("accel", "accelerometer_m_s2", "m/s²"),
    ]:
        xyz = np.column_stack(columns(data, [f"{base}[{i}]" for i in range(3)]))
        t = stamp.astype(np.int64)
        valid = np.isfinite(xyz).all(axis=1) & (t > 0)
        clock = "PX4 sensor_combined.timestamp"
        if kind == "accel":
            t = t + offset.astype(np.int64)
            valid &= (offset != 2147483647) & (t > 0)
            clock += " + accelerometer_timestamp_relative"
        if valid.any():
            flags = data.get(
                "gyro_clipping" if kind == "gyro" else "accelerometer_clipping"
            )
            yield Track(
                kind,
                topic,
                instance,
                "UNKNOWN",
                unit,
                t[valid] * 1e-6,
                xyz[valid],
                clock,
                clipping=tuple(np.flatnonzero(flags[valid] & bit) for bit in (1, 2, 4))
                if flags is not None
                else (),
                clipping_source="PX4 积分周期削波标志" if flags is not None else "",
                invalid=int((~valid).sum()),
                invalid_boundaries=np.flatnonzero(np.diff(np.flatnonzero(valid)) > 1)
                + 1,
            )


def vehicle_streams(data, topic, instance):
    stamp, *axes = columns(data, ["timestamp_sample", *(f"xyz[{i}]" for i in range(3))])
    xyz = np.column_stack(axes)
    valid = (stamp > 0) & np.isfinite(xyz).all(axis=1)
    if valid.any():
        gyro = topic == "vehicle_angular_velocity"
        yield Track(
            "gyro" if gyro else "accel",
            topic,
            instance,
            "UNKNOWN",
            "rad/s" if gyro else "m/s²",
            stamp[valid].astype(float) * 1e-6,
            xyz[valid],
            "PX4 " + topic + ".timestamp_sample",
            invalid=int((~valid).sum()),
            invalid_boundaries=np.flatnonzero(np.diff(np.flatnonzero(valid)) > 1) + 1,
        )


def read_ulog(raw, name):
    log = ULog(BytesIO(raw), list(TOPICS) + ["sensor_selection"])
    if log.file_corruption:
        raise ValueError("pyulog 检测到损坏的 ULog")
    tracks, notes = [], []
    for item in log.data_list:
        if item.name == "sensor_selection":
            for k in ("gyro_device_id", "accel_device_id"):
                if k in item.data:
                    notes.append(
                        f"sensor_selection {k}（全日志）: "
                        + ", ".join(map(str, np.unique(item.data[k])))
                    )
            continue
        try:
            if item.name == "sensor_combined":
                reader = combined_streams
            elif item.name.endswith("_fifo"):
                reader = fifo_streams
            else:
                reader = vehicle_streams
            parsed = list(reader(item.data, item.name, item.multi_id))
            if not parsed:
                raise ValueError("没有有效样本")
            tracks.extend(parsed)
        except ValueError as exc:
            notes.append(f"{item.name} [{item.multi_id}] 无法解析：{exc}")
    if not tracks:
        raise ValueError("；".join(notes) or "没有支持的 Topic")
    origin = log.start_timestamp * 1e-6
    if log.dropouts:
        notes.append(f"ULog 记录了 {len(log.dropouts)} 次 logger dropout（全文件）")
    for track in tracks:
        track.t -= origin
    return Recording(name, tracks, f"PX4 boot {origin:.9f} s", notes).prepare()


def read_text(raw, name, time_unit="auto", gyro_unit="UNKNOWN", accel_unit="UNKNOWN"):
    text = raw.decode("utf-8-sig")
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        raise ValueError("空文件")
    sep = "," if "," in lines[0] else None
    first = [s.strip().lower() for s in lines[0].split(sep)]
    header_unit = None
    try:
        float(first[0])
    except ValueError:
        names = ["gyro_x", "gyro_y", "gyro_z", "acc_x", "acc_y", "acc_z"]
        match = re.fullmatch(r"timestamp(?:_(s|ms|us|ns))?", first[0])
        if not match or first[1:] != names:
            raise ValueError(
                "表头应为 timestamp,gyro_x,gyro_y,gyro_z,acc_x,acc_y,acc_z（timestamp 可带 _s/_ms/_us/_ns）"
            )
        header_unit = match.group(1)
        lines.pop(0)
    if len(lines) < 2:
        raise ValueError("至少需要两行样本")
    # Subtract the native time origin before converting nanosecond epochs to float64.
    a = np.loadtxt(
        StringIO("\n".join(lines)), delimiter=sep, dtype=np.longdouble, ndmin=2
    )
    if a.shape[1] != 7 or not np.isfinite(a[:, 0]).all():
        raise ValueError("需要七列数值及有限时间戳")
    times = np.asarray(a[:, 0] - a[0, 0], dtype=float)
    unit = time_unit
    note = "手动指定"
    if unit == "auto":
        unit = header_unit
        note = "表头"
        if not unit:
            interval = np.diff(times)
            positive = interval[interval > 0]
            med = np.median(positive) if positive.size else 0
            opts = [
                k for k, v in TIME_UNITS.items() if med and 50 <= 1 / (med * v) <= 5000
            ]
            if len(opts) != 1:
                raise ValueError(
                    "时间戳单位不确定，请在导入设置中明确选择 s/ms/us/ns 后重试"
                )
            unit = opts[0]
            note = "根据 50–5000 Hz 范围推断，可在导入设置中更改后重新导入"
    if unit not in TIME_UNITS:
        raise ValueError("不支持的时间戳单位")
    times *= TIME_UNITS[unit]
    tracks = []
    for kind, idx, source, valid_units in [
        (
            "gyro",
            1,
            gyro_unit,
            {
                "UNKNOWN": ("UNKNOWN", 1),
                "rad/s": ("rad/s", 1),
                "deg/s": ("rad/s", np.pi / 180),
            },
        ),
        (
            "accel",
            4,
            accel_unit,
            {"UNKNOWN": ("UNKNOWN", 1), "m/s²": ("m/s²", 1), "g": ("m/s²", 9.80665)},
        ),
    ]:
        if source not in valid_units:
            raise ValueError("不支持的物理单位")
        out, factor = valid_units[source]
        xyz = np.asarray(a[:, idx : idx + 3], dtype=float) * factor
        valid = np.isfinite(xyz).all(axis=1)
        if valid.any():
            tracks.append(
                Track(
                    kind,
                    "text",
                    0,
                    "UNKNOWN",
                    out,
                    times[valid],
                    xyz[valid],
                    "文件 timestamp",
                    invalid=int((~valid).sum()),
                    invalid_boundaries=np.flatnonzero(
                        np.diff(np.flatnonzero(valid)) > 1
                    )
                    + 1,
                )
            )
    origin = Decimal(lines[0].split(sep)[0]) * Decimal(str(TIME_UNITS[unit]))
    return Recording(
        name,
        tracks,
        f"文件 timestamp {format(origin, 'f')} s",
        [
            f"时间单位 {unit}（{note}）；输入物理单位 Gyro {gyro_unit} / Accel {accel_unit}"
        ],
    ).prepare()


def read_file(raw, name, **opts):
    ext = Path(name).suffix.lower()
    if ext == ".ulg":
        return read_ulog(raw, name)
    if ext in (".csv", ".txt"):
        return read_text(raw, name, **opts)
    raise ValueError("支持 .ulg、.csv 和 .txt")
