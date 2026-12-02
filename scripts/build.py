"""Build a self-contained static site with checksum-verified runtime assets."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/assets"
DIST = ROOT / "dist"


def prepare(asset):
    target = CACHE / asset["name"]
    if target.is_file() and sha256(target.read_bytes()).hexdigest() == asset["sha256"]:
        return target
    with TemporaryDirectory(dir=CACHE) as folder:
        temp = Path(folder) / "download"
        subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--silent",
                "--show-error",
                "--retry",
                "3",
                "--max-time",
                "180",
                asset["url"],
                "--output",
                str(temp),
            ],
            check=True,
        )
        if sha256(temp.read_bytes()).hexdigest() != asset["sha256"]:
            raise ValueError(f"Checksum mismatch: {target.name}")
        temp.replace(target)
    return target


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    runtime = DIST / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    assets = json.loads((ROOT / "scripts/assets.json").read_text())
    with ThreadPoolExecutor(max_workers=4) as pool:
        for asset in pool.map(prepare, assets):
            copy2(asset, runtime)
    sources = [
        "index.html",
        "LICENSE",
        "THIRD-PARTY.txt",
        "src/style.css",
        "src/app.js",
        "src/charts.js",
        "src/client.js",
        "src/worker.js",
        "src/imu_io.py",
        "src/spectrum.py",
        "src/engine.py",
        "src/diagnostics.py",
        "src/diagnostics.js",
        "src/vendor/echarts.min.js",
        "src/vendor/ECHARTS-LICENSE",
        "src/vendor/ECHARTS-NOTICE",
        "src/vendor/LICENSE-d3",
        "examples/01_Baseline.csv",
        "examples/02_3rd.csv",
        "examples/03_4th.csv",
    ]
    for name in sources:
        target = DIST / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(ROOT / name, target)
    expected = set(sources) | {".nojekyll"} | {"runtime/" + a["name"] for a in assets}
    extra = [
        str(p.relative_to(DIST))
        for p in DIST.rglob("*")
        if p.is_file() and p.relative_to(DIST).as_posix() not in expected
    ]
    if extra:
        raise ValueError(
            "Unexpected files in dist; review before publishing: " + ", ".join(extra)
        )
    (DIST / ".nojekyll").touch()


if __name__ == "__main__":
    main()
