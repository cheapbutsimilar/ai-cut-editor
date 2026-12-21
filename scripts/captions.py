"""Editable subtitle interchange. Full precision here, nearest frame in XML."""

import re

from media import rate, require


def stamp(t, scale):
    whole, sub = divmod(round(t * scale), scale)
    h, rest = divmod(whole, 3600)
    m, s = divmod(rest, 60)
    if scale == 100:
        return f"{h}:{m:02}:{s:02}.{sub:02}"
    return f"{h:02}:{m:02}:{s:02},{sub:03}"


def import_text(path, cfg, doc):
    """Take only wording from an alternate caption file. Timing stays cut-relative."""
    data = path.read_text(encoding="utf-8-sig").strip()
    cues = cfg["events"]["V6"]
    if path.suffix.lower() == ".srt":
        rows = re.split(r"\n[ \t]*\n+", data)
        texts = []
        for row in rows:
            parts = row.splitlines()
            require(
                len(parts) >= 3 and parts[0].strip() == str(len(texts) + 1) and "-->" in parts[1],
                "Expected contiguous numbered SRT cues",
            )
            texts.append("\n".join(parts[2:]))
    elif path.suffix.lower() == ".ass":
        rows = [s.split(",", 9) for s in data.splitlines() if s.startswith("Dialogue:")]
        require(
            all(len(r) == 10 for r in rows) and [r[4] for r in rows] == [c["id"] for c in cues],
            "Preserve ASS cue IDs in the Name field and their order",
        )
        texts = [r[9].replace(r"\N", "\n").replace(r"\{", "{").replace(r"\}", "}") for r in rows]
        require(
            not any(re.search(r"\{\\", text) for text in texts),
            "Only plain text ASS edits can be transferred to SRT and XML",
        )
    else:
        raise ValueError("Use .ass or .srt for --captions")
    require(
        len(texts) == len(cues) and all(t.strip() for t in texts), "Caption count changed or empty cue"
    )
    track = doc.find(".//sequence/media/video").findall("track")[5]
    for el, e, text in zip(track.findall("generatoritem"), cues, texts):
        param = el.find("./effect/parameter[parameterid='str']/value")
        require(param is not None, "Unsupported XML Text generator")
        e["text"] = param.text = text
        el.find("name").text = f"V6 {e['id']} | {text}"


def write(out, cfg):
    w, h = cfg["size"]
    fps = rate(cfg["fps"])
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
ScaledBorderAndShadow: yes
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,{max(12, round(h * 0.045))},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,3,0,2,{round(0.05 * w)},{round(0.05 * w)},{round(h * 0.075)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ass, srt = [header], []
    last = 0
    for i, e in enumerate(cfg["events"]["V6"], 1):
        start = float(e["start"] / fps)
        stop = max(start + 1 / float(fps), float(e["end"] / fps) - 0.1)
        require(
            round(start * 100) >= round(last * 100) and round(stop * 100) > round(start * 100),
            f"Overlapping or very short subtitles at {e['id']}",
        )
        last = stop
        text = e["text"].replace("\r", "")
        escaped = text.replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")
        ass.append(
            f"Dialogue: 0,{stamp(start, 100)},{stamp(stop, 100)},Default,{e['id']},0,0,0,,{escaped}\n"
        )
        srt.append(f"{i}\n{stamp(start, 1000)} --> {stamp(stop, 1000)}\n{text}\n\n")
    (out / "subtitles.ass").write_text("".join(ass), encoding="utf-8-sig")
    (out / "subtitles.srt").write_text("".join(srt), encoding="utf-8-sig")
