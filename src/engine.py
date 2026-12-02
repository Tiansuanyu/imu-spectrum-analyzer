"""Worker-local recording store. Files and numerical results live in memory."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from imu_io import read_file
from spectrum import automatic_length, continuous_runs, estimate, peak_stats, waveform

recordings = {}


def ingest(name, options, data):
    opts = json.loads(options)
    raw = data.to_py()
    suffix = Path(name).suffix.lower()
    digest = hashlib.sha256(raw)
    digest.update(repr((suffix, sorted(opts.items()))).encode())
    key = digest.hexdigest()
    if key not in recordings:
        recordings[key] = read_file(raw, name, **opts)
    rec = recordings[key]
    return json.dumps(
        dict(
            id=key,
            file=name,
            format=suffix[1:].upper(),
            origin=rec.origin,
            notes=rec.notes,
            telemetry=list(rec.telemetry),
            tracks=[track.meta() for track in rec.tracks],
        )
    )


def get_track(file_id, key):
    return next(track for track in recordings[file_id].tracks if track.key == key)


def wave(file_id, key, bounds):
    return json.dumps(waveform(get_track(file_id, key), **json.loads(bounds)))


@lru_cache(maxsize=16)
def cached_estimate(
    file_id,
    key,
    start,
    end,
    method,
    length,
    overlap,
    strategy,
    taper="hann",
    detrend="constant",
):
    return estimate(
        get_track(file_id, key),
        start,
        end,
        method,
        length,
        overlap,
        strategy,
        arrays=True,
        taper=taper,
        detrend=detrend,
    )


@lru_cache(maxsize=32)
def preferred_length(file_id, key, start, end, overlap, strategy, min_windows=2):
    runs = continuous_runs(get_track(file_id, key), start, end, strategy)
    lengths = [r.stop - r.start for r in runs]
    if max(lengths, default=0) >= 8:
        return automatic_length(lengths, overlap, strategy, min_windows)
    return None


def forget(file_id):
    recordings.pop(file_id, None)
    cached_estimate.cache_clear()
    preferred_length.cache_clear()


def spectrum(params, buffers=False):
    p = json.loads(params)
    rows = []
    strategy = p.get("strategy", "strict")
    requests = []
    common = {}
    for item in p["channels"]:
        track = get_track(item["id"], item["key"])
        start = p["start"] - item.get("offset", 0)
        end = p["end"] - item.get("offset", 0)
        requests.append((item, track.kind, start, end))
        if p["method"] == "welch" and p["nperseg"] == "auto":
            n = preferred_length(
                item["id"],
                item["key"],
                start,
                end,
                p["overlap"],
                strategy,
                p.get("min_windows", 2),
            )
            if n is not None:
                common[track.kind] = min(n, common.get(track.kind, n))
    for item, kind, start, end in requests:
        result = cached_estimate(
            item["id"],
            item["key"],
            start,
            end,
            p["method"],
            common.get(kind, p["nperseg"]),
            p["overlap"],
            strategy,
            p.get("taper", "hann"),
            p.get("detrend", "constant"),
        )
        peaks = [
            peak_stats(
                result["freq"],
                axis,
                p["target"],
                p["radius"],
                p["method"],
                result["upper_hz"],
                p.get("taper", "hann"),
                result.get("enbw_hz"),
            )
            for axis in result.get("values", ())
        ]
        if "freq" in result:
            arrays = [result["freq"], *result["values"]]
            exported = (
                [memoryview(np.ascontiguousarray(a)) for a in arrays]
                if buffers
                else [a.tolist() for a in arrays]
            )
            result = dict(result, freq=exported[0], values=exported[1:])
        rows.append(dict(id=item["id"], key=item["key"], result=result, peaks=peaks))
    return rows if buffers else json.dumps(rows, allow_nan=False)


def diagnose(params):
    from diagnostics import diagnostic, noise_test

    p = json.loads(params)
    rec = recordings[p["id"]]
    track = get_track(p["id"], p["key"])
    if p["mode"] == "noise":
        result = cached_estimate(
            p["id"],
            p["key"],
            p["start"] - p["offset"],
            p["end"] - p["offset"],
            p["method"],
            p["actual_n"],
            p["overlap"],
            p["strategy"],
            p["taper"],
            p["detrend"],
        )
        output = noise_test(result, p["axis"], p, peak_stats)
    else:
        ref = (
            get_track(p["ref_id"], p["ref_key"])
            if p["mode"] in ("align", "transfer")
            else None
        )
        output = diagnostic(rec, track, ref, p)
    return json.dumps(output, allow_nan=False)
