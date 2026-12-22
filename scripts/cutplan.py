"""Allocate clean source regions, then validate the actual sheet or manual edit."""

import math
import re
import subprocess
import numpy as np

import media
import rhythm
from media import require, rate, span

FIELDS = [
    "id",
    "track",
    "source",
    "start",
    "end",
    "src_in",
    "src_out",
    "offset",
    "transition",
    "reason",
    "safe_head",
    "safe_tail",
    "src_fps",
    "tc_in",
    "tc_out",
]


def timecode(n, fps):
    seconds, f = divmod(n, round(fps))
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}:{f:02}"


def action_in(path, lo, hi, fps):
    """Rank an incoming action inside available slack by local motion, discount flashes."""
    if hi - lo < 3:
        return lo
    count = hi - lo + 2
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-ss",
        str(lo / fps),
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-frames:v",
        str(count),
        "-vf",
        "scale=80:46,format=gray",
        "-f",
        "rawvideo",
        "-",
    ]
    data = np.frombuffer(subprocess.check_output(cmd), np.uint8).reshape(-1, 46, 80)
    if len(data) < count:
        return lo
    d = np.diff(data.astype(float), axis=0)
    motion = np.mean(np.abs(d - d.mean(axis=(1, 2), keepdims=True)), axis=(1, 2))
    motion[motion > 32] = 0
    return lo + int(np.argmax(motion))


def allocate(root, cfg, intervals, warnings):
    fps = cfg["fps"]
    info = cfg["media"]
    pool = {name: [pair.copy() for pair in windows] for name, windows in cfg["safe"].items()}
    used = {}
    cuts = []
    for index, block in enumerate(intervals):
        start, stop = block["start"], block["end"]
        while start < stop:
            options = []
            for name, windows in pool.items():
                r = rate(info[name]["fps"]) / rate(fps)
                for pair in windows:
                    capacity = math.floor((pair[1] - pair[0]) / r)
                    if capacity:
                        options.append((name, pair, capacity))
            if not options:
                warnings.append(f"Not enough clean frames. Stopped at f{start}.")
                return cuts
            left = stop - start

            def priority(o):
                name, _, count = o
                return (
                    count < left,
                    -min(count, left),
                    bool(cuts and cuts[-1]["source"] == name),
                    used.get(name, 0),
                )

            key, window, capacity = min(options, key=priority)
            length = min(left, capacity)
            if length < left and left - length < fps * 0.25 and length > fps:
                length -= round(fps * 0.3)
            src_fps = info[key]["fps"]
            need = span(length, src_fps, fps)
            # Spend only *surplus* frames on handle space and action matching.
            surplus = max(0, sum(o[2] for o in options) - (cfg["total"] - start))
            budget = math.ceil(1.6 * surplus / (len(intervals) - index))
            slack = min(
                window[1] - window[0] - need,
                math.floor(budget * rate(src_fps) / rate(fps)),
                round(src_fps * 1.4),
            )
            reserve = min(slack // 2, round(src_fps * 0.45))
            src = window[0] + reserve
            if cuts and cfg["mode"] == "music" and length > 2:
                src = action_in(root / key, src, window[0] + slack - reserve, src_fps)
            window[0] = src + need
            used[key] = used.get(key, 0) + 1
            first = start == block["start"]
            cuts.append(
                dict(
                    id=f"C{len(cuts) + 1:04d}",
                    track=1 + len(cuts) % 2,
                    source=key,
                    start=start,
                    end=start + length,
                    src_in=src,
                    src_out=src + need,
                    offset=block["offset"] if first else 0,
                    transition="cut",
                    reason=block["reason"] if first else "source-limit",
                )
            )
            start += length
    return cuts


def plan(root, args):
    marks = media.markers(root)
    mode, master, files = media.inventory(root, args.sources, args.mode, args.audio, marks)
    safe = media.safe_ranges(root, files, args.trim)
    first = files[next(iter(safe))]
    fps = float(rate(args.fps or first["fps"]))
    size = [first["width"], first["height"]]
    if args.size:
        size = list(map(int, args.size.lower().split("x")))
    require(len(size) == 2 and 0 < min(size) <= max(size) <= 16384, "Invalid --size WxH")
    capacity = sum(
        math.floor((b - a) * rate(fps) / rate(files[k]["fps"]))
        for k, windows in safe.items()
        for a, b in windows
    )
    audio_len = math.floor(files[master]["audio_seconds"] * fps + 1e-5) if master else None
    require(
        args.duration is None or math.isfinite(args.duration * fps), "Invalid --duration seconds"
    )
    requested = (
        round(args.duration * fps)
        if args.duration is not None
        else audio_len
        if master
        else max((m["end"] for m in marks), default=capacity)
    )
    total = min(capacity, requested, audio_len if master else requested)
    require(total > 0, "No usable frames after trim/exclusions or invalid duration")
    timing = [m for m in marks if m["kind"] not in ("subtitle", "title")]
    intervals, analysis = rhythm.plan(mode, fps, total, root / master if master else None, timing)
    warnings = analysis["warnings"]
    if total < requested:
        warnings.append(f"Requested {requested} frames, only {total} fit available media. No loops.")
    cfg = dict(
        mode=mode,
        master=master,
        media=files,
        fps=fps,
        size=size,
        trim=args.trim,
        safe=safe,
        total=total,
        markers=marks,
        warnings=warnings,
    )
    cuts = allocate(root, cfg, intervals, warnings)
    require(cuts, "No allocatable shots")
    cfg["total"] = cuts[-1]["end"]
    if any(m["end"] > cfg["total"] for m in marks):
        warnings.append("Some markers extend past available media. Build requires markers to fit.")
    if (
        mode == "dialogue"
        and not master
        and not any(m["channels"] for m in files.values() if "frames" in m)
    ):
        warnings.append("No dialogue audio. Offsets are proposals only. A1 will be empty.")
    validate(root, cfg, cuts, draft=True)
    analysis["allocated_audio_boundaries"] = [c["start"] + c["offset"] for c in cuts] + [cfg["total"]]
    return cfg, cuts, analysis


def read_sheet(path):
    rows = media.table(path)
    for c in rows:
        for field in ("track", "start", "end", "src_in", "src_out", "offset"):
            c[field] = int(c[field])
    return rows


def sound(cuts, i, cfg):
    c = cuts[i]
    a = c["start"] + c["offset"]
    b = c["end"] + (cuts[i + 1]["offset"] if i + 1 < len(cuts) else 0)
    src = c["src_in"] + round(c["offset"] * rate(c["src_fps"]) / rate(cfg["fps"]))
    return a, b, src, src + span(b - a, c["src_fps"], cfg["fps"])


def validate(root, cfg, cuts, draft=False, manual=False):
    require(cuts, "Empty cut sheet")
    for key, info in cfg["media"].items():
        require(media.signature(root / key) == info["signature"], f"Source changed. Re-plan: {key}")
    # Re-read live rules even for an already approved sequence.
    current = media.safe_ranges(root, cfg["media"], cfg["trim"])
    # A deleted or relaxed JSON file must not unlock previously excluded shots.
    safe = {
        k: [[max(a, x), min(b, y)] for a, b in regions for x, y in current[k] if max(a, x) < min(b, y)]
        for k, regions in cfg["safe"].items()
    }
    ids = set()
    cursor = 0
    for i, c in enumerate(cuts):
        label = c["id"]
        require(re.fullmatch(r"C[0-9]+", label) and label not in ids, f"Bad or duplicate ID: {label}")
        ids.add(label)
        require(
            c["track"] in (1, 2) and c["start"] == cursor < c["end"],
            f"{label}: V1/V2 gap, overlap or invalid track",
        )
        cursor = c["end"]
        c["tc_in"] = timecode(c["start"], cfg["fps"])
        c["tc_out"] = timecode(cursor, cfg["fps"])
        key = c["source"]
        require(key in safe, f"Unknown video {key}")
        c["src_fps"] = cfg["media"][key]["fps"]
        x, y = c["src_in"], c["src_out"]
        require(
            y - x == span(cursor - c["start"], c["src_fps"], cfg["fps"]),
            f"{label}: IN/OUT duration mismatch",
        )
        clean = next(((a, b) for a, b in safe[key] if a <= x < y <= b), None)
        require(clean, f"{label} {key} [{x},{y}) violates exclusions or edge trim")
        c["safe_head"], c["safe_tail"] = x - clean[0], clean[1] - y
        require(
            c["transition"] in ("cut", "dip") and (i or c["transition"] == "cut"),
            f"{label}: use cut, or dip on an incoming boundary",
        )
        if c["transition"] == "dip":
            require(
                all(k["end"] - k["start"] >= 6 for k in cuts[i - 1 : i + 1]),
                f"{label} too short for a dip",
            )
        off = abs(c["offset"])
        require(
            not off
            or (
                i
                and cfg["mode"] == "dialogue"
                and round(0.3 * cfg["fps"]) <= off <= round(0.5 * cfg["fps"])
            ),
            f"{label}: invalid J/L offset",
        )
    require(cursor == cfg["total"], "Sheet duration changed. Re-plan with --duration.")
    require(
        sum(c["transition"] == "dip" for c in cuts) * 5 <= len(cuts) - 1,
        "Keep at least 80% of boundaries hard cuts",
    )
    for i, c in enumerate(cuts):
        if not i or not c["offset"]:
            continue
        prev = cuts[i - 1]
        audio_start = c["start"] + c["offset"]
        good = max(prev["start"], prev["start"] + prev["offset"]) < audio_start < c["end"]
        if not cfg["master"]:
            for k in (i - 1, i):
                row = cuts[k]
                m = cfg["media"][row["source"]]
                if not m["channels"]:
                    continue
                a, b, x, y = sound(cuts, k, cfg)
                good &= b > a and any(lo <= x < y <= hi for lo, hi in safe[row["source"]])
        if not good and draft:
            cfg["warnings"].append(f"{c['id']}: no safe J/L handle. Used synchronous audio.")
            c["offset"] = 0
            c["reason"] = "sync"
        else:
            require(good, f"{c['id']}: insufficient J/L audio handles or reversed audio")
    if not draft and not manual:
        require(
            all(m["end"] <= cursor for m in cfg["markers"]),
            "Markers beyond edit. Revise markers and re-plan.",
        )
    cfg["safe"] = safe
