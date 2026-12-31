import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import round_one as r
import resume
from test_round_one import case, rows


def interrupted():
    x = case()
    x["question"], x["slot"] = "q063", "q063-original"
    row = x["rows"][0]
    row.update(side="original", state="unscored", reward=None, error="TimeoutError")
    row["clock"].update(elapsed_s=1800.1621, returned=False,
                        samples=[dict(s=t-2.99, status="missing") for t in r.CUTS])
    c = copy.deepcopy(row["calls"][0])
    for key in ("model", "usage", "status"):
        del c[key]
    c.update(started_s=1796.855, elapsed=13.553, events={"counts":{"response.created":1}},
             error="self.wfile.write(line)\nConnectionResetError: disconnected")
    row["calls"].append(c)
    return x


class Resume(unittest.TestCase):
    def test_timeout_disconnect(self):
        x = interrupted()
        check = r.certify(x)
        self.assertTrue(check["timed_out"])
        self.assertFalse(check["submitted"])
        x["rows"][0]["calls"][-1]["error"] = "self.wfile.write(line)\nBrokenPipeError: closed"
        self.assertEqual(check, r.certify(x))

    def test_do_not_suppress_errors(self):
        for k, v in (("elapsed",1.0),("http",402),("http",429),("http",502),
                     ("status","failed"), ("model","wrong"),("api_error","error"),
                     ("observer_error",True), ("outgoing_body_sha","changed"),
                     ("events",{}), ("error","ConnectionResetError: upstream"),
                     ("error","self.wfile.write(line)\nOtherError: unrelated")):
            x = interrupted()
            x["rows"][0]["calls"][-1][k] = v
            with self.subTest(k=k,v=v), self.assertRaises(ValueError):
                r.certify(x)
        for k,v in (("state","finished"),("error","other"),("reward",0)):
            x = interrupted()
            x["rows"][0][k] = v
            with self.assertRaises(ValueError):
                r.certify(x)
        x = interrupted()
        x["rows"][0]["calls"].append(x["rows"][0]["calls"][0])
        with self.assertRaises(ValueError):
            r.certify(x)

    def test_guard_and_order(self):
        self.assertEqual(len(resume.missing()), 94)
        self.assertEqual(len(r.CARRIED), 96)
        for q in r.CARRIED:
            with self.assertRaises(ValueError):
                r.pending_sides(q)
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp)/"push.json"
            event.write_text(json.dumps(dict(head_commit={"message":r.MESSAGE},before=r.BASE,after="new")))
            with patch.dict(os.environ, GITHUB_EVENT_PATH=str(event), GITHUB_RUN_ATTEMPT="1",
                            GITHUB_EVENT_NAME="push", GITHUB_SHA="new", CME_BATCH="rest",
                            GITHUB_REPOSITORY="Godel-Infinity-Machine/adapters",
                            GITHUB_REF="refs/heads/"+r.BRANCH, CME_RELEASE="yes"):
                visited = set()
                for q in resume.missing():
                    os.environ["CME_QUESTION"] = q
                    for s in r.pending_sides(q):
                        r.invocation(q, s)
                        visited.add((q,s))
                self.assertEqual(len(visited), 186)
                for q,s in (("q063","original"),("q063","harbor"),("q071","original"),
                            ("q072","harbor"),("q094","harbor"),("q126","harbor")):
                    os.environ["CME_QUESTION"] = q
                    with self.assertRaises(ValueError):
                        r.invocation(q,s)

    def early(self):
        x = interrupted()
        row = x["rows"][0]
        row["error"] = "Stream interrupted"
        row.pop("natural", None)
        row["clock"].update(elapsed_s=390, samples=[dict(s=388, status="missing")])
        row["calls"][-1].update(started_s=384, elapsed=5.129, error=(
            "resp.iter_lines()\nhttpx.RemoteProtocolError: peer closed connection "
            "without sending complete message body (incomplete chunked read)"))
        return x

    def test_interrupted_is_not_a_score_or_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            x = self.early()
            with self.assertRaises(ValueError):
                r.certify(x)
            r.record_result(x, Path(tmp))
            self.assertFalse((Path(tmp)/"verified.json").exists())
            self.assertEqual(resume.read(Path(tmp)/"interrupted.json")["reason"],
                             "incomplete_chunked_read")

    def test_hard_errors_remain_hard(self):
        for k,v in (("http",402),("http",429),("http",503),("api_error","response.failed"),
                    ("response_error","bad"),("observer_error",True),("events",{}),
                    ("outgoing_body_sha","x"),("unparsed_data",1),("usage",{"tokens":5}),
                    ("error","BrokenPipeError: downstream"),("status","completed"),
                    ("events",{"counts":{"response.created":1,"response.failed":1}})):
            x = self.early()
            x["rows"][0]["calls"][-1][k] = v
            with self.subTest(k=k,v=v), tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                r.record_result(x, Path(tmp))
        x = self.early()
        x["rows"][0]["calls"][0]["http"] = 429
        self.assertFalse(r.interrupted_stream(x["rows"][0]))
        x = case()
        x["rows"][0]["verifier"] = 0
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            r.record_result(x, Path(tmp))

    def test_surviving_side_is_kept_in_both_orders(self):
        for side in r.SIDES:
            other = next(s for s in r.SIDES if s != side)
            good = rows(["q082"])[r.SIDES.index(other)]
            cut = dict(slot=f"q082-{side}", match=good["match"], reason="incomplete_chunked_read")
            resume.validate_attempt("q082", [good], [cut])
            with self.assertRaises(ValueError):
                resume.validate_attempt("q082", [good], [])
            with self.assertRaises(ValueError):
                resume.validate_attempt("q082", [good,good], [cut])
            with self.assertRaises(ValueError):
                resume.validate_attempt("q082", [good], [dict(cut,submitted=True)])

    def test_two_partial_pairs(self):
        for q in ("q072","q094"):
            a = resume.HARBOR[q]
            self.assertEqual(r.pending_sides(q), ("original",))
            original = dict(a, slot=q+"-original")
            resume.validate_attempt(q, [original], [])
            for invalid in ([dict(original, match="bad")], [a], [original,a]):
                with self.assertRaises(ValueError):
                    resume.validate_attempt(q, invalid, [])

    def test_changed_history_rejected(self):
        with self.assertRaises(ValueError):
            resume.history(rows(r.CARRIED) + list(resume.HARBOR.values()))
