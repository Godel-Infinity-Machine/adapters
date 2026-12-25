"""Free controls for input integrity, the original parser, the PR verifier and the API bridge."""

import base64
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import bridge
from data import WORK, SUBSET, read, require, evaluate, extract, save
from report import schedule, summarize


def verify(q, p):
    score = WORK / "harbor" / q / "tests/score.py"
    return float(
        subprocess.check_output([sys.executable, "-I", str(score), str(p)], text=True)
    )


def no_calls():
    cfg = dict(stage="mock", q="q126", model=bridge.MODEL, url=bridge.URL)

    def stub(cmd):
        require(
            cmd[:3] == ["python", "-I", "/opt/cme/kernel.py"],
            "Unexpected Python command",
        )
        code = json.loads(base64.b64decode(cmd[-1]))["code"]
        if "CMECOUNT" in code:
            return "CMECOUNT 2"
        require("REUSED" in code, "Unexpected mock snippet")
        return "REUSED 3"

    with tempfile.TemporaryDirectory() as d:
        for side in ("original", "harbor"):
            out = Path(d) / side
            receipt = bridge.infer(dict(cfg, side=side), stub, out)
            require(
                receipt["tools"] == 2 and len(receipt["usage"]) == 3,
                "Mock routing failed",
            )
            scores = evaluate("q126", receipt["answer"])
            save(out / "numeric.json", receipt["answer"])
            require(
                scores["original"] == 0
                and scores["minus"] > 0
                and math.isclose(scores["minus"], verify("q126", out / "numeric.json")),
                "Signed replay failed",
            )


def check_stats():
    rows = []
    for r, q, s in schedule("full"):
        val = r / 10 if s == "original" else r / 10 + 0.05
        rows.append(
            dict(
                stage="full",
                q=q,
                repeat=r,
                side=s,
                id=f"{r}-{q}-{s}",
                primary=val,
                upstream_minus=val,
                upstream_raw=val,
                protocol="test",
                prompt_sha=q,
                tools=1,
                parsed=True,
                truncated=False,
                calls=2,
                input_tokens=1,
                output_tokens=2,
            )
        )
    result = summarize("full", rows)
    require(
        len(rows) == 114
        and len(list(schedule("smoke"))) == 10
        and math.isclose(result["primary"]["original"]["sem"], 0.1 / math.sqrt(3))
        and math.isclose(result["mse_question_means"], 0.05**2)
        and result["primary"]["ranges_overlap"],
        "SEM or MSE error",
    )
    for invalid in (
        rows[:-1],
        rows + [rows[0]],
        [dict(rows[0], stage="smoke")] + rows[1:],
    ):
        try:
            summarize("full", invalid)
        except ValueError:
            continue
        raise ValueError("Bad rows accepted")


def validate():
    failures = []
    with tempfile.TemporaryDirectory() as d:
        for q in SUBSET:
            solution = WORK / "harbor" / q / "solution/answer.json"
            value = read(solution)
            require(
                extract(json.dumps(value), q) == value, "Cannot recover reference: " + q
            )
            scores = evaluate(q, value)
            require(
                scores["minus"] == 1
                and verify(q, solution) == 1
                and verify(q, Path(d) / "absent") == 0,
                "Oracle/NOP verifier control failed: " + q,
            )
            if scores["original"] != 1:
                failures.append(q)
    require(failures == ["q126"], "Unexpected signed control difference")
    check_stats()
    no_calls()
    print(
        "PASS offline: signed 19/19, original 18/19 (Q126), empty 19 zero scores. Mock routing, SEM and MSE OK."
    )
