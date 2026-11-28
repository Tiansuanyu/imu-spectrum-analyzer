"""Small reproducible fixtures; gain factors illustrate overlays only."""

from pathlib import Path
import numpy as np


def write_example(path, fs, duration, frequency, gain):
    t = np.arange(round(duration * fs)) / fs
    rng = np.random.default_rng(20261127)
    axes = [
        gain * (1 + 0.15 * i) * np.sin(2 * np.pi * frequency * t + 0.3 * i)
        + 0.14 * np.sin(2 * np.pi * 36 * t)
        + rng.normal(0, 0.06, len(t))
        for i in range(6)
    ]
    np.savetxt(
        path,
        np.column_stack([t, *axes]),
        fmt="%.7f",
        delimiter=",",
        header="timestamp_s,gyro_x,gyro_y,gyro_z,acc_x,acc_y,acc_z",
        comments="",
    )


if __name__ == "__main__":
    for name, gain in [("01_Baseline", 1), ("02_3rd", 0.48), ("03_4th", 0.24)]:
        write_example(Path(__file__).with_name(name + ".csv"), 400, 8, 108.5, gain)
