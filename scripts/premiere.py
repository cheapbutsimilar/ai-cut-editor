"""FCP 7 xmeml interchange for Premiere. No application automation."""

import xml.etree.ElementTree as ET
from PIL import Image
from media import TICKS, rate, require


def add(node, tag, text=None, **attrs):
    el = ET.SubElement(node, tag, **attrs)
    if text is not None:
        el.text = str(text)
    return el


def setval(el, name, value):
    item = el.find(name)
    if item is None:
        item = add(el, name)
    item.text = str(value)


def add_rate(el, fps):
    r = add(el, "rate")
    fps = rate(fps)
    add(r, "timebase", round(fps))
    add(r, "ntsc", "TRUE" if fps.denominator != 1 else "FALSE")


def timecode(el, fps):
    tc = add(el, "timecode")
    add_rate(tc, fps)
    add(tc, "string", "00:00:00:00")
    add(tc, "frame", 0)
    add(tc, "displayformat", "NDF")


def video_format(node, fps, size):
    v = add(node, "samplecharacteristics")
    add_rate(v, fps)
    add(v, "width", size[0])
    add(v, "height", size[1])
    add(v, "anamorphic", "FALSE")
    add(v, "pixelaspectratio", "square")
    add(v, "fielddominance", "none")


def audio_format(node, sample_rate=48000):
    a = add(node, "samplecharacteristics")
    add(a, "depth", 24)
    add(a, "samplerate", sample_rate)


def timing(el, start, end, src_in, src_out, fps, src_fps):
    require(0 <= start < end and 0 <= src_in < src_out, f"Invalid timing {el.findtext('name')}")
    for name, n in (("start", start), ("end", end), ("in", src_in), ("out", src_out)):
        setval(el, name, n)
    if el.tag == "clipitem":
        first = round(src_in * TICKS / rate(src_fps))
        setval(el, "pproTicksIn", first)
        setval(el, "pproTicksOut", first + round((end - start) * TICKS / rate(fps)))


def file_url(path):
    uri = path.resolve().as_uri()
    return uri.replace("file:///", "file://localhost/", 1)


def assemble(root, out, cfg, cuts):
    fps, size, total = cfg["fps"], cfg["size"], cfg["total"]
    doc = ET.Element("xmeml", version="5")
    seq = add(doc, "sequence", id="sequence-1")
    add(seq, "name", root.name + " - " + out.name)
    add(seq, "duration", total)
    add_rate(seq, fps)
    timecode(seq, fps)
    m = add(seq, "media")
    video = add(m, "video")
    video_format(add(video, "format"), fps, size)
    audio = add(m, "audio")
    add(audio, "numOutputChannels", 2)
    audio_format(add(audio, "format"))
    tracks = {f"V{i}": add(video, "track") for i in range(1, 7)}
    tracks.update({f"A{i}": add(audio, "track", premiereTrackType="Stereo") for i in range(1, 5)})
    files = {}
    still_duration = total + round(fps * 60)
    for role in ("V3", "V4"):
        Image.new("RGBA", size, (0, 0, 0, 0)).save(out / f"ai-cut-{role}.png")
    effects = []
    if any(c["transition"] == "dip" for c in cuts):
        # Even with ignored opacity metadata the graphic itself has only 14% alpha.
        Image.new("RGBA", size, (0, 0, 0, 36)).save(out / "ai-cut-dip.png")

    def place(role, label, key, a, b, x=0, y=None, still=False):
        is_audio = role.startswith("A")
        path = (out if still else root) / key
        meta = {} if still else cfg["media"][key]
        native = meta.get("fps", fps)
        dur = still_duration if still else meta.get("frames", round(meta["audio_seconds"] * fps))
        y = x + b - a if y is None else y
        require(y <= dur, f"{key} too short for {role} at {a}")
        if is_audio:
            require(
                meta["channels"] and y <= round(meta["audio_seconds"] * native) + 1,
                f"Insufficient audio in {key} for {role} at {a}",
            )
        c = add(tracks[role], "clipitem", id="clipitem-" + role + "-" + label)
        if is_audio:
            c.set("premiereChannelType", "mono" if meta["channels"] == 1 else "stereo")
        add(c, "name", f"{role} {label} | {path.name}")
        add(c, "enabled", "TRUE")
        add(c, "duration", dur)
        add_rate(c, native)
        timing(c, a, b, x, y, fps, native)
        if not is_audio:
            if still:
                add(c, "stillframe", "TRUE")
            add(c, "alphatype", "straight" if still else "none")
            add(c, "pixelaspectratio", "square")
        if path in files:
            add(c, "file", id=files[path])
        else:
            fid = files[path] = f"file-{len(files) + 1}"
            f = add(c, "file", id=fid)
            add(f, "name", path.name)
            add(f, "pathurl", file_url(path))
            add_rate(f, native)
            add(f, "duration", dur)
            timecode(f, native)
            streams = add(f, "media")
            if still or "frames" in meta:
                v = add(streams, "video")
                video_format(v, native, size if still else [meta["width"], meta["height"]])
                if still:
                    add(v, "stillframe", "TRUE")
                add(v, "duration", dur)
            if meta.get("channels"):
                au = add(streams, "audio")
                audio_format(au, meta["sample_rate"])
                add(au, "channelcount", meta["channels"])
        source = add(c, "sourcetrack")
        add(source, "mediatype", "audio" if is_audio else "video")
        add(source, "trackindex", 1)
        if not still and not is_audio:
            scale = min(size[0] / meta["width"], size[1] / meta["height"]) * 100
            if abs(scale - 100) > 0.0001:
                fx = add(add(c, "filter"), "effect")
                for tag, val in (
                    ("name", "Basic Motion"),
                    ("effectid", "basic"),
                    ("effectcategory", "motion"),
                    ("effecttype", "motion"),
                    ("mediatype", "video"),
                ):
                    add(fx, tag, val)
                param = add(fx, "parameter")
                for tag, val in (("parameterid", "scale"), ("name", "Scale"), ("value", f"{scale:.6f}")):
                    add(param, tag, val)

    for c in cuts:
        name, key = c["id"], c["source"]
        a, b, x, y = c["start"], c["end"], c["src_in"], c["src_out"]
        place("V" + str(c["track"]), name, key, a, b, x, y)
        place("V3", name, "ai-cut-V3.png", a, b, still=True)
        if c["transition"] == "dip":
            effects.append(dict(id="FX" + name, kind="dip", start=a - 2, end=a + 2, text=""))
        if cfg["media"][key]["channels"]:
            place("A4", name, key, a, b, x, y)
    for seg in cfg["radio"]:
        place("A1", seg["id"], seg["source"], seg["start"], seg["end"], seg["src_in"], seg["src_out"])
    place("V4", "GLOBAL", "ai-cut-V4.png", 0, total, still=True)
    captions = []
    sfx_end = 0
    for i, mark in enumerate(cfg["markers"], 1):
        a, b, text, kind = (mark[k] for k in ("start", "end", "text", "kind"))
        if kind not in ("subtitle", "title"):
            marker = add(seq, "marker")
            add(marker, "name", kind + (" | " + text if text else ""))
            add(marker, "in", a)
            add(marker, "out", b)
        if kind == "sfx" and mark["source"]:
            require(a >= sfx_end, "Overlapping SFX on A2")
            place("A2", f"S{i:04d}", mark["source"], a, b, mark["src_in"])
            sfx_end = b
        if kind in ("dialogue", "subtitle") and text:
            captions.append(dict(id=f"SUB{i:04d}", kind="subtitle", start=a, end=b, text=text))
        if kind == "title":
            effects.append(dict(id=f"TITLE{i:04d}", kind="title", start=a, end=b, text=text))
    cfg["events"] = {"V5": sorted(effects, key=lambda x: x["start"]), "V6": captions}
    for role, events in cfg["events"].items():
        last = 0
        for e in events:
            a, b = display(e, fps)
            require(a >= last, f"{role} colliding cues at frame {a}. Separate them in markers.csv.")
            if e["kind"] == "dip":
                place(role, e["id"], "ai-cut-dip.png", a, b, still=True)
            else:
                text_item(tracks[role], role, e, fps, size)
            last = b
    for role, tr in tracks.items():
        add(tr, "enabled", "FALSE" if role == "A4" else "TRUE")
        add(tr, "locked", "FALSE")
    return doc


def display(e, fps):
    a, b = e["start"], e["end"]
    if e["kind"] == "subtitle":
        b = max(a + 1, b - round(0.1 * fps))
    return a, b


def text_item(track, role, e, fps, size):
    a, b = display(e, fps)
    g = add(track, "generatoritem", id="generatoritem-" + e["id"])
    add(g, "name", f"{role} {e['id']} | {e['text']}")
    add(g, "enabled", "TRUE")
    add(g, "duration", b - a)
    add_rate(g, fps)
    timing(g, a, b, 0, b - a, fps, fps)
    effect = add(g, "effect")
    for k, v in (
        ("name", "Text"),
        ("effectid", "Text"),
        ("effectcategory", "Text"),
        ("effecttype", "generator"),
        ("mediatype", "video"),
    ):
        add(effect, k, v)
    for key, val in (
        ("str", e["text"]),
        ("size", max(12, round(size[1] * (0.045 if role == "V6" else 0.07)))),
        ("origin", None),
    ):
        p = add(effect, "parameter")
        add(p, "parameterid", key)
        add(p, "name", "Text" if key == "str" else key.title())
        v = add(p, "value", val)
        if key == "origin":
            add(v, "horiz", 0)
            add(v, "vert", 0.38 if role == "V6" else 0)
    return g


def write_xml(doc, path):
    ET.indent(doc, space="  ")
    path.write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n'
        + ET.tostring(doc, encoding="utf-8")
    )
    ET.parse(path)
