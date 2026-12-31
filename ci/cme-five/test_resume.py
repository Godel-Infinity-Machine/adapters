import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import round_one as r
import resume
from test_round_one import case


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
        self.assertEqual(len(resume.missing()),113)
        self.assertEqual(r.pending_sides("q063"),("harbor",))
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
                    os.environ["CME_QUESTION"]=q
                    for s in r.pending_sides(q):
                        r.invocation(q,s)
                        visited.add((q,s))
                self.assertEqual(len(visited),225)
                for q,s in (("q063","original"),("q070","original"),("q126","harbor")):
                    os.environ["CME_QUESTION"]=q
                    with self.assertRaises(ValueError):
                        r.invocation(q,s)

    def test_q63_pair(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(r,"ROOT",Path(tmp)), patch.dict(
                os.environ,GITHUB_RUN_ID="2",GITHUB_SHA="new"):
            f=r.ROOT/"private/harbor/verified.json"
            f.parent.mkdir(parents=True)
            (r.ROOT/"sealed").mkdir()
            (r.ROOT/"sealed/q063-harbor.cms").write_bytes(b'test')
            check=dict(resume.Q63_ORIGINAL,slot="q063-harbor")
            f.write_text(json.dumps(dict(check,match="wrong")))
            with self.assertRaises(ValueError):
                resume.receipt("q063")
            f.write_text(json.dumps(check))
            resume.receipt("q063")
            self.assertEqual(json.loads((r.ROOT/"checks/q063.json").read_text())["rows"],
                             [resume.Q63_ORIGINAL,check])
