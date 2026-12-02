import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from scipy import signal

from test_analysis import track
from diagnostics import alignment, allan, paired, stft, transfer, noise_test
from imu_io import read_text, read_ulog
from spectrum import estimate, peak_stats, sinc_sample, waveform


class DiagnosticsTests(unittest.TestCase):
    def test_transfer_pure_delay_and_gain(self):
        fs = 400
        x = np.random.default_rng(3).normal(size=40000)
        y = np.r_[np.zeros(3), 0.5 * x[:-3]]
        curves, k = transfer(x, y, fs, 512, 0.5, "hann", "constant")
        self.assertEqual(k, 155)
        for c, expected, delta in zip(
            curves, [-6.0206, -135, 7.5, 1], [0.08, 0.8, 1.8, 0.01]
        ):
            near = min(c["xy"], key=lambda pair: abs(pair[0] - 50))
            self.assertAlmostEqual(near[1], expected, delta=delta)
        self.assertAlmostEqual(alignment(x, y, fs)[0], -3 / fs)
        sine = np.sin(2 * np.pi * np.arange(800) / 20)
        self.assertIsNone(alignment(sine, sine, fs)[0])
        with self.assertRaisesRegex(ValueError, "3 个"):
            transfer(x[:520], y[:520], fs, 512, 0.5, "hann", "constant")
        independent = np.random.default_rng(7).normal(size=len(x))
        self.assertTrue(
            all(
                p[1] is None
                for p in transfer(x, independent, fs, 512, 0.5, "hann", "constant")[0][
                    0
                ]["xy"]
            )
        )

    def test_pair_different_clocks_and_gap(self):
        fast = np.arange(9000) / 1000
        slow = np.r_[np.arange(300) / 200, 3.001 + np.arange(1000) / 200]
        xx = track(fast, np.sin(2 * np.pi * 20 * fast) + np.sin(2 * np.pi * 180 * fast))
        yy = track(slow, np.sin(2 * np.pi * 20 * slow))
        g, x, y, fs = paired(xx, yy, 0, 8, 0, 0, 0)
        self.assertAlmostEqual(fs, 200)
        self.assertGreaterEqual(g[0], 3.001 - 1e-10)
        np.testing.assert_allclose(x[20:-20], y[20:-20], atol=0.005)

    def test_time_frequency_and_allan(self):
        fs = 256
        t = np.arange(4096) / fs
        x = np.sin(2 * np.pi * np.where(t < 8, 32, 64) * t)
        h = stft(x, t, fs, 128, 64, "hann", "constant", (10, 90))
        with self.assertRaisesRegex(ValueError, "功率为零"):
            stft(np.zeros_like(x), t, fs, 128, 64, "hann", "constant", (10, 90))
        self.assertEqual(h["total_windows"], 63)
        self.assertEqual(h["freq"][np.argmax(h["db"][0])], 32)
        self.assertEqual(h["freq"][np.argmax(h["db"][-1])], 64)
        x = np.random.default_rng(5).normal(size=65536)
        curves, notes = allan(x, fs, "rad/s")
        self.assertIn("密度", "".join(notes))
        for tau, v in curves[1]["xy"][:10]:
            m = round(tau * fs)
            self.assertAlmostEqual(v, 1 / m, delta=0.04 / m)
        self.assertAlmostEqual(curves[1]["xy"][0][1], 0.5 * np.mean(np.diff(x) ** 2))

    def test_window_detrend_interpolated_tone(self):
        fs = 400
        t = np.arange(4096) / fs
        x = 10 * t + np.cos(2 * np.pi * 53.3 * t)
        for taper in ["hann", "blackmanharris", "flattop"]:
            r = estimate(track(t, x), 0, 12, nperseg=256, taper=taper, detrend="linear")
            f, y = signal.welch(x, fs, window=taper, nperseg=256, detrend="linear")
            np.testing.assert_allclose(r["values"][0], y, atol=1e-12)
        x = np.cos(2 * np.pi * 53.325 * t)
        r = estimate(track(t, x), 0, 12, method="fft")
        p = peak_stats(r["freq"], r["values"][0], 53, 2, "fft")
        self.assertAlmostEqual(p["interpolated_hz"], 53.325, places=6)
        self.assertAlmostEqual(p["interpolated_amplitude"], 1, places=6)

    def test_sinc_probe_matches_measured_error(self):
        g = np.arange(300) / 400
        t = g + 0.00017 * np.sin(np.arange(300) * 0.07)
        x = np.exp(2j * np.pi * 160 * t)
        out, bounds = sinc_sample(t, np.column_stack([x.real, x.imag]), g, 400)
        gain = 20 * np.log10(np.hypot(out[:, 0], out[:, 1]))
        np.testing.assert_allclose(bounds, [gain.min(), gain.max()], atol=1e-10)
        z = out[16:-16, 0] + 1j * out[16:-16, 1]
        self.assertLess(abs(z - np.exp(2j * np.pi * 160 * g[16:-16])).max(), 0.03)

    def test_text_counter_and_clipping_locations(self):
        header = "counter;acc_z;gyro_y;gyro_x;gyro_z;acc_y;acc_x;timestamp_us"
        rows = [
            f"{c};6;2;1;3;5;4;{i // 4 * 500}"
            for i, c in enumerate([4, 5, 6, 7, 10, 11, 12, 13])
        ]
        raw = (header + "\n" + "\n".join(rows)).encode()
        tr = read_text(raw, "batch.csv", clock_mode="counter", nominal_hz=8000).tracks[
            0
        ]
        np.testing.assert_allclose(tr.t, np.array([0, 1, 2, 3, 6, 7, 8, 9]) / 8000)
        self.assertEqual(tr.breaks.tolist(), [4])
        self.assertEqual(tr.source_t[2], 0)
        np.testing.assert_allclose(tr.xyz[0], [1, 2, 3])
        odr = read_text(raw, "batch.csv", clock_mode="odr", nominal_hz=8000).tracks[0]
        self.assertFalse(len(odr.breaks))
        tr.clipping = (np.array([6]), np.array([2]), np.array([2]))
        rows = waveform(tr, budget=3, start=tr.t[1], end=tr.t[6])
        hits = [(r[0], r[-1]) for r in rows if len(r) == 5]
        self.assertEqual(hits, [(tr.t[2], 6), (tr.t[6], 1)])

    def test_fast_auto_units(self):
        raw = "\n".join(f"{125 * i} 0 0 0 0 0 0" for i in range(8)).encode()
        r = read_text(raw, "imu.txt", time_unit="auto_fast")
        self.assertAlmostEqual(r.tracks[0].quality["fs"], 8000)

    def test_esc_validity_and_output_mask(self):
        def item(name, data):
            return SimpleNamespace(name=name, data=data, multi_id=0)

        stamp = np.arange(3, dtype=np.uint64) * 2500 + 1000000
        rows = [
            item(
                "vehicle_acceleration",
                dict(
                    timestamp_sample=stamp,
                    **{f"xyz[{i}]": np.ones(3) for i in range(3)},
                ),
            ),
            item(
                "esc_status",
                dict(
                    timestamp=stamp,
                    esc_count=np.ones(3),
                    esc_online_flags=np.array([1, 0, 1]),
                    **{
                        "esc[0].esc_rpm": np.array([300, 999, 500]),
                        "esc[0].timestamp": stamp,
                    },
                ),
            ),
            item(
                "actuator_outputs",
                dict(
                    timestamp=stamp,
                    noutputs=np.array([0, 1, 1]),
                    **{"output[0]": np.ones(3)},
                ),
            ),
        ]
        log = SimpleNamespace(
            file_corruption=False, start_timestamp=1000000, data_list=rows, dropouts=[]
        )
        with patch("imu_io.ULog", return_value=log):
            rec = read_ulog(b"", "a.ulg")
        self.assertEqual(len(rec.telemetry), 2)
        np.testing.assert_equal(
            next(val for key, (_, val) in rec.telemetry.items() if "RPM" in key),
            [300, 500],
        )

    def test_white_noise_scan_and_tone(self):
        t = np.arange(800) / 400
        x = np.random.default_rng(7).normal(size=len(t)) + 0.9 * np.sin(
            2 * np.pi * 75 * t
        )
        r = estimate(track(t, x), 0, 2, nperseg=128)
        p = dict(
            method="welch",
            target=75,
            radius=4,
            taper="hann",
            overlap=0.5,
            detrend="constant",
        )
        self.assertNotIn("未达到", noise_test(r, 0, p, peak_stats)["notes"][0])
