"""Run offline with uv run python -m unittest discover -s tests."""

import json
import runpy
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from cme_spectrumbench.adapter import TEMPLATE, CMESpectrumBenchAdapter
from cme_spectrumbench.catalog import PARITY, Question, numbers

verifier = runpy.run_path(str(TEMPLATE / "tests/score.py"))
score = verifier["score"]
evaluate = verifier["evaluate"]


class CatalogTests(unittest.TestCase):
    def test_default_and_parity(self):
        tasks = CMESpectrumBenchAdapter(Path(".")).select()
        self.assertEqual(len({q.task_id for q in tasks}), 190)
        self.assertEqual(len({q.prompt for q in tasks}), 190)
        self.assertEqual(len({q.solution for q in tasks}), 34)
        subset = CMESpectrumBenchAdapter(Path("."), split="parity").select()
        self.assertEqual([q.number for q in subset], list(PARITY))
        self.assertEqual(len(set(subset)), 19)
        self.assertEqual({q.category[0] for q in subset}, set("ABCDEFG"))

    def test_inputs(self):
        self.assertEqual(Question(5).variant, "r75_n80")
        self.assertEqual(Question(57).variant, "r100_n5")
        self.assertEqual(
            Question(90).csv_files[-1], "client/Data_csv/Plots/D1/D1d_L075_r100_n40.csv"
        )
        self.assertEqual(len(Question(126).csv_files), 2)
        self.assertEqual(Question(190).variant, "r75_e50")
        self.assertEqual(Question(6).csv_files[-1], "client/Data_csv/Plots/B1/B1c.csv")
        self.assertEqual(len(Question(11).csv_files), 4)

    def test_invalid_selection(self):
        for params in (
            {"limit": 0},
            {"task_ids": ["../q001"]},
            {"split": "parity", "task_ids": ["q002"]},
        ):
            with self.assertRaises(ValueError):
                CMESpectrumBenchAdapter(Path("."), **params).select()

    def test_tolerances(self):
        for number, sigma, scale in [
            (1, 0.003, 1000),
            (6, 0.005, 10000),
            (36, 0.005, 1000),
            (42, 0.003, 1000),
            (81, 0.003 * 3, 1000),
            (121, 0.01, 1),
        ]:
            self.assertEqual(Question(number).parameters(Path("."), 0), (sigma, scale))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            q = Question(11)
            k, e = [root / f for f in q.axes]
            k.parent.mkdir(parents=True)
            k.write_text("-10 1 3")
            e.write_text("0 4")
            sigma, scale = q.parameters(root, -0.25)
            self.assertAlmostEqual(sigma, 0.25 * ((0.005 / 2) ** 2 + 0.003 / 16) ** 0.5)
            self.assertEqual(scale, 0.1)

    def test_incomplete_source_does_not_publish_partial_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in Question(1).files():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("1")
            dest = root / "tasks"
            with self.assertRaisesRegex(FileNotFoundError, "Missing or empty"):
                CMESpectrumBenchAdapter(dest, limit=2, source_dir=root).run()
            self.assertFalse(dest.exists())

    def test_generate_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            dest = Path(tmp) / "tasks"
            q = Question(126)
            for name in q.files():
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("sample")
            (source / q.solution).write_text("[0.5 -0.7 -0.2]")
            (source / q.prompt).write_text("Return {num} values.")
            adapter = CMESpectrumBenchAdapter(
                dest, task_ids=[q.task_id], source_dir=source
            )
            adapter.run()
            task = dest / q.task_id
            config = tomllib.loads((task / "task.toml").read_text())
            self.assertEqual(config["task"]["name"], "cme-spectrumbench/q126")
            self.assertEqual(config["environment"]["network_mode"], "public")
            self.assertEqual(config["agent"]["network_mode"], "no-network")
            self.assertEqual(config["verifier"]["network_mode"], "no-network")
            self.assertEqual(config["verifier"]["environment_mode"], "separate")
            self.assertEqual(config["artifacts"], ["/workspace/answer.json"])
            instruction = (task / "instruction.md").read_text()
            self.assertIn("Return 3 values.", instruction)
            for name in q.csv_files:
                self.assertIn(f"`{Path(name).name}`", instruction)
            self.assertNotIn(q.solution, instruction)
            self.assertEqual(
                {p.name for p in (task / "environment").rglob("*") if p.is_file()},
                {"Dockerfile", *(Path(p).name for p in q.csv_files)},
            )
            reference = json.loads((task / "tests/reference.json").read_text())
            self.assertEqual(evaluate(task / "solution/answer.json", reference), 1.0)
            self.assertEqual(evaluate(task / "answer.json", reference), 0.0)
            (source / q.solution).write_text("[nan 1 2]")
            self.assertEqual(numbers(source / q.solution), [0.0, 1.0, 2.0])
            adapter.run()
            self.assertEqual(
                json.loads((task / "solution/answer.json").read_text()),
                [0.5, -0.7, -0.2],
            )
            adapter.overwrite = True
            adapter.run()
            self.assertEqual(
                json.loads((task / "solution/answer.json").read_text()), [0.0, 1.0, 2.0]
            )


class VerifierTests(unittest.TestCase):
    def test_reward_file_only_on_successful_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests = shutil.copytree(TEMPLATE / "tests", root / "tests")
            # Redirect the container paths into this temporary working directory.
            wrapper = tests / "test.sh"
            wrapper.write_text(
                wrapper.read_text()
                .replace("/logs/verifier", "logs/verifier")
                .replace("/workspace/answer.json", "answer.json")
            )
            logs = root / "logs/verifier"
            logs.mkdir(parents=True)
            reward = logs / "reward.txt"
            alternate = logs / "reward.json"
            reference = tests / "reference.json"
            reference.write_text('{"values": [1], "sigma": 0.01, "scale": 1}')
            for answer, expected in [(None, 0), ("bad", 0), ("1", 1), ("1", None)]:
                with self.subTest(answer=answer, expected=expected):
                    reward.write_text("0.5")
                    alternate.write_text('{"reward": 0.5}')
                    if answer is not None:
                        (root / "answer.json").write_text(answer)
                    if expected is None:
                        reference.write_text("{")
                    result = subprocess.run(
                        ["bash", str(wrapper)],
                        check=False,
                        cwd=root,
                        capture_output=True,
                        timeout=10,
                    )
                    self.assertFalse(alternate.exists())
                    if expected is None:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertFalse(reward.exists())
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(float(reward.read_text()), expected)

    def test_signed_scientific_json(self):
        reference = {"values": [-0.7, 0.2, -1e-5], "scale": 1, "sigma": 0.01}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "answer.json"
            path.write_text("[2E-1, -1e-05, -0.7]")
            self.assertEqual(evaluate(path, reference), 1.0)

    def test_missing_band_positions(self):
        # B4 has 60 missing entries. All 100 positions count in the mean.
        values = [0.0] * 20 + [25.0] * 40 + [0.0] * 40
        reference = {"values": values, "scale": 1000, "sigma": 0.005}
        all_zero = 0.6 + 0.4 / (1 + (25 / 0.005) ** 2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "answer.json"
            for missing in (0, None, float("nan")):
                answer = [missing] * 20 + [25000] * 40 + [missing] * 40
                path.write_text(json.dumps(answer))
                self.assertEqual(evaluate(path, reference), 1.0)
                path.write_text(json.dumps([missing] * 100))
                self.assertAlmostEqual(evaluate(path, reference), all_zero, places=12)

    def test_invalid_array_entries(self):
        for bad in (True, "NaN", [0], float("inf"), float("-inf")):
            self.assertEqual(score([bad, 1], [0, 1], 0.01, 1), 0.0)
        self.assertEqual(score([None], [0, 1], 0.01, 1), 0.0)

    def test_units_and_continuous_reward(self):
        self.assertEqual(score(12, [0.012], 0.003, 1000), 1.0)
        self.assertAlmostEqual(score(15, [0.012], 0.003, 1000), 0.5)
        self.assertEqual(score(-0.025, [-0.25], 0.001, 0.1), 1.0)

    def test_permutation_only_for_short_arrays(self):
        for values in ([-0.7, 0.2], [0.1, -0.7, 0.3]):
            self.assertEqual(score(values[::-1], values, 0.01, 1.0), 1.0)
        self.assertLess(score([4, 3, 2, 1], [1, 2, 3, 4], 0.01, 1), 0.01)

    def test_bad_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reference = {"values": [1.0], "scale": 1, "sigma": 0.01}
            path = root / "answer.json"
            for value in [
                "",
                "true",
                '"1"',
                "null",
                "[1]",
                "[1,2]",
                "NaN",
                "1e310",
                "1 extra",
                "0" * 80000,
            ]:
                path.write_text(value)
                self.assertEqual(evaluate(path, reference), 0.0)
            path.write_text("1")
            link = root / "link"
            link.symlink_to(path)
            self.assertEqual(evaluate(link, reference), 0.0)
            self.assertEqual(evaluate(path, reference), 1.0)
