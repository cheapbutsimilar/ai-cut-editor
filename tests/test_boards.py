import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import boards


def ramp(path, count, fps=24):
    """Each image is its own frame number modulo 256 in full-range grey."""
    raw = b"".join(bytes([i % 256]) * (64 * 36) for i in range(count))
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-s",
            "64x36",
            "-framerate",
            str(fps),
            "-i",
            "-",
            "-c:v",
            "ffv1",
            str(path),
        ],
        input=raw,
        check=True,
    )


def shot(path, start, end, src_in, fps=24):
    return dict(
        id=f"C{start:04}",
        source=path.name,
        start=start,
        end=end,
        src_in=src_in,
        src_out=src_in + (end - start) * fps // 24,
        src_fps=fps,
        transition="cut",
    )


class BoardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "보드"
        self.src = self.root / "컷 01.mkv"

    def test_boundaries_and_overview(self):
        ramp(self.src, 300)
        cuts = [shot(self.src, i * 12, i * 12 + 12, 0 if i % 2 else 244) for i in range(11)]
        index = boards.generate(self.root, self.out, 24, cuts)
        self.assertEqual(index, json.loads((self.out / "board_index.json").read_text("utf8")))
        self.assertEqual(index["sheets"], ["06_Overview.jpg", "07_Details.jpg", "07_Details_002.jpg"])
        for name in index["sheets"]:
            with Image.open(self.out / name) as im:
                im.verify()
        self.assertEqual(len(index["overview"]), 32)
        self.assertEqual(index["overview"][0]["frame"], 0)
        self.assertEqual(index["overview"][-1]["frame"], 131)
        self.assertEqual(len(index["boundaries"]), 10)
        for i, row in enumerate(index["boundaries"], 1):
            self.assertEqual(row["frame"], i * 12)
            self.assertIn("LUMA JUMP", row["flags"])
            self.assertEqual([s["frame"] for s in row["samples"]], list(range(i * 12 - 2, i * 12 + 2)))
            for sample in row["samples"]:
                self.assertEqual(sample["luma"], sample["source_frame"])

    def test_preview_rate_and_length(self):
        ramp(self.src, 48)
        cuts = [shot(self.src, 0, 24, 24), shot(self.src, 24, 48, 0)]
        index = boards.generate(self.root, self.out, 24, cuts, self.src)
        before, after = index["boundaries"][0]["samples"][1:3]
        self.assertEqual((before["luma"], after["luma"]), (23, 24))
        self.assertEqual((before["source_frame"], after["source_frame"]), (47, 0))
        with self.assertRaisesRegex(ValueError, "fps"):
            boards.generate(self.root, self.out, 25, cuts, self.src)
        with self.assertRaisesRegex(ValueError, "frames"):
            boards.generate(self.root, self.out, 24, cuts[:1], self.src)

    def test_accurate_seek_and_single_cut(self):
        ramp(self.src, 1500, 48)
        cuts = [shot(self.src, 0, 24, 1401, 48)]
        index = boards.generate(self.root, self.out, 24, cuts)
        self.assertEqual(index["boundaries"], [])
        for sample in index["overview"]:
            source = sample["frame"] * 2 + 1401
            self.assertEqual(sample["source_frame"], source)
            self.assertEqual(sample["luma"], source % 256)


if __name__ == "__main__":
    unittest.main()
