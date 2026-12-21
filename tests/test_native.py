import gzip
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native


class NativeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "테스트 편집.prproj"
        self.output = self.project.with_suffix(".adjustments.prproj")
        child = ET.SubElement
        root = self.root = ET.Element("PremiereData")
        for n in (1, 2):
            seq = child(root, "Sequence", ObjectUID=f"sequence{n}")
            groups = child(child(seq, "TrackGroups"), "TrackGroup")
            child(groups, "Second", ObjectRef="group")
        tracks = child(child(child(root, "VideoTrackGroup", ObjectID="group"), "TrackGroup"), "Tracks")
        root.append(ET.Comment("Preserve this & original byte layout"))
        for n in (1, 2, 3, 4):
            index = str(n - 1)
            child(tracks, "Track", Index=index, ObjectURef=f"track{n}")
            track = child(child(root, "VideoClipTrack", ObjectUID=f"track{n}"), "ClipTrack")
            child(child(track, "Track"), "Index").text = index
            items = child(child(track, "ClipItems"), "TrackItems")
            if n == 2:
                self.empty = items
                continue
            child(items, "TrackItem", ObjectRef=f"item{n}")
            item = child(root, "VideoClipTrackItem", ObjectID=f"item{n}")
            child(child(item, "ClipTrackItem"), "SubClip", ObjectRef=f"sub{n}")
            sub = child(root, "SubClip", ObjectID=f"sub{n}")
            child(sub, "MasterClip", ObjectURef=f"master{n}")
            child(sub, "Clip", ObjectRef=f"timeline{n}")
            master = child(root, "MasterClip", ObjectUID=f"master{n}")
            child(child(master, "Clips"), "Clip", ObjectRef=f"asset{n}")
            if n == 4:
                child(master, "IsAdjustmentLayer").text = "false"
            child(master, "Name").text = "ai-cut-V3.png" if n == 1 else f"renamed {n}"
            for prefix in ("timeline", "asset"):
                clip = child(root, "VideoClip", ObjectID=f"{prefix}{n}")
                child(child(clip, "Clip"), "Source", ObjectRef=f"source{n}")
            source = child(root, "VideoMediaSource", ObjectID=f"source{n}")
            child(child(source, "MediaSource"), "Media", ObjectURef=f"file{n}")
            media = child(root, "Media", ObjectUID=f"file{n}")
            path = self.project.parent / (f"ai-cut-V{n}.png" if n >= 3 else "original.mp4")
            child(media, "FilePath").text = str(path)
            child(media, "RelativePath").text = path.name
            if n >= 3:
                Image.new("RGBA", (32, 18)).save(path)

    def save(self):
        data = ET.tostring(self.root, encoding="utf-8", xml_declaration=True)
        self.project.write_bytes(gzip.compress(data))
        return data

    def test_exclusive_output_and_changes(self):
        raw = self.save()
        self.assertEqual(native.activate(self.project), self.output)
        self.assertEqual(gzip.decompress(self.project.read_bytes()), raw)
        expected = raw.replace(
            b"<Name>renamed 3", b"<IsAdjustmentLayer>true</IsAdjustmentLayer><Name>renamed 3"
        )
        expected = expected.replace(b">false<", b">true<")
        self.assertEqual(gzip.decompress(self.output.read_bytes()), expected)
        with self.assertRaises(FileExistsError):
            native.activate(self.project)
        with self.assertRaisesRegex(ValueError, "already active"):
            native.activate(self.output)

    def test_still_on_another_track(self):
        ET.SubElement(self.empty, "TrackItem", ObjectRef="item3")
        self.save()
        with self.assertRaisesRegex(ValueError, "outside"):
            native.activate(self.project)
        self.assertFalse(self.output.exists())

    def test_master_shared_with_camera(self):
        self.root.find("SubClip/MasterClip").set("ObjectURef", "master3")
        self.save()
        with self.assertRaisesRegex(ValueError, "shared"):
            native.activate(self.project)
        self.assertFalse(self.output.exists())

    def test_opaque_or_offline(self):
        self.save()
        p = self.project.parent / "ai-cut-V4.png"
        Image.new("RGBA", (4, 4), "white").save(p)
        with self.assertRaisesRegex(ValueError, "transparent"):
            native.activate(self.project)
        p.unlink()
        with self.assertRaisesRegex(ValueError, "Relink"):
            native.activate(self.project)
        self.assertFalse(self.output.exists())

    def test_broken_reference_or_bad_input(self):
        self.root.find("SubClip/Clip").set("ObjectRef", "missing")
        self.save()
        with self.assertRaisesRegex(ValueError, "reference"):
            native.activate(self.project)
        self.project.write_bytes(b"unsupported format")
        with self.assertRaisesRegex(ValueError, "gzip XML"):
            native.activate(self.project)
        self.assertFalse(self.output.exists())
