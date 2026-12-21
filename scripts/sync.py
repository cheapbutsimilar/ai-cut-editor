"""Conform a Premiere-exported xmeml by comparing the approved cut order and source paths.

Keep the director's XML tree, including filters, instead of rebuilding from a template.
Reject ambiguous structure rather than matching by a volatile Premiere clipitem number.
"""

from bisect import bisect_left
from copy import deepcopy
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit
from urllib.request import url2pathname
import xml.etree.ElementTree as ET

import cutplan
import radio
from media import rate, require, span
from premiere import add, display, file_url, setval, text_item, timing


def paths(doc):
    result = {}
    for f in doc.iter("file"):
        raw = f.findtext("pathurl")
        if not raw:
            continue
        u = urlsplit(raw)
        require(u.scheme == "file", f"Offline or non-local media: {raw}")
        address = u.path if u.netloc in ("", "localhost") else "//" + u.netloc + u.path
        p = Path(url2pathname(address)).resolve()
        fid = f.get("id")
        require(fid and result.get(fid, p) == p, f"Ambiguous XML file ID: {fid}")
        result[fid] = p
    return result


def copy_assets(doc, base, out):
    refs = paths(doc)
    for f in doc.iter("file"):
        if f.find("pathurl") is None:
            continue
        path = refs[f.get("id")]
        if path.name in {"ai-cut-V3.png", "ai-cut-V4.png", "ai-cut-dip.png"}:
            target = out / path.name
            if not target.exists():
                shutil.copyfile(path, target)
            require(
                target.read_bytes() == (base / path.name).read_bytes(), f"Changed layer asset: {path}"
            )
            setval(f, "pathurl", file_url(target))


def items(track):
    return sorted(
        [c for c in track if c.tag in ("clipitem", "generatoritem")],
        key=lambda e: int(e.findtext("start")),
    )


def bounds(item):
    return int(item.findtext("start")), int(item.findtext("end"))


def by_cut(t, old, new, fps):
    """Stick to the nearest edit in a half-second window, otherwise to the shot head."""
    j = bisect_left(old, t)
    require(j < len(old), "Event outside original sequence")
    if old[j] == t:
        return new[j]
    i = j if old[j] - t <= min(t - old[j - 1], round(fps * 0.5)) else j - 1
    return max(new[j - 1], min(new[j], new[i] + t - old[i]))


def resize_item(item, a, b, x, y, fps, native):
    if item.tag == "generatoritem" or item.findtext("stillframe") == "TRUE":
        setval(item, "duration", max(y, int(item.findtext("duration", "0"))))
    for key in item.findall(".//keyframe/when"):
        t = int(key.text)
        if t >= 0:
            require(
                x <= t <= y,
                f"Keyframe outside new source span: {item.findtext('name')}. Check in Premiere.",
            )
    timing(item, a, b, x, y, fps, native)


def reconcile(root, xml, cfg, before):
    doc = ET.parse(xml).getroot()
    seqs = doc.findall("sequence") or doc.findall("./project/children/sequence")
    require(doc.tag == "xmeml" and len(seqs) == 1, "Export one sequence as Final Cut Pro XML (xmeml)")
    seq = seqs[0]
    fps = cfg["fps"]
    require(
        int(seq.findtext("rate/timebase")) == round(fps)
        and (seq.findtext("rate/ntsc", "FALSE").upper() == "TRUE") == (rate(fps).denominator != 1),
        "Sequence frame rate changed",
    )
    vt = seq.findall("media/video/track")
    at = seq.findall("media/audio/track")
    require(4 <= len(vt) <= 6 and len(at) <= 8, "Unexpected track layout. Retain V1-V6 and A1-A4.")
    require(not seq.findall(".//transitionitem"), "Remove added transitions before reconforming.")
    require(
        not any(
            e.text and e.text.lower() in {"timeremap", "time remap", "speed"}
            for e in seq.findall(".//effectid")
        ),
        "Time remapping needs a new cut sheet",
    )
    refs = paths(doc)

    def path(el):
        f = el.find("file")
        require(f is not None and f.get("id") in refs, f"Unresolved clip {el.findtext('name')}")
        return refs[f.get("id")]

    def check_id(el, expected):
        m = re.match(r"^[VA]\d (C\d+) \|", el.findtext("name", ""))
        require(not m or m[1] == expected, f"Clip order changed near {expected}")

    shots = [(el, k) for k, tr in enumerate(vt[:2], 1) for el in items(tr)]
    shots.sort(key=lambda pair: bounds(pair[0]))
    require(len(shots) == len(before), "Added/deleted shots. Re-plan instead of guessing new IDs.")
    cuts = deepcopy(before)
    report = {"cuts": [], "tracks": {}, "warnings": []}
    for c, (el, tr) in zip(cuts, shots):
        label, native = c["id"], c["src_fps"]
        check_id(el, label)
        require(path(el) == (root / c["source"]).resolve(), f"{label}: reordered or replaced source")
        require(
            el.findtext("enabled", "TRUE").upper() != "FALSE"
            and vt[tr - 1].findtext("enabled", "TRUE").upper() != "FALSE",
            f"Disabled picture {label}",
        )
        a, b = bounds(el)
        x, y = int(el.findtext("in")), int(el.findtext("out"))
        previous = [c[k] for k in ("start", "end", "src_in", "src_out")]
        # XML edited by hand may contain just the new start and end. Infer a roll,
        # keeping the opposite source edge locked. Premiere normally supplies both.
        if (x, y) == (c["src_in"], c["src_out"]) and b - a != c["end"] - c["start"]:
            x += round((a - c["start"]) * rate(native) / rate(fps))
            y = x + span(b - a, native, fps)
        require(y - x == span(b - a, native, fps), f"{label}: conflicting XML IN/OUT or speed change")
        c.update(track=tr, start=a, end=b, src_in=x, src_out=y)
        resize_item(el, a, b, x, y, fps, native)
        if previous != [a, b, x, y]:
            report["cuts"].append(dict(id=label, old=previous, new=[a, b, x, y]))

    old = [0] + [c["end"] for c in before]
    new = [0] + [c["end"] for c in cuts]
    cfg["total"] = new[-1]
    require(
        not cfg["master"] or new[-1] <= int(cfg["media"][cfg["master"]]["audio_seconds"] * fps + 1e-5),
        "Ripple exceeds master length",
    )
    # Original marker times are radio references. Visual events have separate anchored times.
    require(
        all(m["end"] <= new[-1] for m in cfg["markers"] if m["kind"] == "sfx" and m["source"]),
        "An SFX clip would extend past the new end",
    )
    cutplan.validate(root, cfg, cuts, manual=True)
    setval(seq, "duration", new[-1])
    for i in (3, 4):
        layer = items(vt[i - 1])
        targets = cuts if i == 3 else [dict(start=0, end=new[-1], id=None)]
        require(len(layer) == len(targets), f"V{i} adjustment count changed")
        for el, c in zip(layer, targets):
            require(path(el).name == f"ai-cut-V{i}.png", f"Unrecognized layer on V{i}")
            check_id(el, c["id"])
            x = int(el.findtext("in", "0"))
            resize_item(el, c["start"], c["end"], x, x + c["end"] - c["start"], fps, fps)
        report["tracks"][f"V{i}"] = len(layer)
    while len(vt) < 6:
        vt.append(add(seq.find("media/video"), "track"))
    for role in ("V5", "V6"):
        tr = vt[int(role[1]) - 1]
        events = cfg["events"][role]
        layer = items(tr)
        # Some Premiere builds omit Text generators on XML export. Restore only if
        # all text vanished and remaining dip assets match, never guess a partial set.
        if len(layer) < len(events) and len(layer) == sum(e["kind"] == "dip" for e in events):
            for e in events:
                if e["kind"] != "dip":
                    text_item(tr, role, e, fps, cfg["size"])
            layer = items(tr)
            report["warnings"].append(f"Restored missing {role} text generators from base.")
        require(len(layer) == len(events), f"{role} cue count changed")
        last = 0
        for el, e in zip(layer, events):
            if e["kind"] == "dip":
                require(path(el).name == "ai-cut-dip.png", "Unexpected V5 overlay")
                boundary = old.index(e["start"] + 2)
                e.update(start=new[boundary] - 2, end=new[boundary] + 2)
            else:
                require(
                    el.tag == "generatoritem",
                    f"Unsupported {role} graphic. Keep Text or use the sidecar.",
                )
                value = el.find("./effect/parameter[parameterid='str']/value")
                if value is not None and value.text:
                    e["text"] = value.text
                for key in ("start", "end"):
                    e[key] = by_cut(e[key], old, new, fps)
            a, b = display(e, fps)
            require(last <= a < b <= new[-1] and e["start"] < e["end"], f"Invalid {role} cue after roll")
            x = int(el.findtext("in", "0"))
            resize_item(el, a, b, x, x + b - a, fps, fps)
            last = b
        report["tracks"][role] = len(layer)
        for el in layer:
            tr.remove(el)
        tr[:0] = layer
        if tr.find("enabled") is None:
            add(tr, "enabled", "TRUE")

    embedded = [i for i, c in enumerate(cuts) if cfg["media"][c["source"]]["channels"]]
    locked = not cfg["master"] and any(m["kind"] in ("dialogue", "silence") for m in cfg["markers"])
    if locked:
        require(new[-1] == old[-1], "Preserve radio duration or rebuild with adjusted dialogue markers")
    else:
        cfg["radio"] = radio.edit(cfg, cuts)
    # Premiere may split each stereo track into two identical clip streams.
    channels = 2 if len(at) > 4 else 1
    if channels == 2:
        require(len(at) == 8, "Ambiguous audio layout. Export four logical tracks.")

        def signature(tr):
            return [(path(el), bounds(el), el.findtext("in"), el.findtext("out")) for el in items(tr)]

        for i in range(0, 8, 2):
            require(
                signature(at[i]) == signature(at[i + 1]), "Audio channels differ. Check stereo pairs."
            )
    for n in (1, 4):
        group = at[(n - 1) * channels : n * channels]
        layer = items(group[0]) if group else []
        targets = cfg["radio"] if n == 1 else [cuts[i] for i in embedded]
        require(
            len(layer) == len(targets),
            f"A{n} layout changed or channels split. Use the original track layout.",
        )
        for el, c in zip(layer, targets):
            name = c["source"]
            require(path(el) == (root / name).resolve(), f"Unexpected A{n} source")
            check_id(el, c["id"])
            a, b, x, y = [c[k] for k in ("start", "end", "src_in", "src_out")]
            require(
                name not in cfg["safe"] or any(lo <= x < y <= hi for lo, hi in cfg["safe"][name]),
                f"A{n} source violates current exclusions: {name}",
            )
            meta = cfg["media"][name]
            native = meta.get("fps", fps)
            require(
                y <= round(meta["audio_seconds"] * native) + 1, f"{name}: insufficient audio handles"
            )
            resize_item(el, a, b, x, y, fps, native)
        if channels == 2:
            for left, right in zip(layer, items(group[1])):
                for key in ("start", "end", "in", "out", "pproTicksIn", "pproTicksOut"):
                    setval(right, key, left.findtext(key))
        report["tracks"][f"A{n}"] = len(layer)
    if len(at) > 1:
        require(
            all(0 <= a < b <= new[-1] for a, b in map(bounds, items(at[channels]))),
            "A2 SFX outside sequence",
        )
    report["frames"] = new[-1]
    return doc, cuts, report
