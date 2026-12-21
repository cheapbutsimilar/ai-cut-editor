"""End-to-end conformance tests run entirely in unique temporary projects."""

import os
from pathlib import Path
from copy import deepcopy
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import cutplan  # noqa: E402
import media  # noqa: E402
from sync import items, bounds, paths  # noqa: E402


def tracks(doc, kind="video"):
    return doc.findall(f"sequence/media/{kind}/track")


def roll(doc, at, delta, adjust_io=False):
    for tr in tracks(doc)[:2]:
        for el in items(tr):
            for key, point in (("start", "in"), ("end", "out")):
                if int(el.findtext(key)) == at:
                    el.find(key).text = str(at + delta)
                    if adjust_io:
                        el.find(point).text = str(int(el.findtext(point)) + delta)


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name)
        for fps in (24, 30):
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"testsrc2=s=320x180:r={fps}:d=5",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=333:sample_rate=48000:duration=5",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-c:a",
                    "aac",
                    "-ac",
                    "2",
                    str(cls.folder / f"{fps}.mp4"),
                ],
                check=True,
            )
        for name, length in (("mix", 12), ("hit", 2)):
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"sine=frequency=1000:duration={length}",
                    str(cls.folder / f"{name}.wav"),
                ],
                check=True,
            )

    def setUp(self):
        self.root = self.folder / f"단편 & 漢字 {self._testMethodName}"
        self.root.mkdir()
        self.work = self.root / "ai-cut"
        self.sources = [f"take {i}.mp4" for i in range(6)]
        for key in self.sources:
            shutil.copyfile(self.folder / "24.mp4", self.root / key)
        self.rules = self.root / "exclude_ranges.json"
        media.save(self.rules, {"take 0.mp4": [[88, 105], [94, 110]]})

    def run_cli(self, *args, ok=True):
        cmd = [
            sys.executable,
            "-B",
            str(SCRIPTS / "ai_cut_editor.py"),
            "--project-dir",
            str(self.root),
            *args,
        ]
        p = subprocess.run(
            cmd, capture_output=True, encoding="utf8", env=dict(os.environ, PYTHONUTF8="1")
        )
        self.assertEqual(p.returncode, 0 if ok else 2, p.stdout + p.stderr)
        return p.stderr

    def music(self):
        for name in ("mix.wav", "hit.wav"):
            shutil.copyfile(self.folder / name, self.root / name)
        (self.root / "markers.csv").write_text(
            "start,end,kind,text,source,src_in\n0,48,title,Cut & Run,,\n48,96,subtitle,한 줄,,\n"
            "96,108,sfx,hit,hit.wav,0\n",
            encoding="utf8",
        )
        self.run_cli()
        draft = media.load(self.work / "plan.json")
        self.assertEqual(draft["safe"]["take 0.mp4"], [[5, 88], [110, 115]])
        self.assertEqual(draft["mode"], "music")
        for c in cutplan.read_sheet(self.work / "cut_sheet.csv"):
            self.assertTrue(
                any(a <= c["src_in"] < c["src_out"] <= b for a, b in draft["safe"][c["source"]])
            )
        # Director explicitly chose six two-second takes including one subtle dip.
        cuts = [
            dict(
                id=f"C{i + 1:04}",
                track=i % 2 + 1,
                source=key,
                start=48 * i,
                end=48 * (i + 1),
                src_in=20,
                src_out=68,
                offset=0,
                transition="dip" if i == 3 else "cut",
                reason="review",
            )
            for i, key in enumerate(self.sources)
        ]
        media.csv_out(self.work / "cut_sheet.csv", cuts, cutplan.FIELDS)
        return cuts

    def test_approval_and_limits(self):
        cuts = self.music()
        self.assertIn("--approve", self.run_cli("build", ok=False))
        self.assertFalse(list(self.work.rglob("*.xml")))
        self.assertFalse(list(self.work.rglob("*.mp4")))
        self.assertFalse(list(self.work.rglob("*.mov")))
        self.assertIn("--replan", self.run_cli(ok=False))
        cuts[1]["transition"] = "dip"
        media.csv_out(self.work / "cut_sheet.csv", cuts, cutplan.FIELDS)
        self.assertIn("80%", self.run_cli("build", "--approve", ok=False))
        cuts[1]["transition"] = "crossfade"
        media.csv_out(self.work / "cut_sheet.csv", cuts, cutplan.FIELDS)
        self.assertIn("use cut", self.run_cli("build", "--approve", ok=False))
        cuts[1]["transition"] = "cut"
        media.csv_out(self.work / "cut_sheet.csv", cuts, cutplan.FIELDS)
        media.save(self.rules, {"take 2.mp4": [[25, 26]]})
        self.assertIn("exclusions", self.run_cli("build", "--approve", ok=False))
        media.save(self.rules, {"wrong.mp4": [[5, 9]]})
        self.assertIn("Unknown excluded video", self.run_cli("--replan", ok=False))

    def test_roll_11_frames_and_repeat(self):
        self.music()
        self.run_cli("build", "--approve")
        base = self.work / "v001"
        original = (base / "timeline.xml").read_bytes()
        doc = ET.fromstring(original)
        vt, at = tracks(doc), tracks(doc, "audio")
        self.assertEqual([len(items(x)) for x in vt], [3, 3, 6, 1, 2, 1])
        self.assertEqual([len(items(x)) for x in at], [1, 1, 0, 6])
        self.assertEqual(at[3].findtext("enabled"), "FALSE")
        self.assertTrue(all(p.is_file() for p in paths(doc).values()))
        self.assertEqual(items(vt[0])[0].findtext("duration"), "120")
        self.assertEqual(bounds(items(vt[5])[0]), (48, 94))
        self.assertIn("00:00:03,900", (base / "subtitles.srt").read_text(encoding="utf-8-sig"))
        self.assertIn(",1,3,0,2,", (base / "subtitles.ass").read_text(encoding="utf-8-sig"))
        self.assertFalse(list(base.rglob("*.mov")))
        roll(doc, 48, 11)
        roll(doc, 144, -4, True)
        ET.SubElement(items(vt[2])[1], "filter").text = "keep me"
        items(vt[5])[0].find("./effect/parameter/value").text = "감독 수정"
        for num, el in enumerate(doc.iter("clipitem")):
            el.set("id", "renumbered-" + str(num))
        ET.ElementTree(doc).write(self.root / "manual.xml", encoding="utf-8", xml_declaration=True)
        self.run_cli("sync-manual", "--xml", "manual.xml")
        self.assertEqual(original, (base / "timeline.xml").read_bytes())
        out = self.work / "v002"
        doc = ET.parse(out / "timeline.xml")
        vt, at = tracks(doc), tracks(doc, "audio")
        for track in (vt[2], at[3]):
            self.assertEqual(
                [bounds(i) for i in items(track)],
                [(0, 59), (59, 96), (96, 140), (140, 192), (192, 240), (240, 288)],
            )
        self.assertEqual([bounds(i) for i in items(vt[4])], [(0, 59), (138, 142)])
        self.assertEqual(bounds(items(vt[5])[0]), (59, 94))
        self.assertIn("감독 수정", (out / "subtitles.ass").read_text(encoding="utf-8-sig"))
        self.assertEqual(items(vt[2])[1].findtext("filter"), "keep me")
        self.assertEqual(items(at[3])[1].findtext("in"), "31")
        self.assertEqual(items(at[3])[0].findtext("out"), "79")
        self.assertTrue(all(p.parent == out for p in paths(doc).values() if p.suffix == ".png"))
        board = media.load(out / "board_index.json")
        self.assertEqual(len(board["overview"]), 32)
        self.assertEqual([x["frame"] for x in board["boundaries"]], [59, 96, 140, 192, 240])
        self.run_cli("sync-manual", "--xml", "ai-cut/v002/timeline.xml")
        self.assertEqual(
            (out / "subtitles.ass").read_bytes(), (self.work / "v003/subtitles.ass").read_bytes()
        )
        media.save(self.rules, {"take 0.mp4": [[75, 76]]})
        self.assertIn(
            "exclusions", self.run_cli("sync-manual", "--xml", "manual.xml", "--base", "v001", ok=False)
        )
        self.assertFalse((self.work / "v004").exists())

    def test_no_picture_overlap_or_reorder(self):
        self.music()
        self.run_cli("build", "--approve")
        xml = self.work / "v001/timeline.xml"
        for reorder in (True, False):
            doc = ET.parse(xml)
            el = items(tracks(doc)[0])[0]
            if reorder:
                el.find("name").text = "V1 C0004 | renamed"
            else:
                el.find("end").text = "49"
            doc.write(self.root / "unsafe.xml", encoding="utf-8")
            err = self.run_cli("sync-manual", "--xml", "unsafe.xml", ok=False)
            self.assertIn("order" if reorder else "overlap", err)
        self.assertFalse((self.work / "v002").exists())

    def test_roundtrip_stereo_and_sidecar(self):
        self.music()
        self.run_cli("build", "--approve")
        base = self.work / "v001"
        doc = ET.parse(base / "timeline.xml")
        roll(doc.getroot(), 48, 4, True)
        audio = doc.find("sequence/media/audio")
        for tr in tracks(doc, "audio"):
            duplicate = deepcopy(tr)
            for el in items(duplicate):
                el.set("id", el.get("id") + "-right")
            audio.insert(list(audio).index(tr) + 1, duplicate)
        # A Premiere version that dropped V6 on export.
        video = doc.find("sequence/media/video")
        video.remove(tracks(doc)[5])
        doc.write(self.root / "stereo.xml", encoding="utf-8")
        edited = (base / "subtitles.ass").read_text(encoding="utf-8-sig").replace("한 줄", "直した歌詞")
        (self.root / "words.ass").write_text(edited, encoding="utf-8")
        self.run_cli("sync-manual", "--xml", "stereo.xml", "--captions", "words.ass")
        second = self.work / "v002"
        synced = ET.parse(second / "timeline.xml")
        for tr in tracks(synced, "audio")[-2:]:
            self.assertEqual(bounds(items(tr)[0]), (0, 52))
        self.assertIn("直した歌詞", (second / "subtitles.srt").read_text(encoding="utf-8-sig"))
        self.assertEqual(bounds(items(tracks(synced)[5])[0]), (52, 94))
        self.assertIn("直した歌詞", items(tracks(synced)[5])[0].findtext("name"))

    def test_dialogue_and_pinned_audio(self):
        (self.root / "markers.csv").write_text(
            "start,end,kind,text,source,src_in\n"
            "4,21,dialogue,안녕,,\n26,42,sfx,door,,\n49,80,dialogue,둘째,,\n"
            "98,144,dialogue,셋째,take 5.mp4,22\n",
            encoding="utf8",
        )
        self.run_cli()
        cfg = media.load(self.work / "plan.json")
        self.assertEqual(cfg["mode"], "dialogue")
        cuts = cutplan.read_sheet(self.work / "cut_sheet.csv")
        self.assertTrue({-10, 10} <= {c["offset"] for c in cuts})
        self.run_cli("build", "--approve")
        doc = ET.parse(self.work / "v001/timeline.xml")
        a1 = items(tracks(doc, "audio")[0])
        for a, b in [(4, 21), (49, 80), (98, 144)]:
            self.assertTrue(any(u <= a < b <= v for u, v in map(bounds, a1)))
        self.assertEqual(a1[-1].findtext("in"), "22")
        self.assertEqual(len(items(tracks(doc)[5])), 3)
        media.save(self.rules, {"take 5.mp4": [[22, 23]]})
        self.assertIn("exclusions", self.run_cli("build", "--approve", ok=False))

    def test_mixed_cfr_and_radio_master(self):
        shutil.copyfile(self.folder / "30.mp4", self.root / "take 0.mp4")
        shutil.copyfile(self.folder / "mix.wav", self.root / "radio.wav")
        (self.root / "markers.csv").write_text(
            "start,end,kind,text\n80,126,dialogue,first\n160,200,dialogue,second\n", encoding="utf8"
        )
        self.run_cli("--mode", "dialogue", "--fps", "24")
        self.run_cli("build", "--approve")
        doc = ET.parse(self.work / "v001/timeline.xml")
        rows = items(tracks(doc, "audio")[0])
        self.assertTrue({80, 160} <= {bounds(i)[0] for i in rows})
        for el in rows:
            self.assertEqual(bounds(el), (int(el.findtext("in")), int(el.findtext("out"))))
        self.assertTrue(
            any(el.findtext("rate/timebase") == "30" for t in tracks(doc)[:2] for el in items(t))
        )


if __name__ == "__main__":
    unittest.main()
