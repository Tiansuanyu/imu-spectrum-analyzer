import unittest

import numpy as np
from scipy import signal

from test_analysis import track
from imu_io import combined_streams, fifo_clock_fits, fifo_streams, vehicle_streams
from spectrum import estimate, peak_stats, welch_uncertainty


class MeasurementTests(unittest.TestCase):
    def test_off_bin_rms_independent_of_grid(self):
        for fs, n in [(400, 128), (400, 512), (2000, 512), (2000, 1024)]:
            t = np.arange(4 * fs) / fs
            x = 0.5 * np.cos(2 * np.pi * 108.5 * t)
            r = estimate(track(t, x), 0, 4, "welch", n)
            p = peak_stats(r["freq"], r["values"][0], 108.5, 12, "welch", r["upper_hz"])
            self.assertTrue(p["band_complete"])
            for field in ("band_rms", "lobe_rms"):
                self.assertAlmostEqual(p[field], 0.5 / np.sqrt(2), delta=0.0005)
        t = np.arange(800) / 400
        x = np.sin(2 * np.pi * 50.25 * t)
        r = estimate(track(t, x), 0, 2, "fft")
        self.assertAlmostEqual(20 * np.log10(max(r["values"][0])), -1.4236, places=3)

    def test_band_without_peak_and_endpoint_bins(self):
        for n in (127, 128):
            f = np.fft.rfftfreq(n, 1 / 400)
            y = np.ones_like(f)
            p = peak_stats(f, y, 100, 100, "welch", 200)
            self.assertIsNone(p["frequency"])
            self.assertAlmostEqual(p["band_power"], sum(y) * 400 / n)
            self.assertTrue(p["band_complete"])
            self.assertFalse(peak_stats(f, y, 5, 10, "welch", 200)["band_complete"])

    def test_white_noise_fixed_bin_coverage(self):
        dof, (low, high) = welch_uncertainty([2], 512, 256)
        self.assertAlmostEqual(dof, 4 / (1 + 1 / 36))
        self.assertEqual(welch_uncertainty([1, 1], 512, 256)[0], 4)
        noise = np.random.default_rng(853).normal(size=(4000, 800))
        _, p = signal.welch(noise, 400, nperseg=512, noverlap=256, window="hann")
        covered = (p[:, 100] * low <= 2 / 400) & (p[:, 100] * high >= 2 / 400)
        self.assertLess(abs(covered.mean() - 0.90), 0.02)

    def test_packet_jitter_drift_gap_and_clipping(self):
        for batch in (8, 32):
            packets = 640
            n = np.full(packets, batch, dtype="u1")
            dt = 125
            period = dt * 1.015
            ids = np.arange(batch * packets).reshape(-1, batch)
            ids[packets // 2 :] += batch  # one absent packet
            offset = np.random.default_rng(batch).uniform(-30, 30, packets)
            anchors = np.rint(100_000 + ids[:, -1] * period + offset).astype("u8")
            axis = np.rint(
                9000 * np.sin(2 * np.pi * 1500 * ids * period * 1e-6)
            ).astype("i2")
            data = dict(
                timestamp_sample=anchors,
                samples=n,
                dt=np.full(packets, dt),
                scale=np.ones(packets),
            )
            for i in range(batch):
                for name in "xyz":
                    data[f"{name}[{i}]"] = axis[:, i].copy()
            data["z[0]"][2] = -32768
            (t,) = fifo_streams(data, "sensor_gyro_fifo", 0)
            original = t.t.copy()
            t.inspect()
            self.assertEqual(t.quality["clipping_xyz"], [0, 0, 1])
            self.assertGreater(len(t.breaks), 1)
            self.assertEqual(t.analysis_breaks.tolist(), [packets * batch // 2])
            r = estimate(t, 0, 6, "welch", 1024, strategy="standard")
            self.assertEqual(r["used_segments"], 2)
            self.assertEqual(r["clipping_xyz"], [0, 0, 1])
            self.assertFalse(r["resampled"])
            self.assertTrue(
                all(p["clock_model"] == "fifo_anchor_fit" for p in r["segments"])
            )
            self.assertLess(
                abs(np.asarray(r["freq"])[np.argmax(r["values"][0])] - 1500),
                r["df"] / 2,
            )
            self.assertAlmostEqual(
                sum(r["values"][0]) * r["df"] / 9000**2, 0.5, places=4
            )
            np.testing.assert_array_equal(t.t, original)
            self.assertIn("error", estimate(t, 0, 6, "welch", 1024, strategy="strict"))

    def test_fifo_single_missing_sample_and_untrusted_anchors(self):
        n = np.tile([4, 8, 16], 80)
        dt = np.full(len(n), 125.0)
        ends = n.cumsum() - 1
        stamps = 100000 + ends * 125
        stamps[120:] += 125  # missing one sample, not an entire packet
        fits = fifo_clock_fits(stamps, n, dt)
        self.assertEqual(
            [(a, b) for a, b, *_ in fits], [(0, sum(n[:120])), (sum(n[:120]), sum(n))]
        )
        # Slow excursions can pass the local delta check but violate the
        # residual bound for a constant clock over the entire run.
        drift = 125 * np.sin(np.arange(len(n)) / 20)
        self.assertEqual(fifo_clock_fits(100000 + ends * 125 + drift, n, dt), [])
        self.assertEqual(fifo_clock_fits(stamps, np.ones_like(n), dt), [])

    def test_clipping_flags_only_for_retained_rows(self):
        data = dict(
            timestamp=np.array([100, 200, 300]),
            gyro_clipping=np.array([1, 3, 4]),
            accelerometer_timestamp_relative=np.array([0, 2147483647, 0]),
            accelerometer_clipping=np.array([2, 7, 4]),
        )
        for base in ("gyro_rad", "accelerometer_m_s2"):
            for i in range(3):
                data[f"{base}[{i}]"] = np.zeros(3)
        g, a = combined_streams(data, "sensor_combined", 0)
        for t in (g, a):
            t.inspect()
        self.assertEqual(g.quality["clipping_xyz"], [2, 1, 1])
        self.assertEqual(a.quality["clipping_xyz"], [0, 1, 1])

    def test_vehicle_output_uses_sample_clock(self):
        data = {
            "timestamp": np.arange(5) + 9000,
            "timestamp_sample": np.arange(5) + 200,
            "xyz[0]": [0.0, 1.0, float("nan"), 2.0, 3.0],
            "xyz[1]": np.zeros(5),
            "xyz[2]": np.zeros(5),
        }
        for topic, kind in (
            ("vehicle_angular_velocity", "gyro"),
            ("vehicle_acceleration", "accel"),
        ):
            (t,) = vehicle_streams(data, topic, 2)
            t.inspect()
            self.assertEqual((t.kind, t.instance, t.invalid), (kind, 2, 1))
            np.testing.assert_allclose(t.t, np.array([200, 201, 203, 204]) * 1e-6)
            self.assertEqual(t.breaks.tolist(), [2])
