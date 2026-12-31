# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["pyrekordbox==0.5.0", "numpy>=1.26,<3"]
# ///
"""Run with: uv run test_music_grid.py"""
import importlib.util
import struct
import unittest
from pathlib import Path

import numpy as np

spec = importlib.util.spec_from_file_location("music_grid", Path(__file__).with_name("music-grid.py"))
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)


def clicks(times, seconds):
    """Quiet noise with a short burst at each time (ms)."""
    rng = np.random.default_rng(1)
    pcm = rng.normal(0, .001, int(seconds * mg.RATE)).astype(np.float32)
    burst = rng.normal(0, .5, 300) * np.exp(-np.arange(300) / 60)
    for t in times:
        i = int(t / 1000 * mg.RATE)
        if i + 300 < len(pcm):
            pcm[i:i + 300] += burst
    return pcm


def grid(ms):
    return np.array([(i % 4 + 1, 12000, int(t)) for i, t in enumerate(ms)], dtype=mg.GRID)


class Verdicts(unittest.TestCase):
    ms = np.arange(360) * 500.0 + 100  # 120 BPM, 3 minutes

    def verdict(self, times):
        return mg.judge(mg.measure(clicks(times, 181), self.ms), ".wav", 120.0)

    def test_good(self):
        self.assertEqual(self.verdict(self.ms)["verdict"], mg.GOOD)

    def test_late_grid(self):
        self.assertEqual(self.verdict(self.ms + 90)["verdict"], mg.OFFSET)

    def test_wrong_tempo(self):
        got = self.verdict(100 + np.arange(360) * 60000 / 120.1)
        self.assertEqual(got["verdict"], mg.TEMPO)
        self.assertAlmostEqual(got["better_bpm"], 120.1, delta=.02)

    def test_jump(self):
        got = self.verdict(np.where(np.arange(360) < 180, self.ms, self.ms + 130))
        self.assertEqual(got["verdict"], mg.JUMPS)
        self.assertAlmostEqual(got["at"], 90, delta=14)

    def test_live_drummer(self):
        self.assertEqual(self.verdict(self.ms + 60 * np.sin(np.arange(360) / 25))["verdict"], mg.WANDERS)

    def test_no_pulse(self):
        self.assertEqual(self.verdict([])["verdict"], mg.UNSURE)

    def test_short(self):
        self.assertEqual(mg.measure(clicks([], 5), self.ms)["status"], mg.SHORT)


class Bars(unittest.TestCase):
    g = grid(np.arange(100) * 500)

    def test_cues_agree_on_another_beat(self):
        self.assertEqual(mg.cue_bar(self.g, [1000, 9000, 17000]), (3, 3))

    def test_cues_on_beat_one(self):
        self.assertIsNone(mg.cue_bar(self.g, [0, 8000, 16000]))

    def test_mixed_or_few_or_loose(self):
        self.assertIsNone(mg.cue_bar(self.g, [1000, 8000, 17500]))
        self.assertIsNone(mg.cue_bar(self.g, [1000, 9000]))
        self.assertIsNone(mg.cue_bar(self.g, [1100, 9100, 17100]))


class Files(unittest.TestCase):
    def test_parse_grid(self):
        body = grid(np.arange(20) * 500).tobytes()
        other = b"PPTH" + struct.pack(">II", 16, 20) + b"\0" * 8
        tag = b"PQTZ" + struct.pack(">II", 24, 24 + len(body)) + b"\0" * 12 + body
        data = b"PMAI" + struct.pack(">I", 28) + b"\0" * 20 + other + tag
        self.assertEqual(mg.parse_grid(data)["ms"].tolist(), [i * 500 for i in range(20)])
        self.assertIsNone(mg.parse_grid(data[:48]))
        self.assertIsNone(mg.parse_grid(b""))


if __name__ == "__main__":
    unittest.main()
