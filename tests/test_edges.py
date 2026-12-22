"""Edge contracts: empty input, awkward paths, frame boundaries and resync refusals.

Everything except the CLI class runs on placeholder files, without FFmpeg.
"""

from copy import deepcopy
from fractions import Fraction
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import captions  # noqa: E402
import cutplan  # noqa: E402
import media  # noqa: E402
import premiere  # noqa: E402
import radio  # noqa: E402
import sync  # noqa: E402
from sync import bounds, items  # noqa: E402

NTSC24 = 24000 / 1001
NTSC30 = 30000 / 1001
AWKWARD = "컷 #1 100% (최종) & 'q' [a]+b;c=d.mp4"


def video(path, frames=120, fps=24.0, channels=2):
    """A placeholder file is enough: only the size and time stamp are compared."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"placeholder")
    return dict(
        signature=media.signature(path),
        channels=channels,
        sample_rate=48000,
        audio_seconds=frames / fps if channels else 0,
        frames=frames,
        fps=fps,
        width=320,
        height=180,
    )


def audio(path, seconds):
    path.write_bytes(b"placeholder")
    info = dict(channels=2, sample_rate=48000, audio_seconds=seconds)
    return dict(info, signature=media.signature(path))


def cut(n, source, start, end, src_in, src_out, **extra):
    row = dict(
        id=f"C{n:04}",
        track=2 - n % 2,
        source=source,
        start=start,
        end=end,
        src_in=src_in,
        src_out=src_out,
        offset=0,
        transition="cut",
        reason="test",
    )
    row.update(extra)
    return row


def tracks(doc, kind="video"):
    return doc.findall(f"sequence/media/{kind}/track")


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "단편 #1 100% & 漢字"
        self.root.mkdir()

    def config(self, files, mode="dialogue", master="", fps=24.0, markers=(), trim=0.2):
        return dict(
            mode=mode,
            master=master,
            media=files,
            fps=fps,
            size=[320, 180],
            trim=trim,
            safe=media.safe_ranges(self.root, files, trim),
            total=0,
            markers=list(markers),
            warnings=[],
        )


class InputTests(Project):
    def marks(self, text):
        (self.root / "markers.csv").write_bytes(text.encode("utf-8"))
        return media.markers(self.root)

    def test_missing_empty_and_spreadsheet_markers(self):
        self.assertEqual(media.markers(self.root), [])
        self.assertEqual(self.marks(""), [])
        self.assertEqual(self.marks("start,end,kind,text\r\n"), [])
        rows = self.marks(
            "\ufeffstart,end,kind,text\r\n60,,beat,\r\n0,48,TITLE, 첫날 \r\n"
            '12,72,dialogue,"지금, 가자.",,\r\n'
        )
        self.assertEqual(
            [(m["kind"], m["start"], m["end"], m["text"]) for m in rows],
            [("title", 0, 48, "첫날"), ("dialogue", 12, 72, "지금, 가자."), ("beat", 60, 61, "")],
        )
        self.assertTrue(all(m["source"] == "" and m["src_in"] == 0 for m in rows))

    def test_marker_rows_fail_with_a_line_number(self):
        for row, message in (
            ("5,5,beat,", "markers.csv:2 invalid interval"),
            ("-1,4,beat,", "markers.csv:2 invalid interval"),
            ("0,4,music,", "markers.csv:2 invalid kind"),
            ("0,4,title,", "Empty text at markers.csv:2"),
            ("0,4,dialogue,x,a.mp4,", "markers.csv:2 supply the exact dialogue src_in"),
            ("0,4,sfx,x,a.mp4,0", "markers.csv:2 source must be"),
            # A row cut short by a spreadsheet used to escape as AttributeError.
            ("0,48", "markers.csv:2 invalid kind"),
        ):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, message):
                self.marks("start,end,kind,text,source,src_in\n" + row + "\n")
        with self.assertRaisesRegex(ValueError, "outside project"):
            self.marks("start,end,kind,text,source,src_in\n0,4,sfx,x,../hit.wav,0\n")

    def test_edge_trim_rounds_to_the_nearest_source_frame(self):
        for fps, pad in ((24.0, 5), (NTSC24, 5), (25.0, 5), (30.0, 6), (NTSC30, 6), (60.0, 12)):
            files = {"a.mp4": dict(frames=120, fps=fps)}
            with self.subTest(fps=fps):
                self.assertEqual(
                    media.safe_ranges(self.root, files, 0.2), {"a.mp4": [[pad, 120 - pad]]}
                )
        files = {"a.mp4": dict(frames=120, fps=24.0), "short.mp4": dict(frames=10, fps=24.0)}
        self.assertEqual(
            media.safe_ranges(self.root, files, 0), {"a.mp4": [[0, 120]], "short.mp4": [[0, 10]]}
        )
        # Nothing survives when both trims meet. Audio-only entries have no picture window.
        files["mix.wav"] = dict(audio_seconds=9)
        self.assertEqual(media.safe_ranges(self.root, files, 0.2)["short.mp4"], [])
        self.assertNotIn("mix.wav", media.safe_ranges(self.root, files, 0.2))

    def test_exclusions_are_half_open_source_frames(self):
        files = {"rushes/a.mp4": dict(frames=120, fps=24.0)}
        rules = self.root / "exclude_ranges.json"
        for pairs, expected in (
            ([], [[5, 115]]),
            ([[94, 110], [88, 105]], [[5, 88], [110, 115]]),
            ([[10, 20], [20, 30]], [[5, 10], [30, 115]]),
            ([[0, 3]], [[5, 115]]),
            ([[0, 6]], [[6, 115]]),
            ([[5, 6]], [[6, 115]]),
            ([[114, 115]], [[5, 114]]),
            ([[115, 120]], [[5, 115]]),
            ([[0, 120]], []),
        ):
            media.save(rules, {"rushes/a.mp4": pairs})
            with self.subTest(pairs=pairs):
                self.assertEqual(media.safe_ranges(self.root, files, 0.2)["rushes/a.mp4"], expected)
        # Windows separators and a leading ./ name the same project-relative key.
        media.save(rules, {"rushes\\a.mp4": [[10, 20]], "./rushes/a.mp4": [[30, 40]]})
        self.assertEqual(
            media.safe_ranges(self.root, files, 0.2)["rushes/a.mp4"], [[5, 10], [20, 30], [40, 115]]
        )

    def test_bad_exclusions_are_errors(self):
        files = {"a.mp4": dict(frames=120, fps=24.0), "mix.wav": dict(audio_seconds=9)}
        rules = self.root / "exclude_ranges.json"
        for value in (
            {"missing.mp4": [[1, 2]]},
            {"mix.wav": [[1, 2]]},
            {"../a.mp4": [[1, 2]]},
            {"a.mp4": [[0, 121]]},
            {"a.mp4": [[5, 5]]},
            {"a.mp4": [[9, 5]]},
            {"a.mp4": [[-1, 5]]},
            {"a.mp4": [[5.0, 9]]},
            {"a.mp4": [[True, 9]]},
            {"a.mp4": [[5, 9, 12]]},
            {"a.mp4": [5, 9]},
            {"a.mp4": "5-9"},
            [["a.mp4", 5, 9]],
        ):
            media.save(rules, value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                media.safe_ranges(self.root, files, 0.2)
        rules.write_text("", encoding="utf-8")
        with self.assertRaises(ValueError):
            media.safe_ranges(self.root, files, 0.2)
        rules.unlink()
        for trim in (-0.1, float("nan"), float("inf")):
            with self.subTest(trim=trim), self.assertRaisesRegex(ValueError, "trim"):
                media.safe_ranges(self.root, files, trim)

    def test_frame_rates(self):
        for value, expected in (
            ("24", 24),
            (25.0, 25),
            ("23.976", Fraction(24000, 1001)),
            ("2997/125", Fraction(24000, 1001)),
            (NTSC24, Fraction(24000, 1001)),
            (29.97, Fraction(30000, 1001)),
            ("30000/1001", Fraction(30000, 1001)),
            (59.94, Fraction(60000, 1001)),
        ):
            with self.subTest(value=value):
                self.assertEqual(media.rate(value), expected)
        # A zero denominator used to escape as ZeroDivisionError.
        for value in ("23.98", 12.5, 0, -24, 241, "", "abc", "24/0", "0/0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                media.rate(value)

    def test_source_span_covers_every_touched_frame(self):
        for length, src, seq, expected in (
            (1, 24, 24, 1),
            (48, NTSC24, 24, 48),
            (1, 30, 24, 2),
            (4, 30, 24, 5),
            (5, 24, 30, 4),
            (1, 24, 30, 1),
            (2, 60, NTSC24, 6),
        ):
            with self.subTest(length=length, src=src, seq=seq):
                self.assertEqual(media.span(length, src, seq), expected)

    def test_ndf_timecode_and_ntsc_flags(self):
        for n, fps, expected in (
            (0, 24.0, "00:00:00:00"),
            (23, 24.0, "00:00:00:23"),
            (24, 24.0, "00:00:01:00"),
            (86399, NTSC24, "00:59:59:23"),
            # Non-drop: 29.97 counts 30 labels a second and never skips ;00 and ;01.
            (1800, NTSC30, "00:01:00:00"),
            (107999, NTSC30, "00:59:59:29"),
        ):
            with self.subTest(n=n, fps=fps):
                self.assertEqual(cutplan.timecode(n, fps), expected)
        for fps, timebase, ntsc in (
            (24.0, "24", "FALSE"),
            (25.0, "25", "FALSE"),
            (NTSC24, "24", "TRUE"),
            (NTSC30, "30", "TRUE"),
            (60000 / 1001, "60", "TRUE"),
        ):
            el = ET.Element("clip")
            premiere.add_rate(el, fps)
            with self.subTest(fps=fps):
                self.assertEqual(
                    (el.findtext("rate/timebase"), el.findtext("rate/ntsc")), (timebase, ntsc)
                )


class GuardTests(Project):
    def setUp(self):
        super().setUp()
        self.files = {f"take {i}.mp4": video(self.root / f"take {i}.mp4") for i in range(3)}
        media.save(self.root / "exclude_ranges.json", {"take 0.mp4": [[60, 70]]})

    def check(self, cuts, **changes):
        cfg = self.config(self.files)
        cfg.update(dict(total=cuts[-1]["end"] if cuts else 0), **changes)
        cuts = deepcopy(cuts)
        cutplan.validate(self.root, cfg, cuts)
        return cuts

    def test_forbidden_frames_are_exclusive_at_out(self):
        self.assertEqual(self.config(self.files)["safe"]["take 0.mp4"], [[5, 60], [70, 115]])
        row = self.check([cut(1, "take 0.mp4", 0, 55, 5, 60)])[0]
        self.assertEqual((row["safe_head"], row["safe_tail"]), (0, 0))
        row = self.check([cut(1, "take 0.mp4", 0, 45, 70, 115)])[0]
        self.assertEqual((row["safe_head"], row["safe_tail"]), (0, 0))
        row = self.check([cut(1, "take 0.mp4", 0, 1, 59, 60)])[0]
        self.assertEqual((row["tc_in"], row["tc_out"]), ("00:00:00:00", "00:00:00:01"))
        for start, end, src_in, src_out in (
            (0, 55, 4, 59),  # first trimmed frame
            (0, 56, 5, 61),  # first forbidden frame
            (0, 45, 69, 114),  # last forbidden frame
            (0, 46, 70, 116),  # first frame of the tail trim
            (0, 100, 10, 110),  # spans the whole forbidden range
        ):
            with self.subTest(src_in=src_in, src_out=src_out):
                with self.assertRaisesRegex(ValueError, "exclusions or edge trim"):
                    self.check([cut(1, "take 0.mp4", start, end, src_in, src_out)])

    def test_guard_survives_a_relaxed_rule_file(self):
        cfg = self.config(self.files)
        (self.root / "exclude_ranges.json").unlink()
        cfg["total"] = 56
        with self.assertRaisesRegex(ValueError, "exclusions or edge trim"):
            cutplan.validate(self.root, cfg, [cut(1, "take 0.mp4", 0, 56, 5, 61)])
        # A rule added after planning applies as well.
        media.save(self.root / "exclude_ranges.json", {"take 1.mp4": [[30, 31]]})
        cfg["total"] = 20
        with self.assertRaisesRegex(ValueError, "exclusions or edge trim"):
            cutplan.validate(self.root, cfg, [cut(1, "take 1.mp4", 0, 20, 20, 40)])

    def test_sheet_structure(self):
        a, b = cut(1, "take 1.mp4", 0, 10, 10, 20), cut(2, "take 2.mp4", 10, 20, 10, 20)
        self.check([a, b])
        for rows, message in (
            ([], "Empty cut sheet"),
            ([dict(a, start=1, end=11)], "gap, overlap"),
            ([a, dict(b, start=11, end=21)], "gap, overlap"),
            ([a, dict(b, start=9, end=19)], "gap, overlap"),
            ([dict(a, end=0, src_out=10)], "gap, overlap"),
            ([dict(a, track=3)], "invalid track"),
            ([a, dict(b, id="C0001")], "duplicate ID"),
            ([dict(a, id="c1")], "Bad or duplicate ID"),
            ([dict(a, src_out=21)], "duration mismatch"),
            ([dict(a, source="missing.mp4")], "Unknown video"),
            ([dict(a, transition="dip")], "use cut"),
            ([a, dict(b, transition="crossfade")], "use cut"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.check(rows)
        with self.assertRaisesRegex(ValueError, "Sheet duration changed"):
            self.check([a, b], total=21)
        title = dict(kind="title", start=5, end=20, text="끝", source="", src_in=0)
        self.check([a, b], markers=[title])
        with self.assertRaisesRegex(ValueError, "Markers beyond edit"):
            self.check([a, b], markers=[dict(title, end=21)])

    def test_dip_needs_six_frames_on_both_sides(self):
        rows = [cut(i + 1, f"take {i % 3}.mp4", 6 * i, 6 * i + 6, 10, 16) for i in range(6)]
        rows[3]["transition"] = "dip"
        self.check(rows)
        short = deepcopy(rows)
        short[2].update(end=17, src_out=15)
        short[3].update(start=17, src_out=17)
        with self.assertRaisesRegex(ValueError, "too short for a dip"):
            self.check(short)
        rows[1]["transition"] = "dip"
        with self.assertRaisesRegex(ValueError, "80%"):
            self.check(rows)

    def test_jl_offsets_and_audio_handles(self):
        rows = [cut(1, "take 1.mp4", 0, 48, 20, 68), cut(2, "take 2.mp4", 48, 96, 20, 68)]
        for offset in (7, 12, -7, -12):
            with self.subTest(offset=offset):
                self.check([rows[0], dict(rows[1], offset=offset)])
        for offset in (1, 6, 13, -6, -13):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, "invalid J/L"):
                self.check([rows[0], dict(rows[1], offset=offset)])
        with self.assertRaisesRegex(ValueError, "invalid J/L"):
            self.check([rows[0], dict(rows[1], offset=10)], mode="music")
        with self.assertRaisesRegex(ValueError, "invalid J/L"):
            self.check([dict(rows[0], offset=10), rows[1]])
        # Sound that leads or trails the picture obeys the same trim as the picture.
        self.check([rows[0], dict(rows[1], src_in=15, src_out=63, offset=-10)])
        with self.assertRaisesRegex(ValueError, "J/L audio handles"):
            self.check([rows[0], dict(rows[1], src_in=14, src_out=62, offset=-10)])
        self.check([dict(rows[0], src_in=57, src_out=105), dict(rows[1], offset=10)])
        with self.assertRaisesRegex(ValueError, "J/L audio handles"):
            self.check([dict(rows[0], src_in=58, src_out=106), dict(rows[1], offset=10)])


class XmlTests(Project):
    def build(self, fps=24.0, markers=()):
        name = "러시 #1/" + AWKWARD
        master = "mix & 100%.wav"
        files = {name: video(self.root / name, fps=fps), master: audio(self.root / master, 9)}
        cfg = self.config(files, "music", master, fps, markers)
        cuts = [cut(1, name, 0, 48, 10, 58), cut(2, name, 48, 96, 58, 106)]
        cfg["total"] = 96
        cutplan.validate(self.root, cfg, cuts)
        cfg["radio"] = radio.edit(cfg, cuts)
        out = self.root / "ai-cut" / "v001"
        out.mkdir(parents=True)
        doc = premiere.assemble(self.root, out, cfg, cuts)
        premiere.write_xml(doc, out / "timeline.xml")
        return cfg, cuts, out

    def test_awkward_paths_round_trip_as_file_urls(self):
        for name in (AWKWARD, "a%20b.mp4", "é ü.mov", "深い/階層 & 폴더/c.mp4"):
            path = self.root / name
            url = premiere.file_url(path)
            with self.subTest(name=name):
                self.assertTrue(url.startswith("file://localhost/"), url)
                self.assertTrue(url.isascii())
                for raw in ' #?"<>&;[]':
                    self.assertNotIn(raw, url)
                doc = ET.Element("xmeml")
                ET.SubElement(ET.SubElement(doc, "file", id="file-1"), "pathurl").text = url
                # A later reference to the same file carries only the ID.
                ET.SubElement(doc, "file", id="file-1")
                target = self.root / "url.xml"
                premiere.write_xml(doc, target)
                self.assertEqual(sync.paths(ET.parse(target).getroot()), {"file-1": path})

    def test_unusable_file_references(self):
        def document(*urls):
            doc = ET.Element("xmeml")
            for url in urls:
                ET.SubElement(ET.SubElement(doc, "file", id="file-1"), "pathurl").text = url
            return doc

        with self.assertRaisesRegex(ValueError, "Ambiguous XML file ID"):
            sync.paths(document("file://localhost/a.mp4", "file://localhost/b.mp4"))
        with self.assertRaisesRegex(ValueError, "Offline or non-local"):
            sync.paths(document("https://example.com/a.mp4"))

    def test_ntsc_sequence_with_special_text(self):
        markers = [
            dict(kind="title", start=0, end=48, text='Cut & <Run> "q"', source="", src_in=0),
            dict(kind="subtitle", start=48, end=96, text="한 줄 & <b>", source="", src_in=0),
        ]
        cfg, cuts, out = self.build(NTSC24, markers)
        doc = ET.parse(out / "timeline.xml").getroot()
        self.assertEqual(doc.findtext("sequence/duration"), "96")
        self.assertEqual({e.text for e in doc.iter("timebase")}, {"24"})
        self.assertEqual({e.text for e in doc.iter("ntsc")}, {"TRUE"})
        self.assertEqual(doc.findtext("sequence/timecode/displayformat"), "NDF")
        refs = sync.paths(doc)
        self.assertIn(self.root / "러시 #1" / AWKWARD, refs.values())
        self.assertIn(self.root / "mix & 100%.wav", refs.values())
        vt = tracks(doc)
        self.assertEqual([bounds(i) for i in items(vt[0]) + items(vt[1])], [(0, 48), (48, 96)])
        first = items(vt[0])[0]
        # 10 source frames at 24000/1001 in Premiere ticks, then 48 sequence frames.
        self.assertEqual(first.findtext("pproTicksIn"), str(10 * media.TICKS * 1001 // 24000))
        self.assertEqual(
            int(first.findtext("pproTicksOut")) - int(first.findtext("pproTicksIn")),
            48 * media.TICKS * 1001 // 24000,
        )
        title, caption = items(vt[4])[0], items(vt[5])[0]
        value = "./effect/parameter[parameterid='str']/value"
        self.assertEqual(title.findtext(value), 'Cut & <Run> "q"')
        self.assertEqual(caption.findtext(value), "한 줄 & <b>")
        self.assertEqual((bounds(title), bounds(caption)), ((0, 48), (48, 94)))
        captions.write(out, cfg)
        srt = (out / "subtitles.srt").read_text(encoding="utf-8-sig")
        self.assertIn("00:00:02,002 --> 00:00:03,904\n한 줄 & <b>\n", srt)

    def test_invalid_clip_timing(self):
        for points in ((5, 5, 0, 1), (-1, 5, 0, 6), (0, 5, -1, 4), (0, 5, 3, 3)):
            el = ET.Element("clipitem")
            with self.subTest(points=points), self.assertRaisesRegex(ValueError, "Invalid timing"):
                premiere.timing(el, *points, 24.0, 24.0)

    def test_caption_tail_and_stamps(self):
        for fps, frames in ((24.0, 2), (NTSC24, 2), (25.0, 2), (NTSC30, 3), (60.0, 6)):
            cue = dict(kind="subtitle", start=48, end=96)
            with self.subTest(fps=fps):
                self.assertEqual(premiere.display(cue, fps), (48, 96 - frames))
                # A cue never collapses, and titles keep their full length.
                self.assertEqual(premiere.display(dict(cue, end=49), fps), (48, 49))
                self.assertEqual(premiere.display(dict(cue, kind="title"), fps), (48, 96))
        self.assertEqual(captions.stamp(0, 100), "0:00:00.00")
        self.assertEqual(captions.stamp(59.995, 100), "0:01:00.00")
        self.assertEqual(captions.stamp(3599.9996, 1000), "01:00:00,000")
        self.assertEqual(captions.stamp(7325.25, 1000), "02:02:05,250")

    def test_caption_wording_round_trip(self):
        texts = ["안녕, 세상", "a{b}c, d", "줄1\n줄2", " 앞뒤 공백 ", "끝"]
        cues = [
            dict(id=f"SUB{i:04}", kind="subtitle", start=48 * i, end=48 * i + 48, text=text)
            for i, text in enumerate(texts, 1)
        ]
        cfg = dict(fps=24.0, size=[1920, 1080], events={"V5": [], "V6": deepcopy(cues)})
        captions.write(self.root, cfg)
        for name, newline in (("ass", "\n"), ("srt", "\n"), ("srt", "\r\n")):
            name = "subtitles." + name
            doc = ET.Element("xmeml")
            node = ET.SubElement(ET.SubElement(ET.SubElement(doc, "sequence"), "media"), "video")
            layers = [ET.SubElement(node, "track") for _ in range(6)]
            blank = dict(cfg, events={"V6": [dict(c, text="?") for c in cues]})
            for cue in blank["events"]["V6"]:
                premiere.text_item(layers[5], "V6", cue, 24.0, [1920, 1080])
            edited = self.root / ("edited" + Path(name).suffix)
            data = (self.root / name).read_text(encoding="utf-8-sig")
            edited.write_bytes(("\ufeff" + data.replace("\n", newline)).encode("utf-8"))
            with self.subTest(name=name, newline=newline):
                captions.import_text(edited, blank, doc)
                self.assertEqual([c["text"] for c in blank["events"]["V6"]], texts)
                value = "generatoritem/effect/parameter[parameterid='str']/value"
                self.assertEqual([v.text for v in layers[5].findall(value)], texts)

    def test_caption_refusals(self):
        cues = [
            dict(id=f"SUB{i:04}", kind="subtitle", start=48 * i, end=48 * i + 48, text=f"줄 {i}")
            for i in (1, 2)
        ]
        cfg = dict(fps=24.0, size=[1920, 1080], events={"V5": [], "V6": cues})
        captions.write(self.root, cfg)
        ass = (self.root / "subtitles.ass").read_text(encoding="utf-8-sig")
        srt = (self.root / "subtitles.srt").read_text(encoding="utf-8-sig")
        doc = ET.Element("xmeml")
        for label, name, data, message in (
            ("dropped cue", "a.srt", srt.split("\n\n")[0] + "\n", "Caption count changed"),
            ("renumbered", "b.srt", srt.replace("\n2\n", "\n3\n"), "contiguous numbered SRT"),
            ("empty file", "c.srt", "", "contiguous numbered SRT"),
            ("swapped IDs", "d.ass", ass.replace("SUB0001", "SUB0009"), "Preserve ASS cue IDs"),
            ("override tag", "e.ass", ass.replace("줄 1", "{\\an8}줄 1"), "Only plain text"),
            ("other format", "f.vtt", srt, "Use .ass or .srt"),
        ):
            (self.root / name).write_text(data, encoding="utf-8")
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, message):
                captions.import_text(self.root / name, cfg, doc)
        cues[1]["start"] = 40
        with self.assertRaisesRegex(ValueError, "Overlapping or very short"):
            captions.write(self.root, cfg)


class ResyncTests(Project):
    """Six 24-frame shots, one dip, three cues and a 156-frame master."""

    def setUp(self):
        super().setUp()
        names = [f"컷 {i} #a.mp4" for i in range(3)]
        self.files = {name: video(self.root / name) for name in names}
        self.files["mix.wav"] = audio(self.root / "mix.wav", 6.5)
        media.save(self.root / "exclude_ranges.json", {names[0]: [[88, 110]]})
        markers = [
            dict(kind="title", start=0, end=24, text="제목", source="", src_in=0),
            dict(kind="subtitle", start=24, end=48, text="자막", source="", src_in=0),
            dict(kind="sfx", start=50, end=60, text="문", source="", src_in=0),
        ]
        self.cfg = self.config(self.files, "music", "mix.wav", markers=markers)
        self.cuts = [
            cut(
                i + 1,
                names[i % 3],
                24 * i,
                24 * i + 24,
                60 if i == 0 else 20,
                84 if i == 0 else 44,
                transition="dip" if i == 3 else "cut",
            )
            for i in range(6)
        ]
        self.cfg["total"] = 144
        cutplan.validate(self.root, self.cfg, self.cuts)
        self.cfg["radio"] = radio.edit(self.cfg, self.cuts)
        self.out = self.root / "ai-cut" / "v001"
        self.out.mkdir(parents=True)
        premiere.write_xml(
            premiere.assemble(self.root, self.out, self.cfg, self.cuts), self.out / "timeline.xml"
        )

    def manual(self, edit=None):
        doc = ET.parse(self.out / "timeline.xml")
        if edit:
            edit(doc.getroot())
        path = self.root / "manual.xml"
        doc.write(path, encoding="utf-8", xml_declaration=True)
        cfg = deepcopy(self.cfg)
        doc, cuts, report = sync.reconcile(self.root, path, cfg, deepcopy(self.cuts))
        return doc, cuts, report, cfg

    @staticmethod
    def shots(doc):
        return sorted((el for tr in tracks(doc)[:2] for el in items(tr)), key=bounds)

    def roll(self, at, delta, source=True):
        def edit(doc):
            for el in self.shots(doc):
                for key, point in (("start", "in"), ("end", "out")):
                    if int(el.findtext(key)) == at:
                        el.find(key).text = str(at + delta)
                        if source:
                            el.find(point).text = str(int(el.findtext(point)) + delta)

        return edit

    def ripple(self, index, delta):
        """Trim or extend the tail of one shot and move every later shot with it."""

        def edit(doc):
            for i, el in enumerate(self.shots(doc)):
                a, b = bounds(el)
                if i == index:
                    el.find("out").text = str(int(el.findtext("out")) + delta)
                elif i > index:
                    el.find("start").text = str(a + delta)
                if i >= index:
                    el.find("end").text = str(b + delta)

        return edit

    def test_unchanged_export_is_identity(self):
        doc, cuts, report, cfg = self.manual()
        self.assertEqual(report["cuts"], [])
        self.assertEqual(report["frames"], 144)
        self.assertEqual(report["tracks"], {"V3": 6, "V4": 1, "V5": 2, "V6": 1, "A1": 1, "A4": 6})
        self.assertEqual(cuts, self.cuts)
        self.assertEqual((cfg["events"], cfg["radio"]), (self.cfg["events"], self.cfg["radio"]))

    def test_roll_stops_at_the_forbidden_frame(self):
        doc, cuts, report, _ = self.manual(self.roll(24, 4))
        self.assertEqual(
            [[c[k] for k in ("start", "end", "src_in", "src_out")] for c in cuts[:2]],
            [[0, 28, 60, 88], [28, 48, 24, 44]],
        )
        self.assertEqual([c["id"] for c in report["cuts"]], ["C0001", "C0002"])
        self.assertEqual((cuts[0]["safe_tail"], cuts[1]["safe_head"]), (0, 19))
        vt, at = tracks(doc), tracks(doc, "audio")
        for layer in (vt[2], at[3]):
            self.assertEqual([bounds(i) for i in items(layer)][:2], [(0, 28), (28, 48)])
        with self.assertRaisesRegex(ValueError, r"C0001 .*\[60,89\) violates exclusions"):
            self.manual(self.roll(24, 5))
        # The incoming head may reach the first untrimmed frame, not one before it.
        cuts = self.manual(self.roll(24, -15))[1]
        self.assertEqual((cuts[1]["src_in"], cuts[1]["safe_head"]), (5, 0))
        with self.assertRaisesRegex(ValueError, r"C0002 .*\[4,44\) violates exclusions"):
            self.manual(self.roll(24, -16))

    def test_hand_edited_roll_without_source_points(self):
        cuts = self.manual(self.roll(24, 4, source=False))[1]
        self.assertEqual(
            [[c[k] for k in ("start", "end", "src_in", "src_out")] for c in cuts[:2]],
            [[0, 28, 60, 88], [28, 48, 24, 44]],
        )
        with self.assertRaisesRegex(ValueError, "violates exclusions"):
            self.manual(self.roll(24, 5, source=False))

    def test_ripple_moves_cues_and_keeps_absolute_sound(self):
        doc, cuts, report, cfg = self.manual(self.ripple(0, -4))
        self.assertEqual(report["frames"], 140)
        self.assertEqual(doc.findtext("sequence/duration"), "140")
        self.assertEqual([c["end"] for c in cuts], [20, 44, 68, 92, 116, 140])
        vt, at = tracks(doc), tracks(doc, "audio")
        self.assertEqual([bounds(i) for i in items(vt[3])], [(0, 140)])
        self.assertEqual([bounds(i) for i in items(vt[4])], [(0, 20), (66, 70)])
        self.assertEqual([bounds(i) for i in items(vt[5])], [(20, 42)])
        self.assertEqual([bounds(i) for i in items(at[0])], [(0, 140)])
        self.assertEqual(
            [(e["start"], e["end"]) for e in cfg["events"]["V5"] + cfg["events"]["V6"]],
            [(0, 20), (66, 70), (20, 44)],
        )
        # Radio references keep their absolute time.
        self.assertEqual([(m["start"], m["end"]) for m in cfg["markers"]][2], (50, 60))
        # The 6.5 second master holds 156 frames.
        self.assertEqual(self.manual(self.ripple(5, 12))[2]["frames"], 156)
        with self.assertRaisesRegex(ValueError, "Ripple exceeds master length"):
            self.manual(self.ripple(5, 13))

    def test_structural_changes_are_refused(self):
        def first(doc):
            return self.shots(doc)[0]

        def delete(doc):
            tracks(doc)[0].remove(first(doc))

        def duplicate(doc):
            tracks(doc)[0].append(deepcopy(first(doc)))

        def disable(doc):
            first(doc).find("enabled").text = "FALSE"

        def transition(doc):
            ET.SubElement(tracks(doc)[0], "transitionitem")

        def timebase(doc):
            doc.find("sequence/rate/timebase").text = "30"

        def ntsc(doc):
            doc.find("sequence/rate/ntsc").text = "TRUE"

        def remap(doc):
            effect = ET.SubElement(ET.SubElement(first(doc), "filter"), "effect")
            ET.SubElement(effect, "effectid").text = "timeremap"

        def second_sequence(doc):
            doc.append(deepcopy(doc.find("sequence")))

        def swap(doc, rename=False):
            a, b = self.shots(doc)[:2]
            for key in ("start", "end"):
                a.find(key).text, b.find(key).text = b.findtext(key), a.findtext(key)
            if rename:
                for el in (a, b):
                    el.find("name").text = "renamed in Premiere"

        def replace(doc):
            first(doc).find("name").text = "replaced"
            first(doc).find("file/pathurl").text = premiere.file_url(self.root / "컷 1 #a.mp4")

        def offline(doc):
            first(doc).find("file/pathurl").text = "https://example.com/a.mp4"

        def drop_layer(doc):
            layer = tracks(doc)[2]
            layer.remove(items(layer)[0])

        def overlap(doc):
            first(doc).find("end").text = "25"

        for edit, message in (
            (delete, "Added/deleted shots"),
            (duplicate, "Added/deleted shots"),
            (disable, "Disabled picture C0001"),
            (transition, "Remove added transitions"),
            (timebase, "Sequence frame rate changed"),
            (ntsc, "Sequence frame rate changed"),
            (remap, "Time remapping"),
            (second_sequence, "Export one sequence"),
            (swap, "Clip order changed near C0001"),
            (lambda doc: swap(doc, True), "C0001: reordered or replaced source"),
            (replace, "C0001: reordered or replaced source"),
            (offline, "Offline or non-local media"),
            (drop_layer, "V3 adjustment count changed"),
            (overlap, "C0002: V1/V2 gap, overlap"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.manual(edit)
        for text in ("", "<fcpxml/>"):
            path = self.root / "other.xml"
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises((ValueError, ET.ParseError)):
                sync.reconcile(self.root, path, deepcopy(self.cfg), deepcopy(self.cuts))

    def test_moving_a_shot_between_picture_tracks_is_allowed(self):
        def move(doc):
            vt = tracks(doc)
            el = items(vt[1])[0]
            vt[1].remove(el)
            vt[0].append(el)

        _, cuts, report, _ = self.manual(move)
        self.assertEqual([c["track"] for c in cuts], [1, 1, 1, 2, 1, 2])
        self.assertEqual(report["cuts"], [])

    def test_cue_anchor_near_a_moved_edit(self):
        old, new = [0, 48, 96], [0, 59, 96]
        for t, expected in ((0, 0), (48, 59), (96, 96), (40, 51), (36, 47), (35, 35), (60, 71)):
            with self.subTest(t=t):
                self.assertEqual(sync.by_cut(t, old, new, 24.0), expected)
        # A head-relative cue is clamped to its shortened shot.
        self.assertEqual(sync.by_cut(30, [0, 48, 96], [0, 20, 96], 24.0), 20)
        with self.assertRaisesRegex(ValueError, "outside original sequence"):
            sync.by_cut(97, old, new, 24.0)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.clip = Path(cls.tmp.name) / "ntsc.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=160x90:r=24000/1001:d=3",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                str(cls.clip),
            ],
            check=True,
        )

    def setUp(self):
        self.root = Path(self.tmp.name).resolve() / f"단편 #1 100% (최종) & 'q' {self._testMethodName}"
        self.rushes = self.root / "러시 #1"
        self.rushes.mkdir(parents=True)
        self.work = self.root / "ai-cut"

    def source(self, name=AWKWARD):
        shutil.copyfile(self.clip, self.rushes / name)

    def run_cli(self, *args, ok=True, encoding="utf-8"):
        cmd = [sys.executable, "-B", str(SCRIPTS / "ai_cut_editor.py")]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
        env["PYTHONIOENCODING"] = encoding
        p = subprocess.run(
            [*cmd, "--project-dir", str(self.root), *args], capture_output=True, env=env
        )
        err = p.stderr.decode(encoding, "replace")
        self.assertEqual(p.returncode, 0 if ok else 2, p.stdout.decode(encoding, "replace") + err)
        self.assertNotIn("Traceback", err)
        return err

    def test_empty_inputs_fail_cleanly(self):
        self.assertIn("No video found", self.run_cli(ok=False))
        (self.rushes / "빈 파일.mp4").write_bytes(b"")
        self.assertIn("빈 파일.mp4", self.run_cli(ok=False))
        (self.rushes / "빈 파일.mp4").unlink()
        self.source()
        for args, message in (
            (("--duration", "0"), "No usable frames"),
            (("--duration", "-1"), "No usable frames"),
            (("--trim", "2"), "No usable frames"),
            (("--size", "1920"), "Invalid --size"),
            (("--fps", "23.98"), "Unsupported frame rate"),
            # These three used to end in a traceback instead of the one-line error.
            (("--fps", "24/0"), "Unsupported frame rate"),
            (("--duration", "inf"), "Invalid --duration"),
            (("--duration", "1e308"), "Invalid --duration"),
        ):
            with self.subTest(args=args):
                self.assertIn(message, self.run_cli(*args, ok=False))
        (self.root / "markers.csv").write_text("start,end,kind,text\n0,48\n", encoding="utf-8")
        self.assertIn("markers.csv:2", self.run_cli(ok=False))
        self.assertFalse(list(self.work.iterdir()))
        (self.root / "markers.csv").write_text("", encoding="utf-8")
        self.run_cli()
        header = (self.work / "cut_sheet.csv").read_text(encoding="utf-8-sig").splitlines()[0]
        for text in ("", header + "\n"):
            (self.work / "cut_sheet.csv").write_text(text, encoding="utf-8")
            with self.subTest(sheet=text):
                self.assertIn("Empty cut sheet", self.run_cli("build", "--approve", ok=False))
        err = self.run_cli("sync-manual", "--xml", "none.xml", ok=False)
        self.assertIn("No completed base", err)
        self.assertFalse(list(self.work.glob("v*")))

    def test_ntsc_project_with_awkward_paths_round_trips(self):
        for name in (AWKWARD, "둘째 컷 100%.mp4"):
            self.source(name)
        (self.root / "markers.csv").write_text(
            'start,end,kind,text\n0,24,title,"Cut & <Run>"\n24,96,subtitle,한 줄\n', encoding="utf-8"
        )
        self.run_cli("--sources", "러시 #1")
        plan = media.load(self.work / "plan.json")
        self.assertEqual(plan["fps"], NTSC24)
        names = [f"러시 #1/{name}" for name in (AWKWARD, "둘째 컷 100%.mp4")]
        self.assertEqual(plan["safe"], {name: [[5, 67]] for name in names})
        # 96 frames need both 62-frame windows: no source is repeated or looped.
        self.assertEqual(plan["total"], 96)
        self.run_cli("build", "--approve")
        base = self.work / "v001"
        doc = ET.parse(base / "timeline.xml").getroot()
        self.assertEqual({e.text for e in doc.iter("ntsc")}, {"TRUE"})
        self.assertTrue(all(p.is_file() for p in sync.paths(doc).values()))
        for name in names:
            self.assertIn(self.root / name, sync.paths(doc).values())
        self.run_cli("sync-manual", "--xml", "ai-cut/v001/timeline.xml")
        self.assertEqual(media.load(self.work / "v002/sync_report.json")["cuts"], [])
        self.assertEqual(
            (base / "cut_sheet.csv").read_bytes(), (self.work / "v002/cut_sheet.csv").read_bytes()
        )

    def test_console_that_cannot_encode_the_path(self):
        """Finished work used to be reported as exit 2 on a legacy code page."""
        self.source()
        self.run_cli(encoding="ascii")
        self.assertTrue((self.work / "cut_sheet.csv").is_file())
        self.run_cli("build", "--approve", encoding="cp1252")
        self.assertTrue((self.work / "v001/manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
