"""Worker-local recording store. Files and numerical results live in memory."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from imu_io import read_file
from spectrum import estimate, peak_stats, waveform

recordings = {}


def ingest(name, options, data):
    opts = json.loads(options)
    raw = data.to_py()
    suffix = Path(name).suffix.lower()
    digest = hashlib.sha256(raw)
    digest.update(repr((suffix, sorted(opts.items()))).encode())
    key = digest.hexdigest()
    if key not in recordings:
        recordings[key] = read_file(
            raw if suffix == ".ulg" else bytes(raw), name, **opts
        )
    rec = recordings[key]
    return json.dumps(
        dict(
            id=key,
            file=name,
            format=suffix[1:].upper(),
            origin=rec.origin,
            notes=rec.notes,
            tracks=[track.meta() for track in rec.tracks],
        )
    )


def get_track(file_id, key):
    return next(track for track in recordings[file_id].tracks if track.key == key)


def wave(file_id, key, bounds):
    return json.dumps(waveform(get_track(file_id, key), **json.loads(bounds)))


@lru_cache(maxsize=16)
def cached_estimate(file_id, key, start, end, method, length, overlap):
    return estimate(get_track(file_id, key), start, end, method, length, overlap)


def spectrum(params):
    p = json.loads(params)
    rows = []
    for item in p["channels"]:
        offset = item.get("offset", 0)
        result = cached_estimate(
            item["id"],
            item["key"],
            p["start"] - offset,
            p["end"] - offset,
            p["method"],
            p["nperseg"],
            p["overlap"],
        )
        peaks = [
            peak_stats(result["freq"], axis, p["target"], p["radius"], p["method"])
            for axis in result.get("values", ())
        ]
        rows.append(dict(id=item["id"], key=item["key"], result=result, peaks=peaks))
    return json.dumps(rows, allow_nan=False)
