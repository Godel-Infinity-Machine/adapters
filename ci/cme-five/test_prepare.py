"""Offline regression checks for the pinned per-question source selection."""

import unittest
from unittest.mock import patch

import data as d
import prepare


class Inputs(unittest.TestCase):
    def selected(self, q):
        with patch.object(d, "obtain") as get:
            files = prepare.obtain_sources([q])
        self.assertEqual(files, {call.args[0] for call in get.call_args_list})
        return {f for f in files if f.startswith("client/Spectra/")}

    def test_each_velocity_question_uses_its_own_triplet(self):
        for band in (1, 2, 3):
            for i in range(5):
                q = f"q{10 * band + 1 + i:03d}"
                with self.subTest(q=q):
                    expected = {
                        f"client/Spectra/B{band}_r100_n{10 * i}_{suffix}.txt"
                        for suffix in ("k", "E", "sp")
                    }
                    self.assertEqual(self.selected(q), expected)

    def test_other_questions_do_not_pull_spectra(self):
        for q in ("q001", "q010", "q016", "q026", "q036", "q126", "q190"):
            self.assertEqual(self.selected(q), set())

    def test_missing_pins_are_reported_before_scoring(self):
        for suffix in ("k", "E", "sp"):
            name = f"client/Spectra/B3_r100_n40_{suffix}.txt"
            with patch.dict(d.M["files"]):
                del d.M["files"][name]
                with self.assertRaisesRegex(ValueError, "q035: unpinned inputs"):
                    self.selected("q035")

    def test_diagnostic_allowlist_is_unchanged(self):
        with self.assertRaisesRegex(ValueError, "Unexpected task"):
            prepare.prepare("q035")


if __name__ == "__main__":
    unittest.main()
