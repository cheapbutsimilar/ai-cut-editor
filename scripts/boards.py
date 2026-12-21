"""Frame-indexed contact sheets. No temporary video or source modifications."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
import json
import math
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw, ImageFont, ImageStat


W, H, GAP, MARGIN, ROWS = 352, 198, 10, 26, 8
WIDTH = MARGIN * 2 + 4 * W + 3 * GAP
BG, STRIP, INK, DIM = "#101419", "#1c242e", "#f0f4f7", "#a9b6c4"
TEAL, GOLD = "#6ee2ce", "#f6b773"


def _run(args):
    p = subprocess.run(args, capture_output=True)
    if p.returncode:
        raise ValueError(f"{args[0]}: {p.stderr.decode('utf8', 'replace')[-800:]}")
    return p.stdout


def _probe(path, fps, total):
    cmd = ["ffprobe", "-v", "error", "-select_streams", "V:0", "-of", "json"]
    data = json.loads(_run([*cmd, "-show_streams", "-show_format", str(path)]))
    if not data.get("streams"):
        raise ValueError(f"No video in {path}")
    st = data["streams"][0]
    rate = float(Fraction(st["r_frame_rate"]))
    avg = st.get("avg_frame_rate", "0/0")
    if avg != "0/0" and not math.isclose(float(Fraction(avg)), rate, rel_tol=0.0005):
        raise ValueError(f"{path}: variable/ambiguous frame rate. Use CFR for QC.")
    if not math.isclose(rate, fps, rel_tol=0.00001):
        raise ValueError(f"{path}: expected {fps:g} fps, found {rate:g}")
    if total is not None:
        count = st.get("nb_frames")
        if not count:
            scan = _run([*cmd, "-count_frames", "-show_entries", "stream=nb_read_frames", str(path)])
            count = json.loads(scan)["streams"][0]["nb_read_frames"]
        if int(count) != total:
            raise ValueError(f"{path}: preview has {count} frames, expected {total}")

    ratio = st.get("display_aspect_ratio", "0:1")
    aspect = float(Fraction(ratio.replace(":", "/"))) if ratio not in ("N/A", "0:0") else 0
    aspect = aspect or st["width"] / st["height"]
    if any(s.get("rotation", 0) % 180 for s in st.get("side_data_list", [])):
        aspect = 1 / aspect
    size = max(1, round(min(W, H * aspect))), max(1, round(min(H, W / aspect)))
    # Input -ss is relative to the container, while frame zero is the first picture.
    delay = float(st.get("start_time", 0)) - float(data["format"].get("start_time", 0))
    return rate, size, delay


def _decode(path, indices, meta):
    """Batch nearby samples. Seek to just before a wanted CFR frame for long gaps."""
    rate, (w, h), delay = meta
    batches = []
    for n in sorted(indices):
        if not batches or n - batches[-1][-1] > rate * 12:
            batches.append([])
        batches[-1].append(n)
    for batch in batches:
        start = batch[0] if batch[0] > rate * 3 else 0
        seek = ["-ss", f"{(start - 0.25) / rate + delay:.9f}"] if start else []
        select = "+".join(f"eq(n,{n - start})" for n in batch)
        raw = _run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-xerror",
                *seek,
                "-i",
                str(path),
                "-map",
                "0:V:0",
                "-vf",
                f"select='{select}',scale={w}:{h}:flags=bicubic",
                "-frames:v",
                str(len(batch)),
                "-fps_mode",
                "passthrough",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "-",
            ]
        )
        stride = w * h * 3
        if len(raw) != stride * len(batch):
            raise ValueError(f"Missing frames in {path} between {batch[0]} and {batch[-1]}")
        for i, frame in enumerate(batch):
            yield frame, Image.frombytes("RGB", (w, h), raw[i * stride : (i + 1) * stride])


@lru_cache(maxsize=8)
def _font(size):
    for face in ("consolab.ttf", "DejaVuSansMono-Bold.ttf", "Menlo.ttc"):
        try:
            return ImageFont.truetype(face, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _paint(path, heading, meta, rows, frames, details):
    step = H + (82 if details else 46)
    board = Image.new("RGB", (WIDTH, max(164, 110 + step * len(rows))), BG)
    pen = ImageDraw.Draw(board)

    def text(x, y, value, color=INK, size=16, right=False):
        pen.text((x, y), value, fill=color, font=_font(size), anchor="rt" if right else "lt")

    text(MARGIN, 24, heading, TEAL, 26)
    text(WIDTH - MARGIN, 29, meta, INK, 17, True)
    text(
        MARGIN,
        62,
        "PICTURE CUT    /    OUT -2, -1    |    IN +0, +1"
        if details
        else "32 SAMPLES    /    FIRST TO LAST",
        DIM,
    )
    text(WIDTH - MARGIN, 62, "F  SEQUENCE FRAME     S  SOURCE FRAME", DIM, 16, True)
    if not rows:
        text(MARGIN, 114, "SINGLE SHOT    /    NO EDIT BOUNDARIES")
    for i, row in enumerate(rows):
        y = 98 + i * step
        if details:
            text(
                MARGIN,
                y,
                f"{row['number']:03}   /   F{row['frame']:06}   "
                f"{row['out']} > {row['in']}   /   {row['transition'].upper()}",
            )
            text(WIDTH - MARGIN, y, "   ".join(row["flags"]), GOLD, 16, True)
            y += 26
            x = WIDTH // 2
            pen.rectangle((x - 1, y, x + 1, y + H + 32), TEAL)
        for j, s in enumerate(row["samples"]):
            x = MARGIN + j * (W + GAP)
            im = frames[s["frame"]]
            board.paste(im, (x + (W - im.width) // 2, y + (H - im.height) // 2))
            line = y + H
            pen.rectangle((x, line, x + W - 1, line + 32), STRIP)
            color = GOLD if s["flags"] else TEAL if j > 1 and details else INK
            text(x + 9, line + 9, f"{s['id'][:10]}   F{s['frame']:06}", color)
            text(x + W - 9, line + 9, f"S{s['source_frame']:06}", DIM, 16, True)
    board.save(path, quality=92, subsampling=0)


def generate(root: Path, out: Path, fps: float, cuts: list[dict], preview: Path | None = None) -> dict:
    """Build 32 overview samples and four pictures per cut, bounded to one page in RAM."""
    if not cuts or fps <= 0:
        raise ValueError("No cuts or invalid sequence frame rate")
    starts = [c["start"] for c in cuts]
    if starts != [0] + [c["end"] for c in cuts[:-1]] or any(c["end"] <= c["start"] for c in cuts):
        raise ValueError("Boards require contiguous, positive cuts starting at frame zero")
    total = cuts[-1]["end"]
    mode = "preview" if preview else "source"
    notes = ["CFR only. Frame labels start at zero. Brightness flags are review hints."]
    if preview is None:
        notes.append(
            "Original pictures only. No DI, overlays, captions or transitions. "
            "Source frames use floor sampling for mixed frame rates."
        )
    else:
        notes.append("Master length and frame rate checked. Confirm the edit version separately.")

    def sample(f, role):
        f = min(total - 1, max(0, f))
        c = cuts[bisect_right(starts, f) - 1]
        offset = math.floor((f - c["start"]) * float(c["src_fps"]) / fps + 1e-8)
        return dict(
            frame=f,
            role=role,
            id=c["id"],
            source=c["source"],
            source_frame=min(c["src_out"] - 1, c["src_in"] + offset),
        )

    samples = [sample(round(i * (total - 1) / 31), "overview") for i in range(32)]
    boundaries = []
    for n, c in enumerate(cuts[1:], 1):
        f = c["start"]
        nearby = [sample(f + d, f"{d:+}") for d in (-2, -1, 0, 1)]
        boundaries.append(
            {
                "number": n,
                "frame": f,
                "out": cuts[n - 1]["id"],
                "in": c["id"],
                "transition": c["transition"],
                "samples": nearby,
            }
        )
    rates = {root / c["source"]: float(c["src_fps"]) for c in cuts}
    probe = lru_cache(maxsize=None)(_probe)
    sheets = []
    out.mkdir(parents=True, exist_ok=True)

    def page(name, title, rows, details):
        # Several timeline positions may address the same source picture.
        requests = defaultdict(lambda: defaultdict(list))
        frames = {}
        for row in rows:
            for s in row["samples"]:
                if preview:
                    requests[preview][s["frame"]].append(s)
                else:
                    requests[root / s["source"]][s["source_frame"]].append(s)
        for path, indices in requests.items():
            meta = probe(path, fps, total) if preview else probe(path, rates[path], None)
            for n, im in _decode(path, indices, meta):
                gray = im.convert("L")
                luma = round(ImageStat.Stat(gray).mean[0], 1)
                hist = gray.histogram()
                flags = []
                if sum(hist[245:]) >= im.width * im.height * 0.95:
                    flags.append("WHITE")
                if sum(hist[:10]) >= im.width * im.height * 0.95:
                    flags.append("BLACK")
                for s in indices[n]:
                    frames[s["frame"]] = im
                    s.update(luma=luma, flags=flags)
        if details:
            for row in rows:
                row["sheet"] = name
                pair = row["samples"]
                row["flags"] = sorted({flag for s in pair for flag in s["flags"]})
                if abs(pair[1]["luma"] - pair[2]["luma"]) >= 64:
                    row["flags"].append("LUMA JUMP")
        info = f"{mode.upper()}   /   {fps:.3f} FPS   /   {total} FRAMES   /   {len(cuts)} SHOTS"
        _paint(out / name, title, info, rows, frames, details)
        sheets.append(name)

    page(
        "06_Overview.jpg",
        "06   OVERVIEW",
        [{"samples": samples[i : i + 4]} for i in range(0, 32, 4)],
        False,
    )
    pages = max(1, math.ceil(len(boundaries) / ROWS))
    for p in range(pages):
        suffix = f"_{p + 1:03}" if p else ""
        page(
            f"07_Details{suffix}.jpg",
            f"07   DETAILS    {p + 1:02} / {pages:02}",
            boundaries[p * ROWS : (p + 1) * ROWS],
            True,
        )
    result = dict(
        mode=mode,
        fps=fps,
        frames=total,
        limitations=notes,
        overview=samples,
        boundaries=boundaries,
        sheets=sheets,
    )
    (out / "board_index.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result
