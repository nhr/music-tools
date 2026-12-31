# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["mutagen>=1.47", "numpy>=2", "pyrekordbox==0.5.0", "Unidecode>=1.3"]
# ///
"""Run with: uv run test_music_add.py   (uses temporary folders only)"""
import argparse
import io
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

import analysis as A
import music_add as M


def tone(path, title=None, artist=None, genre=None, freq=440):
    path.parent.mkdir(parents=True, exist_ok=True)
    tags = [x for k, v in (("title", title), ("artist", artist), ("genre", genre)) if v for x in ("-metadata", f"{k}={v}")]
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine={freq}:d=1", *tags, str(path)], check=True)


class Keys(unittest.TestCase):
    def test_camelot(self):
        for text, want in {"8A": "8A", "08b": "8B", "Am": "8A", "C": "8B", "F#m": "11A", "G": "9B", "Bb": "6B", "Ebm": "2A",
                           "F# minor": "11A", "E maj": "12B", "Dbm": "12A", "AbM": "4B", "13A": None, "": None, "hello": None}.items():
            self.assertEqual(A.camelot(text), want, text)


class Bars(unittest.TestCase):
    def test_first_bar(self):
        ms, beats = np.arange(100, 5000, 500.0), np.array([3, 4, 1, 2, 3, 4, 1, 2, 3, 4])
        self.assertEqual(A.first_bar(ms, beats, 0), 1100)
        self.assertEqual(A.first_bar(ms, beats, 1150), 1100)
        self.assertEqual(A.first_bar(ms, beats, 1400), 3100)
        self.assertIsNone(A.first_bar(ms, beats, 4900))


class Add(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        for n in ("dl", "tracks", "samples", "apple"):
            (self.d / n).mkdir()
        con = sqlite3.connect(self.d / "h.sqlite")
        con.execute('CREATE TABLE "ATRACKS" ("PATH" TEXT PRIMARY KEY)')
        con.commit()
        con.close()
        for k, v in dict(DOWNLOADS="dl", TRACKS="tracks", SAMPLES="samples", APPLE="apple", HISTORY="h.sqlite", PENDING="p.json").items():
            p = patch.object(M, k, self.d / v)
            p.start()
            self.addCleanup(p.stop)

    def run_add(self, *answers, dry=False):
        out = io.StringIO()
        with patch("builtins.input", side_effect=answers), redirect_stdout(out):
            M.cmd_add(argparse.Namespace(dry_run=dry))
        return out.getvalue()

    def names(self, d):
        return sorted(p.name for p in (self.d / d).iterdir())

    def test_never_replaces_a_track(self):
        old = self.d / "tracks/Kaj - Song.mp3"
        tone(old, freq=200)
        before = old.read_bytes()
        tone(self.d / "dl/x.mp3", "SONG", "Kåj")
        self.assertIn("already in tracks", self.run_add())
        self.assertEqual(old.read_bytes(), before)
        self.assertTrue((self.d / "dl/x.mp3").exists())
        for move in (True, False):
            with self.assertRaises(FileExistsError):
                M.place(self.d / "dl/x.mp3", old, move)
        self.assertEqual(old.read_bytes(), before)

    def test_two_downloads_with_one_name(self):
        tone(self.d / "dl/a.mp3", "T", "A")
        tone(self.d / "dl/b.mp3", "T", "A", freq=300)
        self.run_add("y")
        self.assertEqual((self.names("tracks"), self.names("dl")), (["A - T.mp3"], ["b.mp3"]))

    def test_sorting_and_names(self):
        tone(self.d / "dl/1.mp3", "One/Two", "Björk")
        tone(self.d / "dl/2.mp3", "Horn", "DJ", "DJ Tools")
        tone(self.d / "dl/loop 126.wav")
        tone(self.d / "dl/mystery.mp3")
        out = self.run_add("y")
        self.assertEqual(self.names("tracks"), ["Bjork - One-Two.mp3"])
        self.assertEqual(self.names("samples"), ["DJ - Horn.mp3", "loop 126.wav"])
        self.assertIn("fix the tags", out)
        self.assertEqual(self.names("dl"), ["mystery.mp3"])
        self.assertEqual(sorted(r["sample"] for r in M.load_pending()), [False, True, True])

    def test_dry_run_changes_nothing(self):
        tone(self.d / "dl/1.mp3", "T", "A")
        tone(self.d / "apple/Art/Alb/01 Song.m4a", "Song")
        self.run_add(dry=True)
        self.assertEqual((self.names("tracks"), M.load_pending()), ([], []))

    def test_apple_music_remembers_answers(self):
        tone(self.d / "apple/It's Me/Alb/01 Yes.m4a", "Yes")
        tone(self.d / "apple/It's Me/Alb/02 No.m4a", "No")
        self.run_add("y", "n")
        self.assertEqual(self.names("tracks"), ["It's Me - Yes.m4a"])
        self.assertIn("Apple Music: 0 new", self.run_add())
        self.assertTrue((self.d / "apple/It's Me/Alb/01 Yes.m4a").exists())


if __name__ == "__main__":
    unittest.main()
