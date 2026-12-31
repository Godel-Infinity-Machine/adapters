"""Frozen one-round plan. No model calls, credentials or individual scores in gate files."""
import hashlib
import json
import math
import os
from pathlib import Path
import sys

BRANCH = "cme-round1-flash-1800-dec31"
MESSAGE = "Start CME round one once with 15 pilot pairs and 175 conditional pairs"
CORE = (1, 12, 37, 126, 190)
FIRST = (126, 1, 12, 37, 190, 73, 120, 25, 33, 44, 56, 87, 109, 137, 163)
PILOT = tuple(f"q{i:03d}" for i in FIRST)
REST = tuple(f"q{i:03d}" for i in range(1, 191) if i not in FIRST)
ALL = PILOT + REST
SIDES = ("original", "harbor")
CUTS = (900, 1200, 1500, 1800)
ROOT = Path(__file__).resolve().parent
STAGES = {"pilot": PILOT, "rest": REST}
PROFILE = "6054eec690b99d1580f9920694435b8b0ad13a665da064173a8dea03f428dba3"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def plan():
    require(len(PILOT) == 15 and len(REST) == 175 and len(set(ALL)) == 190, "Bad partition")
    require(set(CORE) <= set(FIRST) and len(set(CORE)) == 5, "Core panel")
    require(sorted(ALL) == [f"q{i:03d}" for i in range(1, 191)], "Bad question list")
    return STAGES


def order(q):
    return SIDES if ALL.index(q) % 2 == 0 else SIDES[::-1]


def invocation(q, side):
    require(os.environ["GITHUB_REPOSITORY"] == "Godel-Infinity-Machine/adapters"
            and os.environ["GITHUB_REF"] == "refs/heads/" + BRANCH
            and os.environ["GITHUB_EVENT_NAME"] == "push"
            and os.environ["GITHUB_RUN_ATTEMPT"] == "1", "Not the single authorized push")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    require(event["head_commit"]["message"] == MESSAGE and event["after"] == os.environ["GITHUB_SHA"],
            "Unexpected trigger")
    stage = os.environ["CME_BATCH"]
    require(q == os.environ["CME_QUESTION"] and q in plan()[stage] and side in SIDES,
            "Question outside authorized batch")
    require(stage == "pilot" or os.environ.get("CME_RELEASE") == "yes", "Pilot did not pass")


def timeout(row):
    error = row.get("error", "").strip().splitlines()
    end = "RuntimeError: Harbor error: AgentTimeoutError" if row["side"] == "harbor" else "TimeoutError"
    return bool(row.get("state") == "unscored" and error and error[-1] == end
                and row["clock"].get("elapsed_s", 0) >= 1800 and not row["clock"].get("returned"))


def checkpoints(row):
    clock = row["clock"]
    elapsed = clock.get("elapsed_s")
    samples = clock.get("samples", [])
    result = {}
    for t in CUTS:
        # Keep actual sampling timestamps, never credit a late file retroactively.
        before = max((s for s in samples if s["s"] <= t), key=lambda s: s["s"], default=None)
        after = min((s for s in samples if s["s"] > t), key=lambda s: s["s"], default=None)
        if row["state"] == "finished" and elapsed is not None and elapsed <= t:
            state = "valid" if row["valid"] else "invalid" if row["exists"] else "missing"
            result[str(t)] = dict(source="finished", s=elapsed, status=state)
        else:
            result[str(t)] = dict(source="observed", before=before, after=after,
                                   status=before["status"] if before else "unknown")
    return result


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def certify(record):
    """Reject provider, infrastructure, scorer, timing and provenance failures."""
    q = record["question"]
    require(q in ALL and record["mode"] == "pair" and len(record["rows"]) == 1, "Wrong scope")
    row = record["rows"][0]
    side = row["side"]
    require(side in SIDES and record["slot"] == f"{q}-{side}", "Wrong slot")
    require(record["timeout_sec"] == 1800 and record["catalog_sha"] == PROFILE
            and record["model"] == "deepseek-flash" and record["codex"] == "0.177.4"
            and record["runtime"] == "974b8743b00bfc78c0d733748bd516eb9d56d9de", "Configuration drift")
    calls = row["calls"]
    require(calls and all(c.get("attempted") and c.get("http") == 200 and
            c.get("status") == "completed" and c.get("model") == "deepseek-flash"
            and c.get("usage") and c.get("effort") == "high" and c["max_output_provided_by_cli"] is None
            and c.get("incoming_body_sha") and c["incoming_body_sha"] == c.get("outgoing_body_sha")
            and not any(c.get(k) for k in ("error", "api_error", "response_error", "observer_error"))
            for c in calls), "API, rate limit, transport or request error")
    require(set(row["wire"]) == {"model", "instructions", "tools", "reasoning", "user", "developer"},
            "Missing request metadata")
    clock = row["clock"]
    require(clock["limit_s"] == 1800 and clock["elapsed_s"] > 0 and clock["samples"], "Clock unavailable")
    done = row["state"] == "finished"
    if done:
        require(row["natural"] and clock["returned"] and not row.get("error"), "Unclean finish")
        value = row["reward"]
        require(math.isfinite(value) and 0 <= value <= 1 and
                math.isclose(row["upstream_signed"], value, rel_tol=0, abs_tol=1e-12),
                "Upstream disagreement")
        if side == "harbor":
            require(math.isclose(row["verifier"], value, rel_tol=0, abs_tol=1e-12), "Verifier error")
        require(not row["valid"] or (row["exists"] and row["answer_sha"]), "Artifact error")
    else:
        require(timeout(row) and row["reward"] is None, "Unclassified trial failure")
    marks = checkpoints(row)
    for key, mark in marks.items():
        if mark["source"] == "observed":
            require(mark["status"] != "unavailable" and mark["before"] and
                    int(key) - mark["before"]["s"] < 7, "Missing time observation")
    return dict(slot=record["slot"], match=digest([record["inputs"], row["wire"]]),
                ok=True, submitted=bool(done and row["valid"] and clock["elapsed_s"] <= 1800),
                timed_out=not done, checkpoints=4)


def validate(rows, questions):
    expected = {f"{q}-{side}" for q in questions for side in SIDES}
    slots = {r["slot"]: r for r in rows}
    require(len(rows) == len(expected) and set(slots) == expected, "Missing or repeated slot")
    for q in questions:
        a, b = (slots[f"{q}-{s}"] for s in SIDES)
        require(a["match"] and a["match"] == b["match"], "Inconsistent paired configuration")
        for item in (a, b):
            require(item["ok"] is True and item["checkpoints"] == 4
                    and type(item["submitted"]) is bool and type(item["timed_out"]) is bool
                    and not (item["submitted"] and item["timed_out"]), "Invalid checks")
    return sum(slots[f"q{n:03d}-{s}"]["submitted"] for n in CORE for s in SIDES)


def pair_receipt(q):
    rows = [json.loads((ROOT / "private" / side / "verified.json").read_text()) for side in SIDES]
    require({r["slot"] for r in rows} == {f"{q}-{side}" for side in SIDES}, "Pair incomplete")
    require(rows[0]["match"] == rows[1]["match"], "Pair mismatched")
    for side in SIDES:
        require((ROOT / "sealed" / f"{q}-{side}.cms").stat().st_size > 0, "No trace")
    out = ROOT / "checks"
    out.mkdir(exist_ok=True)
    report = dict(commit=os.environ["GITHUB_SHA"], run=os.environ["GITHUB_RUN_ID"], question=q, rows=rows)
    (out / (q + ".json")).write_text(json.dumps(report))


def gate(folder, final=False):
    questions = ALL if final else PILOT
    rows = []
    paths = sorted(Path(folder).rglob("q*.json"))
    require(len(paths) == len(questions), "Incomplete receipt set")
    for path in paths:
        report = json.loads(path.read_text())
        q = report["question"]
        require(report["commit"] == os.environ["GITHUB_SHA"] and report["run"] == os.environ["GITHUB_RUN_ID"]
                and path.stem == q and q in questions and len(report["rows"]) == 2
                and {r["slot"] for r in report["rows"]} == {f"{q}-{s}" for s in SIDES}, "Wrong receipt")
        rows.extend(report["rows"])
    n = validate(rows, questions)
    print(f"Round 1: {len(rows)} trials, {sum(r['submitted'] for r in rows)} on-time valid files, "
          f"{sum(r['timed_out'] for r in rows)} timeouts, core {n}/10. "
          "Transport, pairing, timing and scorer checks passed.")
    require(n >= 9, "Core threshold not reached. Stop.")
    return n


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "plan":
        for batch, questions in plan().items():
            print(f"{batch}={json.dumps(questions, separators=(',', ':'))}")
    elif cmd == "sides":
        print(*order(sys.argv[2]))
    elif cmd == "receipt":
        pair_receipt(sys.argv[2])
    elif cmd in ("gate", "finish"):
        gate(sys.argv[2], final=cmd == "finish")
    else:
        raise SystemExit("No such offline operation")
