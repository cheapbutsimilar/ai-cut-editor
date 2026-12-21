import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rhythm


def mark(start, end, kind="dialogue"):
    return dict(start=start, end=end, kind=kind, text="")


class RhythmTests(unittest.TestCase):
    def propose(self, mode, total, markers=(), signal=None, fps=24):
        with tempfile.TemporaryDirectory() as folder:
            path = None
            if signal is not None:
                path = Path(folder) / "테스트 master.wav"
                with wave.open(str(path), "wb") as f:
                    f.setparams((1, 2, 16000, 0, "NONE", ""))
                    f.writeframes((signal * 32000).astype("<i2").tobytes())
            rows, analysis = rhythm.plan(mode, fps, total, path, list(markers))
        json.dumps([rows, analysis], allow_nan=False)
        self.assertEqual(rows[0]["start"], 0)
        self.assertEqual(rows[0]["offset"], 0)
        self.assertEqual([r["end"] for r in rows], [r["start"] for r in rows[1:]] + [total])
        self.assertTrue(all(r["start"] < r["end"] for r in rows))
        radio = [r["start"] + r["offset"] for r in rows] + [total]
        self.assertEqual(radio, sorted(set(radio)))
        self.assertEqual(analysis["audio_boundaries"], radio)
        return rows, analysis

    def test_music_transients_and_section_change(self):
        t = np.arange(14 * 16000) / 16000
        tone = 0.02 * np.sin(2 * np.pi * 440 * t)
        tone[t >= 6] *= 9
        tone[t % 0.5 < 0.045] *= 4
        rows, report = self.propose("music", 14 * 24, signal=tone)
        self.assertEqual(len(report["rms_db"]), 1400)
        self.assertIn(144, report["passes"]["skeleton"])
        self.assertIn(168, report["beat_frames"])
        self.assertTrue(report["accent_frames"])
        self.assertTrue(set(report["passes"]["skeleton"]) <= set(report["passes"]["rhythm"]))
        self.assertEqual(report["passes"]["spice"], [r["start"] for r in rows] + [336])
        self.assertLess(sum(r["start"] < 144 for r in rows), sum(r["start"] >= 144 for r in rows))
        self.assertTrue(all(not r["offset"] for r in rows))

    def test_radio_boundaries_stay_on_dialogue_markers(self):
        markers = [mark(0, 78), mark(84, 178), mark(180, 260), mark(270, 275, "sfx")]
        rows, report = self.propose("dialogue", 360, markers)
        self.assertIn(84, report["audio_boundaries"])
        self.assertIn(180, report["audio_boundaries"])
        self.assertIn((94, -10), [(r["start"], r["offset"]) for r in rows])
        self.assertIn((170, 10), [(r["start"], r["offset"]) for r in rows])
        self.assertIn((270, 280), [(r["start"], r["end"]) for r in rows])
        self.assertIn((289, 313), [(r["start"], r["end"]) for r in rows])

    def test_inferred_activity(self):
        t = np.arange(10 * 16000) / 16000
        signal = 0.08 * np.sin(2 * np.pi * 220 * t)
        signal[(t >= 3) & (t < 4)] = 0
        signal[(t >= 6.5) & (t < 7.5)] = 0
        _, report = self.propose("dialogue", 240, signal=signal)
        self.assertEqual([m["start"] for m in report["inferred_activity"]], [0, 96, 180])
        self.assertTrue({96, 180} <= set(report["audio_boundaries"]))

    def test_cadence_without_audio(self):
        rows, report = self.propose("dialogue", 18 * 25, fps=25)
        self.assertTrue(report["warnings"])
        self.assertEqual([r["end"] - r["start"] for r in rows[:5]], [98, 77, 10, 10, 25])
        self.assertTrue({-10, 10} <= {r["offset"] for r in rows})

    def test_overlap_and_short_edits(self):
        markers = [
            mark(14, 48),
            mark(48, 96, "silence"),
            mark(91, 199, "hold"),
            mark(72, 73, "sfx"),
            mark(111, 120, "beat"),
            mark(204, 215),
        ]
        for mode in ("dialogue", "music"):
            self.propose(mode, 1, signal=np.zeros(16000))
            rows, _ = self.propose(mode, 370, markers[::-1], fps=30000 / 1001)
            self.assertTrue(all(not 48 < r["start"] < 199 for r in rows))


if __name__ == "__main__":
    unittest.main()
