"""Synthetic controls. No credentials, no provider, no benchmark answers."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import round_one as r


def case():
    call = dict(attempted=True, http=200, status="completed", model="deepseek-flash",
                usage={"input_tokens": 1}, effort="high", max_output_provided_by_cli=None,
                incoming_body_sha="a", outgoing_body_sha="a")
    clock = dict(limit_s=1800, elapsed_s=500, returned=True,
                 samples=[dict(s=499, status="missing")])
    row = dict(side="harbor", calls=[call], clock=clock, state="finished",
               wire=dict.fromkeys(["model", "instructions", "tools", "reasoning", "user", "developer"], "ok"),
               natural=True, reward=0.9, upstream_signed=0.9, verifier=0.9,
               valid=True, answer_sha="x", exists=True)
    return dict(mode="pair", question="q126", slot="q126-harbor", rows=[row],
                model="deepseek-flash", timeout_sec=1800, catalog_sha=r.PROFILE, codex="0.177.4",
                runtime="974b8743b00bfc78c0d733748bd516eb9d56d9de", inputs={"q": "q126"})


def rows(qs):
    return [dict(slot=f"{q}-{s}", match=q, ok=True, submitted=True,
                 timed_out=False, checkpoints=4) for q in qs for s in r.SIDES]


class Gate(unittest.TestCase):
    def test_partition(self):
        r.plan()
        self.assertEqual(len({x["slot"] for x in rows(r.ALL)}), 380)
        self.assertEqual(len(rows(r.PILOT)), 30)
        self.assertEqual(len(rows(r.REST)), 350)
        self.assertEqual(sum(r.order(q)[0] == "harbor" for q in r.ALL), 95)

    def test_gate_9_not_8_and_no_duplicate(self):
        batch = rows(r.PILOT)
        self.assertEqual(r.validate(batch, r.PILOT), 10)
        batch[0]["submitted"] = False
        self.assertEqual(r.validate(batch, r.PILOT), 9)
        batch[1]["submitted"] = False
        self.assertEqual(r.validate(batch, r.PILOT), 8)
        for items in (batch[:-1], batch + [batch[0]], batch[:-1] + [batch[0]]):
            with self.assertRaises(ValueError):
                r.validate(items, r.PILOT)
        batch[-1]["match"] = "wrong"
        with self.assertRaises(ValueError):
            r.validate(batch, r.PILOT)

    def test_gate_files(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, GITHUB_SHA="a", GITHUB_RUN_ID="1"):
            def write(q, n=2, run="1"):
                items = rows([q])
                for x in items[n:]:
                    x["submitted"] = False
                (Path(temp)/(q+".json")).write_text(json.dumps(dict(
                    rows=items, run=run, commit="a", question=q)))
            for q in r.PILOT:
                write(q)
            write("q126", 1)
            self.assertEqual(r.gate(temp), 9)
            write("q126", 0)
            with self.assertRaises(ValueError):
                r.gate(temp)
            write("q126", run="not-this-run")
            with self.assertRaises(ValueError):
                r.gate(temp)

    def test_errors_and_scoring(self):
        self.assertTrue(r.certify(case())["submitted"])
        for change in (dict(http=429), dict(http=502), dict(http=402), dict(api_error="error"),
                       dict(error="relay"), dict(status="failed"), dict(outgoing_body_sha="wrong")):
            x = case()
            x["rows"][0]["calls"][0].update(change)
            with self.assertRaises(ValueError):
                r.certify(x)
        for change in (dict(verifier=1), dict(upstream_signed=0), dict(state="unscored"),
                       dict(error="Docker"), dict(answer_sha=None)):
            x = case()
            x["rows"][0].update(change)
            with self.assertRaises(ValueError):
                r.certify(x)

    def test_four_observations_and_late_file(self):
        x = case()
        row = x["rows"][0]
        row.update(state="unscored", error="RuntimeError: Harbor error: AgentTimeoutError", reward=None)
        row["clock"].update(elapsed_s=1800.2, returned=False,
                            samples=[dict(s=t-2.99, status="missing") for t in r.CUTS]
                            + [dict(s=1800.3, status="valid")])
        self.assertTrue(r.certify(x)["timed_out"])
        self.assertFalse(r.certify(x)["submitted"])
        self.assertEqual([a["status"] for a in r.checkpoints(row).values()], ["missing"]*4)
        row["clock"]["samples"].pop(0)
        with self.assertRaises(ValueError):
            r.certify(x)

    def test_refuse_reruns_and_unreleased_rest(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"event.json"
            path.write_text(json.dumps({"before": r.BASE, "head_commit": {"message": r.MESSAGE}, "after": "a"}))
            with patch.dict(os.environ, GITHUB_REPOSITORY="Godel-Infinity-Machine/adapters",
                            GITHUB_REF="refs/heads/" + r.BRANCH, GITHUB_EVENT_NAME="push",
                            GITHUB_RUN_ATTEMPT="1", GITHUB_SHA="a", GITHUB_EVENT_PATH=str(path),
                            CME_QUESTION="q071", CME_BATCH="rest", CME_RELEASE="no"):
                with self.assertRaises(ValueError):
                    r.invocation("q071", "original")
                os.environ["CME_RELEASE"] = "yes"
                r.invocation("q071", "original")
                os.environ["GITHUB_RUN_ATTEMPT"] = "2"
                with self.assertRaises(ValueError):
                    r.invocation("q071", "original")
