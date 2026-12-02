import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from scipy import signal

from test_analysis import fifo_ulog, read_file, track
import engine
from spectrum import estimate


def tone(t, hz):
    return np.sin(2 * np.pi * hz * t)


class ShortWindowTests(unittest.TestCase):
    def test_auto_against_scipy(self):
        for fs, samples, n, windows, hz in [
            (400, 800, 512, 2, 48),
            (400, 200, 128, 2, 48),
            (2000, 4000, 1024, 6, 509),
        ]:
            with self.subTest(fs=fs, samples=samples):
                t = np.arange(samples) / fs
                x = tone(t, hz)
                r = estimate(
                    track(t, x), 0, samples / fs, "welch", "auto", 0.5, "standard"
                )
                f, y = signal.welch(x, fs, window="hann", nperseg=n, noverlap=n // 2)
                self.assertEqual((r["nperseg"], r["windows"]), (n, windows))
                self.assertAlmostEqual(r["df"], fs / n)
                np.testing.assert_allclose(r["freq"], f)
                np.testing.assert_allclose(r["values"], np.tile(y, (3, 1)), atol=1e-14)
                self.assertLess(abs(f[np.argmax(y)] - hz), fs / n / 2)

    def test_disjoint_window_weighting_and_strict(self):
        fs, n = 400, 128
        lengths = [340, 220, 13]
        times = [
            start + np.arange(length) / fs
            for start, length in zip([0, 0.90, 1.7], lengths)
        ]
        xs = [
            gain * tone(t, 50) + dc
            for t, gain, dc in zip(times, [1, 4, 9], [3, -23, 100])
        ]
        series = track(np.concatenate(times), np.concatenate(xs))
        r = estimate(series, 0, 2, "welch", n, 0.5, "standard")
        expected = [
            signal.welch(x, fs, window="hann", nperseg=n, noverlap=64)[1]
            for x in xs[:2]
        ]
        self.assertEqual(
            (r["intervals"], r["used_segments"], r["windows"], r["used"]),
            (3, 2, 6, 512),
        )
        np.testing.assert_allclose(
            r["values"][0], (4 * expected[0] + 2 * expected[1]) / 6, atol=1e-14
        )
        strict = estimate(series, 0, 2, "welch", n, 0.5, "strict")
        np.testing.assert_allclose(strict["values"][0], expected[0], atol=1e-14)
        self.assertEqual((strict["used_segments"], strict["windows"]), (1, 4))
        self.assertIn(
            "N=512", estimate(series, 0, 2, "welch", 512, 0.5, "standard")["error"]
        )
        fft = estimate(series, 0, 2, "fft", strategy="standard")
        self.assertEqual(
            (fft["used"], fft["used_segments"], len(fft["freq"])), (340, 1, 171)
        )
        self.assertAlmostEqual(fft["df"], fs / 340)
        self.assertAlmostEqual(fft["used_duration"], 339 / fs)

    def test_different_segment_clocks(self):
        ts = [np.arange(260) / 400, 1 + np.arange(260) / 380]
        series = track(np.concatenate(ts), tone(np.concatenate(ts), 50))
        r = estimate(series, 0, 2, "welch", 128, 0.5, "standard")
        self.assertLessEqual(r["freq"][-1], 190)
        powers = []
        for t, fs in zip(ts, [400, 380]):
            f, y = signal.welch(tone(t, 50), fs, window="hann", nperseg=128)
            centers = np.asarray(r["freq"])
            dest = np.r_[0, (centers[:-1] + centers[1:]) / 2, r["upper_hz"]]
            source = np.r_[0, (f[:-1] + f[1:]) / 2, fs / 2]
            cumulative = np.r_[0, np.cumsum(y) * f[1]]
            powers.append(np.diff(np.interp(dest, source, cumulative)) / r["df"])
        np.testing.assert_allclose(r["values"][0], np.mean(powers, axis=0), atol=1e-14)

    def test_auto_joint_length(self):
        channels = []
        recordings = {}
        for i, length in enumerate([800, 200, 6]):
            raw = "\n".join(f"{j / 400} 1 2 3 4 5 6" for j in range(length)).encode()
            key = str(i)
            recordings[key] = read_file(raw, "test.txt", time_unit="s")
            channels.append(dict(id=key, key="0"))
        # A short gyro channel should not lower the FFT length of the accel group.
        channels.append(dict(id="0", key="1"))
        p = dict(
            start=0,
            end=2,
            method="welch",
            nperseg="auto",
            strategy="standard",
            overlap=0.5,
            target=50,
            radius=3,
            channels=channels,
        )
        engine.cached_estimate.cache_clear()
        engine.preferred_length.cache_clear()
        with patch.dict(engine.recordings, recordings):
            rows = json.loads(engine.spectrum(json.dumps(p)))
        results = [row["result"] for row in rows]
        self.assertEqual([results[i]["nperseg"] for i in (0, 1, 3)], [128, 128, 512])
        self.assertIn("error", results[2])

    def test_single_window_and_fifo_jitter(self):
        t = np.arange(9) / 400
        r = estimate(track(t, t), 0, 1, "welch", "auto", 0.5, "standard")
        self.assertEqual((r["windows"], r["nperseg"]), (1, 8))
        self.assertIn("稳定性有限", "".join(r["notes"]))
        # Shift complete FIFO packets by +/-25 us, leaving intra-packet dt intact.
        import struct

        raw = bytearray(fifo_ulog())
        pos = 16
        shifts = iter([25, -25] * 4)
        while pos < len(raw):
            length, kind = struct.unpack_from("<Hc", raw, pos)
            if kind == b"D" and struct.unpack_from("<H", raw, pos + 3)[0] == 0:
                anchor = pos + 3 + 2 + 8
                stamp = struct.unpack_from("<Q", raw, anchor)[0]
                struct.pack_into("<Q", raw, anchor, stamp + next(shifts))
            pos += 3 + length
        gyro = next(
            t
            for t in read_file(raw, "synth.ulg").tracks
            if t.kind == "gyro" and t.instance == 0
        )
        np.testing.assert_allclose(np.diff(gyro.t[:3]), 0.0005)
        self.assertEqual(
            (
                gyro.quality["gaps"],
                gyro.quality["irregular"],
                gyro.quality["longest_n"],
            ),
            (0, 0, 24),
        )
        self.assertTrue(estimate(gyro, 0, 1, "fft")["resampled"])

    def test_long_strict_against_scipy(self):
        t = np.arange(60000) / 2000
        x = tone(t, 509)
        r = estimate(track(t, x), 0, 30, "welch", 1024, 0.5, "strict")
        f, y = signal.welch(x, 2000, window="hann", nperseg=1024, noverlap=512)
        np.testing.assert_allclose(r["freq"], f)
        np.testing.assert_allclose(r["values"][0], y, atol=1e-14)
        self.assertEqual((r["windows"], r["used"]), (116, 59904))

    @unittest.skipUnless(
        os.getenv("IMU_HOVER_ULOG") and os.getenv("IMU_REFERENCE_SPECTRUM"),
        "Optional local flight log and original spectrum.py",
    )
    def test_real_hover_against_original(self):
        path = Path(os.environ["IMU_HOVER_ULOG"])
        spec = importlib.util.spec_from_file_location(
            "original_dsp", os.environ["IMU_REFERENCE_SPECTRUM"]
        )
        ref = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ref)
        tracks = read_file(path.read_bytes(), path.name).tracks
        self.assertTrue(
            {"sensor_gyro_fifo", "sensor_accel_fifo", "sensor_combined"}
            <= {t.topic for t in tracks}
        )
        for t in tracks:
            if t.topic not in {
                "sensor_gyro_fifo",
                "sensor_accel_fifo",
                "sensor_combined",
            }:
                continue  # These are the three topics supported by the historical release.
            old = ref.estimate(t, 30, 60, "welch", 1024, 0.5)
            new = estimate(t, 30, 60, "welch", 1024, 0.5, "strict")
            for field in ("used", "windows", "selected", "resampled", "used_range"):
                self.assertEqual(new[field], old[field])
            np.testing.assert_allclose(new["freq"], old["freq"], rtol=0, atol=1e-12)
            np.testing.assert_allclose(
                new["values"], old["values"], rtol=1e-8, atol=1e-12
            )
