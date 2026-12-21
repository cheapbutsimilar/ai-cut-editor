"""A1 is a continuous master, or source sound with unbroken dialogue takes."""

from cutplan import sound
from media import rate, require, span

FIELDS = ["id", "start", "end", "source", "src_in", "src_out", "reason"]


def edit(cfg, cuts, draft=False):
    master, fps = cfg["master"], cfg["fps"]
    files, safe = cfg["media"], cfg["safe"]

    def segment(name, a, b, key, x, why):
        m = files[key]
        r = m.get("fps", fps)
        y = x + span(b - a, r, fps)
        require(
            m["channels"] and 0 <= x < y <= round(m["audio_seconds"] * r) + 1,
            f"Insufficient A1 audio: {key} [{x},{y})",
        )
        require(
            key not in safe or any(lo <= x and y <= hi for lo, hi in safe[key]),
            f"Dialogue violates exclusions or trim: {key} [{x},{y})",
        )
        return dict(id=name, start=a, end=b, source=key, src_in=x, src_out=y, reason=why)

    if master and cfg["mode"] == "music":
        return [segment("MASTER", 0, cfg["total"], master, 0, "music")]
    bed = []
    for i, c in enumerate(cuts):
        a, b, x, _ = sound(cuts, i, cfg)
        if master or files[c["source"]]["channels"]:
            bed.append(
                segment(
                    c["id"],
                    a,
                    b,
                    master or c["source"],
                    a if master else x,
                    "master" if master else "production",
                )
            )
    if master:
        return bed
    # Overlay unsplit lines on the scratch production bed. Keep picture cuts independent.
    last = 0
    for n, mark in enumerate(cfg["markers"], 1):
        if mark["kind"] not in {"dialogue", "silence"}:
            continue
        a, b = mark["start"], mark["end"]
        if draft and b > cfg["total"]:
            continue
        require(last <= a < b <= cfg["total"], "Overlapping/out-of-range dialogue or silence on A1")
        last = b
        key = mark["source"]
        if mark["kind"] == "silence":
            replacement = []
        elif key:
            replacement = [segment("", a, b, key, mark["src_in"], f"line {n} pinned")]
        else:
            if any(s["start"] <= a and b <= s["end"] for s in bed) or not bed:
                continue
            choices = []
            for s in bed:
                k = s["source"]
                if s["end"] <= a or s["start"] >= b or k not in safe:
                    continue
                r = files[k]["fps"]
                required = span(b - a, r, fps)
                target = s["src_in"] + round((a - s["start"]) * rate(r) / rate(fps))
                for lo, hi in safe[k]:
                    hi = min(hi, round(files[k]["audio_seconds"] * r))
                    if lo <= s["src_in"] < hi and hi - lo >= required:
                        x = max(lo, min(hi - required, target))
                        choices.append((abs(x - target), s["start"] > a, k, x))
            if not choices:
                msg = f"No uninterrupted take at [{a},{b}). Pin a dialogue source or supply a radio master."
                if draft:
                    cfg["warnings"].append(msg)
                    continue
                raise ValueError(msg)
            _, _, k, x = min(choices)
            replacement = [segment("", a, b, k, x, f"line {n} proposed")]
            if draft:
                cfg["warnings"].append(
                    f"Check proposed take for line {n} in audio_sheet.csv: {k} at {x}"
                )
        updated = []
        for s in bed:
            u, v, k, x = (s[t] for t in ("start", "end", "source", "src_in"))
            if v <= a or u >= b:
                updated.append(s)
                continue
            if u < a:
                updated.append(segment("", u, a, k, x, s["reason"]))
            if v > b:
                start = s["src_out"] - span(v - b, files[k].get("fps", fps), fps)
                updated.append(segment("", b, v, k, start, s["reason"]))
        bed = sorted(updated + replacement, key=lambda s: s["start"])
    for i, s in enumerate(bed, 1):
        s["id"] = f"R{i:04d}"
    return bed
