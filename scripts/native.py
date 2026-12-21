"""Opt-in activation of the two adjustment stills in a saved Premiere project."""

import gzip
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zlib

from PIL import Image


_NAMES = {"ai-cut-v3.png": 3, "ai-cut-v4.png": 4}


def _targets(doc, folder):
    objects = {}
    for obj in doc:
        key = obj.get("ObjectID") or obj.get("ObjectUID")
        if key:
            if key in objects:
                raise ValueError(f"Duplicate Premiere object {key}")
            objects[key] = obj

    def ref(node):
        key = (node.get("ObjectRef") or node.get("ObjectURef")) if node is not None else None
        if key not in objects:
            raise ValueError(f"Unsupported Premiere graph (missing reference {key})")
        return objects[key]

    def media_for(clip):
        source = ref(clip.find("Clip/Source"))
        media = source.find("MediaSource/Media")
        return ref(media) if media is not None else None

    # Neither the bin label nor the timeline label identifies the media.
    media_roles = {}
    files = set()
    for media in doc.findall("Media"):
        paths = [
            Path(p.replace("\\", "/"))
            for tag in ("FilePath", "ActualMediaFilePath", "RelativePath")
            if (p := media.findtext(tag))
        ]
        if not any(p.name.casefold() in _NAMES for p in paths):
            continue
        resolved = {(folder / p).resolve() for p in paths}
        if len(resolved) != 1:
            raise ValueError("Conflicting layer media paths. Relink and save the project first.")
        path = resolved.pop()
        if path.name.casefold() not in _NAMES or not path.is_file():
            raise ValueError(f"Missing adjustment still. Relink {path} in Premiere first.")
        if path not in files:
            with Image.open(path) as im:
                if (
                    im.format != "PNG"
                    or im.n_frames != 1
                    or im.convert("RGBA").getchannel("A").getextrema() != (0, 0)
                ):
                    raise ValueError(f"Layer still must be a fully transparent PNG: {path}")
            files.add(path)
        media_roles[media] = _NAMES[path.name.casefold()]
    if len(files) != 2 or len({p.parent for p in files}) != 1 or set(media_roles.values()) != {3, 4}:
        raise ValueError("Expected one dedicated ai-cut-V3.png / ai-cut-V4.png pair from XML import.")

    # A master flag affects every use, including duplicate sequences and disabled items.
    masters, used = {}, set()
    for seq in doc.findall("Sequence"):
        roles = set()
        for group_ref in seq.findall("TrackGroups/TrackGroup/Second"):
            group = ref(group_ref)
            for i, track_ref in enumerate(group.findall("TrackGroup/Tracks/Track")):
                track = ref(track_ref)
                for item_ref in track.findall("ClipTrack/ClipItems/TrackItems/TrackItem"):
                    sub = ref(ref(item_ref).find("ClipTrackItem/SubClip"))
                    role = media_roles.get(media_for(ref(sub.find("Clip"))))
                    if role is None:
                        continue
                    if (
                        group.tag != "VideoTrackGroup"
                        or track.tag != "VideoClipTrack"
                        or i + 1 != role
                        or track_ref.get("Index") != str(i)
                        or track.findtext("ClipTrack/Track/Index", str(i)) != str(i)
                    ):
                        raise ValueError(f"Adjustment still V{role} used outside its dedicated track.")
                    master = ref(sub.find("MasterClip"))
                    clips = master.findall("Clips/Clip")
                    if (
                        master.tag != "MasterClip"
                        or not master.get("ObjectUID")
                        or len(clips) != 1
                        or media_roles.get(media_for(ref(clips[0]))) != role
                    ):
                        raise ValueError(f"Ambiguous master for V{role}. Check the imported still.")
                    masters[master.get("ObjectUID")] = master
                    roles.add(role)
                    used.add(sub)
        if roles and roles != {3, 4}:
            raise ValueError("An imported sequence is missing one adjustment track.")
    if not masters:
        raise ValueError("No matching adjustment tracks in Premiere sequences.")
    for sub in doc.findall("SubClip"):
        m = sub.find("MasterClip")
        if m is not None and m.get("ObjectURef") in masters and sub not in used:
            raise ValueError("Adjustment master shared with an unexpected subclip.")
    return masters


def _activate_bytes(data, folder):
    if b"<!DOCTYPE" in data or b"\x00" in data:
        raise ValueError("Expected Premiere UTF-8 project XML.")
    doc = ET.fromstring(data)
    if doc.tag != "PremiereData":
        raise ValueError("Expected native PremiereData XML.")
    masters = _targets(doc, folder)
    changed = set()

    # Keep the rest byte-for-byte intact, including binary effect values and XML comments.
    def patch(match):
        uid = match[1].decode("utf-8")
        raw = match[0]
        if uid not in masters:
            return raw
        master = masters[uid]
        flags = master.findall("IsAdjustmentLayer")
        if len(flags) > 1 or (flags and flags[0].text not in ("true", "false")):
            raise ValueError("Unsupported adjustment-layer flag.")
        if flags and flags[0].text == "true":
            return raw
        changed.add(uid)
        flag = b"<IsAdjustmentLayer>true</IsAdjustmentLayer>"
        if flags:
            flags[0].text = "true"
            return raw.replace(b"<IsAdjustmentLayer>false</IsAdjustmentLayer>", flag, 1)
        if master.find("Name") is None:
            raise ValueError("Layer master has no Name field.")
        master.insert(list(master).index(master.find("Name")), ET.fromstring(flag))
        return raw.replace(b"<Name>", flag + b"<Name>", 1)

    result = re.sub(
        rb'<MasterClip\s+[^<>]*?\bObjectUID="([^"]+)"[^<>]*>.*?</MasterClip>',
        patch,
        data,
        flags=re.DOTALL,
    )
    if any(m.findtext("IsAdjustmentLayer") != "true" for m in masters.values()):
        raise ValueError("Unsupported Premiere master XML. No activation written.")
    if not changed:
        raise ValueError("Both adjustment tracks are already active.")
    if ET.tostring(doc) != ET.tostring(ET.fromstring(result)):
        raise ValueError("Unexpected XML changes. No activation written.")
    return result


def activate(project: Path) -> Path:
    """Write a new sibling .prproj. Never launch Premiere or alter the input."""
    project = project.resolve()
    if project.suffix.lower() != ".prproj":
        raise ValueError("Save the imported sequence as a .prproj first.")
    target = project.with_suffix(".adjustments.prproj")
    try:
        data = gzip.decompress(project.read_bytes())
        result = gzip.compress(_activate_bytes(data, project.parent), mtime=0)
    except (gzip.BadGzipFile, EOFError, zlib.error, ET.ParseError) as exc:
        raise ValueError("Expected a valid gzip XML Premiere project.") from exc
    with target.open("xb") as stream:
        stream.write(result)
    return target
