"""Paired causal Butterworth examples driven by the same synthetic recording."""

from pathlib import Path
import numpy as np
from scipy import signal


def write_example(path, fs, duration, frequency, order):
    t = np.arange(round(duration * fs)) / fs
    rng = np.random.default_rng(20261127)
    axes = [
        (1 + 0.15 * i) * np.sin(2 * np.pi * frequency * t + 0.3 * i)
        + 0.14 * np.sin(2 * np.pi * 36 * t)
        + rng.normal(0, 0.06, len(t))
        for i in range(6)
    ]
    xyz = np.column_stack(axes)
    if order:
        sos = signal.butter(order, 80, fs=fs, output="sos")
        xyz = signal.sosfilt(sos, xyz, axis=0)
    # Common mechanical input, independent readout noise in each measurement.
    readout = np.random.default_rng(91307 + order)
    xyz += readout.normal(0, 0.006, xyz.shape)
    np.savetxt(
        path,
        np.column_stack([t, xyz]),
        fmt="%.7f",
        delimiter=",",
        header="timestamp_s,gyro_x,gyro_y,gyro_z,acc_x,acc_y,acc_z",
        comments="",
    )


if __name__ == "__main__":
    for name, order in [("01_Baseline", 0), ("02_3rd", 3), ("03_4th", 4)]:
        write_example(Path(__file__).with_name(name + ".csv"), 400, 8, 108.5, order)
