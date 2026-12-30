"""Free controls for input integrity, the original parser, the PR verifier and the API bridge."""

import base64
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import bridge
from data import SUBSET, WORK, evaluate, parse, read, require, save, score_file
from report import schedule, summarize


def verify(q, p):
    score = WORK / "harbor" / q / "tests/score.py"
    return float(
        subprocess.check_output([sys.executable, "-I", str(score), str(p)], text=True)
    )


def no_calls():
    cfg = dict(stage="mock", q="q126", model=bridge.MODEL, url=bridge.URL)

    def stub(cmd):
        if cmd == bridge.READ_COMMAND:
            return base64.b64encode(b"[1e-1,-0.2,-0.3]").decode()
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
                receipt["tools"] == 2
                and len(receipt["usage"]) == 3
                and receipt["natural_stop"]
                and not receipt["reached_cap"]
                and receipt["distinct_tool_inputs"] == 2
                and receipt["same_args_run"] == 1
                and not any(u["final_only"] for u in receipt["usage"]),
                "Mock routing failed",
            )
            scores = evaluate("q126", receipt["answer"])
            save(out / "numeric.json", receipt["answer"])
            require(
                receipt["answer"] == [0.1, -0.2, -0.3]
                and "99" in receipt["text"]
                and scores["original"] == 0
                and scores["signed"] > 0
                and math.isclose(
                    scores["signed"], verify("q126", out / "numeric.json")
                ),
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
                upstream_signed=val,
                upstream_raw=val,
                protocol="test",
                prompt_sha=q,
                tools=1,
                parsed=True,
                truncated=False,
                calls=2,
                natural_stop=True,
                reached_cap=False,
                same_args_run=1,
                same_args_and_output_run=1,
                cycle_period=0,
                input_tokens=1,
                output_tokens=2,
            )
        )
    result = summarize("full", rows)
    require(
        len(rows) == 6 * len(SUBSET)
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

    from final_report import build

    args = (
        "https://github.com/Godel-Infinity-Machine/adapters",
        "2026-12-30",
        [],
        [],
        "fixture",
    )
    result["protocol"] = {"id": "fixture"}
    entry = build(result, *args)[0]
    require(
        len(entry["metrics"][0]["original_runs"]) == 3
        and "±" in entry["metrics"][0]["harbor"],
        "Invalid report schema",
    )
    disjoint = summarize(
        "full", [dict(t, primary=0 if t["side"] == "original" else 1) for t in rows]
    )
    for invalid in [disjoint, dict(result, stage="mock"), dict(result, trials=1)]:
        try:
            build(invalid, *args)
        except ValueError:
            continue
        raise AssertionError("Rejected run became a report")
    print(
        "PASS reporting gates: missing, duplicate, mixed and non-overlapping runs rejected."
    )


def check_long_array():
    q = "q073"
    reference = read(WORK / "harbor" / q / "solution/answer.json")
    require(len(reference) == 57, "Expected 57 values")
    ref = reference.copy()
    ref[ref.index(0)] = None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for raw, expected in [
            (json.dumps(ref).encode(), 1.0),
            (json.dumps(ref).replace("null", "NaN").encode(), 1.0),
            (b"", 0.0),
            (b"[]", 0.0),
            (json.dumps(ref[:-1]).encode(), 0.0),
            (b"7" * 65537, 0.0),
            (b"The value for A1d is 24980", 0.0),
        ]:
            d = Path(tempfile.mkdtemp(dir=root))
            reply, _digest = bridge.collect_file(
                lambda cmd, raw=raw: base64.b64encode(raw).decode(), q, d
            )
            upstream = evaluate(q, reply)
            require(
                score_file(q, d / "submission.bin") == expected == upstream["signed"],
                "Q073 regression",
            )
        require(
            parse(b"24,980", "q001") is None and parse(b"1.2e-5", "q001") == 1.2e-5,
            "Scalar input parsing",
        )
    print("PASS Q073 57-element vectors, missing data and invalid files.")


def validate():
    failures = []
    with tempfile.TemporaryDirectory() as d:
        for q in SUBSET:
            solution = WORK / "harbor" / q / "solution/answer.json"
            value = read(solution)
            require(
                parse(json.dumps(value).encode(), q) == value,
                "Cannot recover reference: " + q,
            )
            scores = evaluate(q, value)
            require(
                scores["signed"] == 1
                and verify(q, solution) == 1
                and verify(q, Path(d) / "absent") == 0,
                "Oracle/NOP verifier control failed: " + q,
            )
            if scores["original"] != 1:
                failures.append(q)
    require(
        failures == [f"q{i}" for i in range(126, 131) if f"q{i}" in SUBSET],
        "Unexpected signed control difference",
    )
    check_long_array()
    check_stats()
    no_calls()
    print(
        f"PASS offline: {len(SUBSET)} reference and no-answer pairs. Legacy parser exceptions {failures}. Mock file routing, SEM and MSE OK."
    )
