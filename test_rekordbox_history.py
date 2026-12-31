# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["pyrekordbox==0.5.0"]
# ///
"""Run with: uv run test_rekordbox_history.py"""
import random
import unittest

from rekordbox_history import crates_followed


def crate(name, tracks):
    return name, {t: i for i, t in enumerate(tracks)}


class Crates(unittest.TestCase):
    A, B = crate("A", range(20)), crate("B", range(100, 125))

    def test_one_crate_with_extras(self):
        got = crates_followed([0, 1, 2, 900, 3, 4, 5, 901, 7, 8, 9], [self.A, self.B])
        self.assertEqual(got, [dict(name="A", played=9, size=20)])

    def test_two_crates(self):
        got = crates_followed(list(range(100, 125)) + list(range(18)), [self.A, self.B])
        self.assertEqual([(g["name"], g["played"]) for g in got], [("B", 25), ("A", 18)])

    def test_shuffled_or_unrelated(self):
        mixed = list(range(20))
        random.Random(1).shuffle(mixed)
        self.assertEqual(crates_followed(mixed, [self.A]), [])
        self.assertEqual(crates_followed(list(range(500, 520)), [self.A, self.B]), [])


if __name__ == "__main__":
    unittest.main()
