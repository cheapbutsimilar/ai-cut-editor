"""Project-relative media inventory. All ranges are zero-based, half-open."""

import csv
import json
import math
import re
import subprocess
from fractions import Fraction
from pathlib import Path

VIDEO = set(".mov .mp4 .mxf .mkv .m4v .avi .webm .mts .m2ts .mpg .mpeg .ts".split())
AUDIO = set(".wav .aif .aiff .flac .m4a .mp3 .aac .ogg .opus .w64".split())
OUTPUT = "ai-cut"
TICKS = 254016000000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def table(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def csv_out(path, rows, columns):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        out.writeheader()
        out.writerows(rows)


def rel(root, name):
    p = (root / str(name).replace("\\", "/")).resolve()
    require(p.is_relative_to(root) and p != root, f"Path outside project: {name}")
    return p.relative_to(root).as_posix()


def rate(value):
    try:
        r = Fraction(str(value))
    except ZeroDivisionError:
        raise ValueError(f"Unsupported frame rate {value}. Use CFR media.") from None
    for base in (24, 30, 48, 60, 120):
        if abs(float(r) - base * 1000 / 1001) < 0.002:
            return Fraction(base * 1000, 1001)
    require(1 <= r <= 240 and r.denominator == 1, f"Unsupported frame rate {value}. Use CFR media.")
    return r


def span(length, src, seq):
    """Conservatively include every source frame touched by a sequence interval."""
    return math.ceil(length * rate(src) / rate(seq))


def signature(path):
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


def probe(path):
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
    )
    require(proc.returncode == 0, f"{path}: {proc.stderr.decode('utf-8', 'replace')}")
    data = json.loads(proc.stdout)
    streams = data["streams"]
    default = data["format"].get("duration", 0)
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    video = next(
        (
            s
            for s in streams
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        {},
    )
    info = dict(
        signature=signature(path),
        channels=int(audio.get("channels", 0)),
        sample_rate=int(audio.get("sample_rate", 48000)),
        audio_seconds=float(audio.get("duration", default)) if audio else 0,
    )
    if video:
        base = rate(video["r_frame_rate"])
        avg = video.get("avg_frame_rate", "0/0")
        if avg != "0/0":
            require(
                abs(float(Fraction(avg) / base) - 1) < 0.0005,
                f"{path}: variable/ambiguous frame rate. Convert to CFR first.",
            )
        frames = int(video.get("nb_frames") or round(float(video.get("duration", default)) * base))
        require(frames > 0, f"Cannot determine duration: {path}")
        width, height = video["width"], video["height"]
        if any(abs(s.get("rotation", 0)) == 90 for s in video.get("side_data_list", [])):
            width, height = height, width
        info.update(frames=frames, fps=float(base), width=width, height=height)
    return info


def markers(root):
    path = root / "markers.csv"
    items = []
    for i, row in enumerate(table(path) if path.exists() else [], 2):
        kind = (row["kind"] or "").strip().lower()  # None when the row is cut short
        require(
            kind in {"dialogue", "sfx", "silence", "beat", "hold", "title", "subtitle"},
            f"markers.csv:{i} invalid kind {kind}",
        )
        a = int(row["start"])
        b = int(row.get("end") or (a + 1))
        require(0 <= a < b, f"markers.csv:{i} invalid interval")
        source = rel(root, row["source"]) if row.get("source") else ""
        require(
            not source
            or (kind == "sfx" and Path(source).suffix.lower() in AUDIO)
            or (kind == "dialogue" and Path(source).suffix.lower() in VIDEO | AUDIO),
            f"markers.csv:{i} source must be dialogue media or an SFX audio file",
        )
        require(
            not source or (kind != "dialogue" or row.get("src_in")),
            f"markers.csv:{i} supply the exact dialogue src_in",
        )
        text = (row.get("text") or "").strip()
        require(text or kind not in {"subtitle", "title"}, f"Empty text at markers.csv:{i}")
        items.append(
            dict(kind=kind, start=a, end=b, text=text, source=source, src_in=int(row.get("src_in") or 0))
        )
    return sorted(items, key=lambda m: m["start"])


def inventory(root, sources, mode, master, marks):
    folder = (root / sources).resolve()
    require(folder.is_dir() and folder.is_relative_to(root), "Invalid --sources directory")
    paths = [
        p
        for p in folder.rglob("*")
        if p.suffix.lower() in VIDEO | AUDIO
        and p.is_file()
        and not p.is_relative_to(root / OUTPUT)
        and not any(x.startswith(".") for x in p.relative_to(root).parts)
    ]
    sfx = {m["source"] for m in marks if m["source"]}
    paths = sorted(
        {rel(root, p) for p in paths},
        key=lambda s: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)],
    )
    videos = [p for p in paths if Path(p).suffix.lower() in VIDEO]
    require(videos, "No video found. Check --project-dir or --sources.")
    beds = [p for p in paths if p not in sfx and Path(p).suffix.lower() in AUDIO]
    if master is None:
        require(len(beds) <= 1, "Multiple audio files. Pick --audio <relative path> or --audio none.")
        master = next(iter(beds), "")
    else:
        master = "" if master == "none" else rel(root, master)
    require(not master or Path(master).suffix.lower() in AUDIO, "Use a separate audio file for --audio.")
    mode = mode or ("music" if master else "dialogue")
    require(mode != "music" or master, "Music mode requires a soundtrack. Specify --audio.")
    require(
        not master or not any(m["source"] and m["kind"] == "dialogue" for m in marks),
        "Use --audio none with per-line dialogue sources, or use a single master.",
    )
    require(
        all(Path(p).suffix.lower() in AUDIO or p in videos for p in sfx),
        "Dialogue video must be in the scanned sources.",
    )
    media = {}
    for key in dict.fromkeys(videos + sorted(sfx) + ([master] if master else [])):
        info = media[key] = probe(root / key)
        require("frames" in info if key in videos else info["channels"] > 0, f"Missing stream: {key}")
    return mode, master, media


def safe_ranges(root, media, trim):
    path = root / "exclude_ranges.json"
    rules = load(path) if path.exists() else {}
    require(isinstance(rules, dict), "exclude_ranges.json must map file paths to frame intervals")
    blocked = {}
    for key, pairs in rules.items():
        name = rel(root, key)
        require(name in media and "frames" in media[name], f"Unknown excluded video: {key}")
        require(isinstance(pairs, list), f"Expected [[in,out], ...] for {key}")
        for pair in pairs:
            require(
                isinstance(pair, list)
                and len(pair) == 2
                and all(type(n) is int for n in pair)
                and 0 <= pair[0] < pair[1] <= media[name]["frames"],
                f"Invalid exclusion {key}: {pair}",
            )
            blocked.setdefault(name, []).append(pair)
    require(math.isfinite(trim) and trim >= 0, "Invalid trim seconds")
    result = {}
    for key, m in media.items():
        if "frames" not in m:
            continue
        pad = int(trim * m["fps"] + 0.5)
        cursor, limit = pad, m["frames"] - pad
        safe = result[key] = []
        for a, b in sorted(blocked.get(key, [])):
            if cursor < min(a, limit):
                safe.append([cursor, min(a, limit)])
            cursor = max(cursor, b)
        if cursor < limit:
            safe.append([cursor, limit])
    return result
