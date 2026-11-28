from pathlib import Path
import struct
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from imu_io import read_file, Track, combined_streams
from spectrum import estimate, peak_stats, waveform


def track(t, x, dt=0.0):
    s = Track(
        "gyro", "text", 0, "UNKNOWN", "rad/s", t, np.column_stack([x] * 3), "test", dt
    )
    s.inspect()
    return s


def packet(kind, body):
    return struct.pack("<Hc", len(body), kind) + body


def fifo_ulog():
    prefix = b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 1_000_000)
    fields = "uint64_t timestamp;uint64_t timestamp_sample;uint32_t device_id;float dt;float scale;uint8_t samples;int16_t[4] x;int16_t[4] y;int16_t[4] z;"
    topics = ["sensor_gyro_fifo", "sensor_accel_fifo"]
    formats = [packet(b"F", (topic + ":" + fields).encode()) for topic in topics]
    records = []
    for idx, (name, inst, count, dt, scale) in enumerate(
        [
            (topics[0], 0, 3, 500, 0.25),
            (topics[0], 1, 2, 500, 0.5),
            (topics[1], 1, 4, 625, 0.125),
        ]
    ):
        records.append(packet(b"A", struct.pack("<BH", inst, idx) + name.encode()))
        for j in range(8):
            last = 1_010_000 + j * dt * count
            data = struct.pack(
                "<HQQIffB12h",
                idx,
                last + 9000,
                last,
                200 + idx,
                dt,
                scale,
                count,
                1,
                2,
                3,
                4,
                11,
                12,
                13,
                14,
                -4,
                -3,
                -2,
                -1,
            )
            records.append(packet(b"D", data))
    return prefix + b"".join(formats + records)


class SpectrumTests(unittest.TestCase):
    def test_tones_and_density(self):
        for fs, tone in [(400, 108.5), (2000, 509), (1600, 509)]:
            t = np.arange(4 * fs) / fs
            s = track(t, 2 * np.sin(2 * np.pi * tone * t) + 12)
            for method in ["fft", "welch"]:
                r = estimate(s, 0, 4, method, 2 * fs)
                f, y = np.asarray(r["freq"]), np.asarray(r["values"][0])
                self.assertAlmostEqual(f[np.argmax(y)], tone, places=6)
                if method == "fft":
                    self.assertAlmostEqual(y.max(), 2, places=6)
                    self.assertLess(y[0], 1e-10)
                else:
                    self.assertAlmostEqual(np.sum(y) * (f[1] - f[0]), 2, places=6)

    def test_fft_endpoints_and_odd_length(self):
        for n, k in [(400, 200), (401, 150)]:
            t = np.arange(n) / 400
            r = estimate(
                track(t, 3 * np.cos(2 * np.pi * k * np.arange(n) / n)), 0, 2, "fft"
            )
            self.assertAlmostEqual(r["values"][0][k], 3, places=8)
        # Windowed DC can be nonzero after unweighted demeaning.
        t = np.arange(400) / 400
        r = estimate(track(t, np.cos(2 * np.pi * t)), 0, 1, "fft")
        self.assertAlmostEqual(r["values"][0][0], 0.5, places=8)

    def test_gaps_and_jitter(self):
        t = np.r_[np.arange(200) / 400, 3 + np.arange(120) / 400]
        s = track(t, np.sin(t))
        self.assertEqual(s.quality["gaps"], 1)
        self.assertEqual(s.quality["longest_n"], 200)
        self.assertTrue(any(v[1] is None for v in waveform(s)))
        self.assertIn("error", estimate(s, 0, 5, "welch", 256))
        r = estimate(s, 0, 5, "fft")
        self.assertEqual((r["selected"], r["used"], r["intervals"]), (320, 200, 2))
        self.assertLess(r["used_range"][1], 0.5)
        t = np.arange(1000) / 400 + np.sin(np.arange(1000)) * 0.00003
        r = estimate(track(t, np.sin(t)), 0, 3, "welch", 256)
        self.assertTrue(r["resampled"])
        self.assertEqual(r["used"], 896)
        t = np.array([0, 0.01, 0.02, 0.02, 0.03, 0.01, 0.02])
        s = track(t, t, 0.01)
        self.assertGreater(s.quality["duplicates"], 0)
        self.assertEqual(s.quality["backwards"], 1)
        self.assertEqual(s.quality["longest_n"], 3)

    def test_explicit_invalid_sample_splits_regular_retained_times(self):
        # An explicit NaN between good rows must break continuity even if
        # the times of the retained rows happen to look perfectly uniform.
        rows = [f"{i} 1 2 3 4 5 6" for i in range(20)]
        rows.insert(10, "9.5 nan 2 3 4 5 6")
        rec = read_file("\n".join(rows).encode(), "missing.txt", time_unit="ms")
        gyro, accel = rec.tracks
        self.assertEqual(gyro.quality["invalid"], 1)
        self.assertEqual(gyro.quality["longest_n"], 10)
        self.assertEqual(accel.quality["invalid"], 0)
        self.assertIn("error", estimate(gyro, 0, 1, "welch", 16))

    def test_peak_reference(self):
        f = np.arange(101)
        y = np.ones(len(f))
        y[49] = 10
        for method, db in [("fft", 20), ("welch", 10)]:
            p = peak_stats(f, y, 50, 3, method)
            self.assertEqual(p["frequency"], 49)
            self.assertEqual(p["background"], 1)
            self.assertEqual(p["prominence_db"], db)
            self.assertEqual(p["background_bands"], [[40, 46], [52, 58]])
        self.assertIsNone(peak_stats(f, y, 101, 3, "welch")["frequency"])
        self.assertIsNone(peak_stats(f, y, 30, 3, "welch")["frequency"])


class ReaderTests(unittest.TestCase):
    def test_binary_ulogs(self):
        rec = read_file(fifo_ulog(), "batch.ulg")
        self.assertEqual(len(rec.tracks), 3)
        for s in rec.tracks:
            count, scale, dt = {
                ("gyro", 0): (3, 0.25, 500),
                ("gyro", 1): (2, 0.5, 500),
                ("accel", 1): (4, 0.125, 625),
            }[(s.kind, s.instance)]
            self.assertEqual(len(s.t), 8 * count)
            np.testing.assert_allclose(
                s.t[:count], 0.01 + np.arange(1 - count, 1) * dt / 1e6, atol=1e-12
            )
            np.testing.assert_allclose(
                s.xyz[:count, 0], np.arange(1, count + 1) * scale
            )
            np.testing.assert_allclose(
                s.xyz[:count, 1], np.arange(11, 11 + count) * scale
            )
            np.testing.assert_allclose(
                s.xyz[:count, 2], np.arange(-4, -4 + count) * scale
            )
        data = fifo_ulog().replace(b"timestamp_sample;", b"timestamp_badkey;")
        with self.assertRaisesRegex(ValueError, "timestamp_sample"):
            read_file(data, "wrong.ulg")

    def test_combined_clock(self):
        d = {
            "timestamp": np.array([10000, 11000, 12000], dtype="uint64"),
            "accelerometer_timestamp_relative": np.array([-300, 2147483647, 100]),
        }
        for base in ("gyro_rad", "accelerometer_m_s2"):
            for i in range(3):
                d[f"{base}[{i}]"] = np.array([i, -i, i + 4])
        g, a = combined_streams(d, "sensor_combined", 2)
        np.testing.assert_allclose(a.t, [0.0097, 0.0121])
        np.testing.assert_allclose(g.t, [0.01, 0.011, 0.012])
        self.assertEqual(a.invalid, 1)
        np.testing.assert_array_equal(a.xyz, [[0, 1, 2], [4, 5, 6]])

    def test_text_formats_units(self):
        for sep in (" ", ","):
            for name, step in [
                ("s", 0.0025),
                ("ms", 2.5),
                ("us", 2500),
                ("ns", 2500000),
            ]:
                text = "\n".join(
                    sep.join(map(str, [i * step, 180, 2, 3, 1, 5, 6])) for i in range(3)
                )
                r = read_file(
                    text.encode(), "gyro.txt", gyro_unit="deg/s", accel_unit="g"
                )
                self.assertIn("时间单位 " + name + "（", r.notes[0])
                self.assertAlmostEqual(r.tracks[0].quality["fs"], 400)
                self.assertAlmostEqual(r.tracks[0].xyz[0, 0], np.pi)
                self.assertAlmostEqual(r.tracks[1].xyz[0, 0], 9.80665)
        head = "timestamp_ns,gyro_x,gyro_y,gyro_z,acc_x,acc_y,acc_z\n"
        rows = "\n".join(
            str(1700000000123456789 + i * 1000) + ",0,0,0,1,1,1" for i in range(5)
        )
        r = read_file((head + rows).encode(), "epoch.csv")
        np.testing.assert_allclose(r.tracks[0].t, np.arange(5) * 1e-6, atol=1e-15)
        ambiguous = b"0 0 0 0 1 2 3\n.1 0 0 0 1 2 3"
        with self.assertRaisesRegex(ValueError, "不确定"):
            read_file(ambiguous, "x.txt")
        self.assertAlmostEqual(
            read_file(ambiguous, "x.txt", time_unit="s").tracks[0].quality["fs"], 10
        )
