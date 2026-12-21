"""Frame-domain edit proposals. No media writes and no decisions about source INs."""

from bisect import bisect_left, bisect_right, insort
from pathlib import Path
import math
import subprocess
import tempfile

import numpy as np


HOP = 100  # RMS measurements per second


def _rms(path, seconds):
    """Decode mono PCM in bounded blocks, keeping only the 10 ms envelope."""
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-t",
        str(seconds),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "f32le",
        "pipe:1",
    ]
    chunks = []
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as proc,
    ):
        while raw := proc.stdout.read(16000 * 4 * 30):
            samples = np.frombuffer(raw, dtype="<f4")
            if len(samples) % 160:
                samples = np.pad(samples, (0, -len(samples) % 160))
            chunks.append(np.sqrt(np.mean(np.square(samples.reshape(-1, 160)), axis=1)))
        if proc.wait() or not chunks:
            errors.seek(0)
            raise ValueError("No decodable audio: " + errors.read(1024).decode(errors="replace"))
    return np.maximum(np.nan_to_num(np.concatenate(chunks)), 1e-5)


def _peaks(values, threshold, distance):
    """Local maxima with non-maximum suppression, strongest first."""
    indices = np.flatnonzero(
        (values >= threshold) & (values > np.r_[0, values[:-1]]) & (values >= np.r_[values[1:], 0])
    )
    blocked = np.zeros(len(values), dtype=bool)
    for idx in indices[np.argsort(-values[indices], kind="stable")]:
        if not blocked[idx]:
            blocked[max(0, idx - distance + 1) : idx + distance] = True
            yield int(idx)


def _protected(markers):
    ranges = []
    for m in markers:
        if m["kind"] not in ("hold", "silence"):
            continue
        a, b = m["start"], m["end"]
        if ranges and a < ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(b, ranges[-1][1]))
        else:
            ranges.append((a, b))
    return ranges


class _Cuts:
    """A cut stores picture time and an offset to its original radio time."""

    def __init__(self, fps, total, markers):
        self.fps = fps
        self.total = total
        self.times = [0, total]
        self.cuts = {0: ("open", 0), total: ("end", 0)}
        self.ranges = _protected(markers)
        self.starts = [a for a, _ in self.ranges]

    def inside_hold(self, t):
        i = bisect_left(self.starts, t) - 1
        return i >= 0 and t < self.ranges[i][1]

    def add(self, t, why, offset=0, gap=0.18):
        if not 0 < t < self.total or self.inside_hold(t) or self.inside_hold(t + offset):
            return False
        i = bisect_left(self.times, t)
        a, b = self.times[i - 1 : i + 1]
        if min(t - a, b - t, t + offset - a - self.cuts[a][1], b + self.cuts[b][1] - t - offset) < max(
            1, round(gap * self.fps)
        ):
            return False
        self.cuts[t] = (why, offset)
        self.times.insert(i, t)
        return True

    def rows(self):
        return [
            {"start": a, "end": b, "reason": self.cuts[a][0], "offset": self.cuts[a][1]}
            for a, b in zip(self.times, self.times[1:])
        ]


def _music(cuts, markers, rms, report):
    fps = cuts.fps
    # 1. Anchor explicit events and broad changes of energy. Measure both
    # sides of each candidate so a single loud kick doesn't define a section.
    for a, b in cuts.ranges:
        cuts.add(a, "hold")
        cuts.add(b, "release")
    for m in markers:
        if m["kind"] in ("beat", "sfx", "dialogue"):
            cuts.add(m["start"], "marker-" + m["kind"])
    detected = []
    levels = None
    if rms is not None:
        n = 75
        acc = np.r_[0.0, np.cumsum(np.pad(rms, n, mode="edge"), dtype=float)]
        avg = (acc[n:] - acc[:-n]) / n
        db = 20 * np.log10(avg)
        change = np.abs(db[n:-1] - db[: -n - 1])
        # Positive attacks against the previous 100 ms. Ignore very quiet
        # background noise and suppress double hits closer than 180 ms.
        prev = (acc[n : n + len(rms)] - acc[n - 10 : n - 10 + len(rms)]) / 10
        attack = np.maximum(rms - prev, 0) * (rms > 0.0018)
        gate = max(0.0008, float(np.percentile(rms, 90)) * 0.085)
        detected = [round(i * fps / HOP) for i in _peaks(attack, gate, 18)]
        attacks = sorted(detected)
        for i in _peaks(change, 5, 400):
            t = round(i * fps / HOP)
            candidates = attacks[
                bisect_left(attacks, t - 0.3 * fps) : bisect_right(attacks, t + 0.3 * fps)
            ]
            nearest = min(candidates, key=lambda b: abs(t - b), default=t)
            cuts.add(nearest, "energy-change", gap=2.5)
        levels = 0.5 * (db[n:-1] + db[: -n - 1])
        lo, hi = np.percentile(levels, (10, 90))
    beats = sorted(
        {t for t in detected if 0 < t < cuts.total}
        | {m["start"] for m in markers if m["kind"] == "beat"}
    )
    report["beat_frames"] = beats
    report["passes"]["skeleton"] = cuts.times.copy()

    # 2. Longer rests in quiet sections, shorter phrases at high energy.
    for a, b in zip(cuts.times.copy(), cuts.times[1:]):
        if cuts.inside_hold(a + 1):
            continue
        t = a
        while t < b:
            energy = 0.5
            if levels is not None and hi - lo >= 3:
                idx = min(len(levels) - 1, round((t / fps + 0.7) * HOP))
                energy = float(np.clip((levels[idx] - lo) / (hi - lo), 0, 1))
            target = t + max(1, round(fps * (3.6 - 2.5 * energy)))
            if b - target < 0.54 * fps:
                break
            near = beats[
                bisect_left(beats, target - 0.45 * fps) : bisect_right(beats, target + 0.45 * fps)
            ]
            hit = min(near, key=lambda p: abs(target - p), default=target)
            if not cuts.add(hit, "beat" if near else "pace", gap=0.48):
                if not cuts.add(target, "pace", gap=0.48):
                    break
                hit = target
            t = hit
    report["passes"]["rhythm"] = cuts.times.copy()

    # 3. One short insert on a salient attack, at most once per 6 seconds.
    accents = []
    for t in detected:
        i = bisect_left(cuts.times, t)
        if not 0 < t < cuts.total:
            continue
        if min(t - cuts.times[i - 1], cuts.times[i] - t) > 0.7 * fps:
            continue
        k = bisect_left(accents, t)
        if any(abs(t - other) < 6 * fps for other in accents[max(0, k - 1) : k + 1]):
            continue
        if cuts.add(t, "accent", gap=0.34):
            insort(accents, t)
    report["passes"]["spice"] = cuts.times.copy()
    report["accent_frames"] = accents


def _speech(rms, fps, total):
    """Energy gate, not speech recognition. Bridge syllable-level gaps."""
    db = 20 * np.log10(rms)
    gate = max(-52, float(np.percentile(db, 97)) - 26)
    runs = []
    active = np.r_[False, db > gate, False]
    for a, b in np.flatnonzero(np.diff(active)).reshape(-1, 2):
        if runs and a - runs[-1][1] <= 28:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    return [
        {
            "kind": "dialogue",
            "start": round(int(a) * fps / HOP),
            "end": min(total, round(int(b) * fps / HOP)),
            "text": "",
        }
        for a, b in runs
        if b - a >= 15
    ]


def _dialogue(cuts, markers, report):
    fps = cuts.fps
    lead = round(0.4 * fps)
    starts = [m["start"] for m in markers if m["kind"] == "dialogue"]
    hits = [m["start"] for m in markers if m["kind"] in ("sfx", "beat")]
    if not markers:
        # Unmarked scratch radio edit. Preserve the master at unity speed.
        cycle = round(fps * 8.8)
        for base in range(0, cuts.total, max(1, cycle)):
            starts.append(base + round(3.5 * fps))
            hits.append(base + round(7 * fps))
        report["warnings"].append("No speech/markers found. Review provisional cadence.")
    for a, b in cuts.ranges:
        cuts.add(a, "static")
        cuts.add(b, "release")
    for t in hits:
        cuts.add(t, "sfx")
    # Keep the radio edit locked. Pre-lap the next line (J) or carry the
    # previous line over a reaction shot (L), never crossing another event.
    direction = -1
    for t in starts:
        if t <= 0 or t >= cuts.total:
            continue
        for sign in (direction, -direction):
            if cuts.add(t - sign * lead, "J" if sign < 0 else "L", sign * lead, gap=0.3):
                direction = -sign
                break
        else:
            cuts.add(t, "line")
    report["passes"]["radio"] = cuts.times.copy()
    # Reactions are synchronous at key SFX. Honor actual dialogue before
    # adding the second hit or rounding out the one-second breathing beat.
    for t in hits:
        for delay, name in ((0.4, "burst"), (0.8, "static"), (1.8, "release")):
            cuts.add(t + round(delay * fps), name, gap=0.28)
    report["passes"]["punctuation"] = cuts.times.copy()
    for a, b in zip(cuts.times.copy(), cuts.times[1:]):
        if cuts.inside_hold(a + 1):
            continue
        span = (b - a) / fps
        if span <= 4:
            continue
        pieces = max(2, round(span / 3.5))
        step = min(4, max(3, span / pieces))
        for i in range(1, pieces):
            cuts.add(a + round(i * step * fps), "hold", gap=0.65)
    report["passes"]["holds"] = cuts.times.copy()


def plan(
    mode: str, fps: float, total: int, audio: Path | None, markers: list[dict]
) -> tuple[list[dict], dict]:
    """Return complete, monotonic picture intervals plus an analysis audit."""
    if mode not in ("music", "dialogue") or total < 1 or not math.isfinite(fps) or fps < 1:
        raise ValueError("Invalid mode, fps or timeline length")
    fps = float(fps)
    markers = sorted(
        (
            m
            for m in markers
            if m["kind"] in {"dialogue", "sfx", "beat", "hold", "silence"} and m["start"] < total
        ),
        key=lambda m: m["start"],
    )
    rms = _rms(audio, total / fps) if audio is not None else None
    report = {
        "mode": mode,
        "passes": {},
        "warnings": [],
        "beat_frames": [],
        "rms_hop_ms": 10,
        "rms_db": [],
    }
    if rms is not None:
        report["rms_db"] = (20 * np.log10(rms.astype(float))).round(2).tolist()
    if mode == "dialogue" and rms is not None and not any(m["kind"] == "dialogue" for m in markers):
        inferred = _speech(rms, fps, total)
        report["inferred_activity"] = inferred
        markers = sorted(markers + inferred, key=lambda m: m["start"])
    cuts = _Cuts(fps, total, markers)
    if mode == "music":
        if not audio:
            report["warnings"].append("No music signal. Only marker and cadence timing available.")
        _music(cuts, markers, rms, report)
    else:
        _dialogue(cuts, markers, report)
    report["audio_boundaries"] = [t + cuts.cuts[t][1] for t in cuts.times]
    return cuts.rows(), report
