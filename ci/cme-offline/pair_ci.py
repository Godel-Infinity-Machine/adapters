"""One of two isolated paired diagnostics. No formal runs, branch updates or pull request actions."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import bridge
import data
import faults
import run
from data import BASE, WORK, require, hashed, read, save, prompt, sha, fingerprint
from paper_transport import RECENT, TARGETS, TOKENS
from wording import VARIANT

ROOT = BASE / "private-local"
SIDES = ("original", "harbor")
QUESTION = os.environ.get("CME_PRIVATE_PROBE", "")
PINS = {
    "q001": "0992d5104424e2db043b1269403f9ff4b29799bf4926f6a346384623190b0488",
    "q037": "41ddb2e2118096169db67d91f934a6e81690fc2c086ea7a6fe9c0697de79fd3a",
}
EXPECTED = PINS.get(QUESTION)


def local_key():
    require(
        os.environ.get("GITHUB_REPOSITORY") == "Godel-Infinity-Machine/adapters"
        and os.environ.get("GITHUB_REF") == "refs/heads/cme-spectrumbench-qwen-q1-q37"
        and os.environ.get("GITHUB_EVENT_NAME") == "push"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
        and QUESTION in PINS
        and os.environ.get("CME_PRIVATE_PROBE") == QUESTION
        and bridge.LIMIT == 20
        and VARIANT == "clarified",
        "Unexpected diagnostic context",
    )
    p = Path(os.environ["CME_KEY_FILE"])
    require(
        p.is_file()
        and not p.is_symlink()
        and p.stat().st_uid == os.getuid()
        and p.stat().st_mode & 0o077 == 0
        and p.stat().st_size < 512
        and p.resolve().parent == Path(os.environ["RUNNER_TEMP"]).resolve()
        and not p.resolve().is_relative_to(BASE.parent),
        "Expected external key file",
    )
    key = p.read_text().strip()
    require(re.fullmatch(r"sk-[a-zA-Z0-9._-]{12,}", key), "Key format mismatch")
    return key


def preflight(key):
    with bridge.httpx.Client(
        trust_env=False, timeout=25, follow_redirects=False
    ) as http:
        response = http.get(
            TARGETS[RECENT] + "/models", headers={"Authorization": "Bearer " + key}
        )
        require(response.status_code == 200, "Catalog unavailable")
        require(
            any(
                isinstance(x, dict) and x.get("id") == RECENT
                for x in response.json()["data"]
            ),
            "Exact requested model not listed. No substitution.",
        )


def prepare():
    data.SUBSET = sorted(PINS)
    needed = {
        n for n in data.M["files"] if n.startswith("adapter/") or n.endswith(".py")
    }
    for q in data.SUBSET:
        item = data.M["questions"][q]
        needed.update([item["prompt"], item["solution"], *item["csv"]])
    data.M["files"] = {n: data.M["files"][n] for n in sorted(needed)}
    data.prepare()
    assert_inputs()
    # Pinned verifier references are used only on the host for this check.
    # Neither references nor diagnostics enter a task's Docker build context.
    for q in data.SUBSET:
        file = WORK / "harbor" / q / "solution" / "answer.json"
        value = data.parse(file.read_bytes(), q)
        require(
            value is not None
            and data.score_file(q, file) == 1
            and data.evaluate(q, value)["signed"] == 1,
            "Scoring regression",
        )
    print(
        "Input hashes verified, matching Docker contexts and independent scoring checked."
    )


def assert_inputs():
    require(bridge.LIMIT == 20 and VARIANT == "clarified", "Protocol mismatch")
    require(
        hashed(WORK / "harbor" / QUESTION / "instruction.md") == EXPECTED,
        "Wording mismatch",
    )
    require(
        prompt(QUESTION, "original") == prompt(QUESTION, "harbor"), "Prompt mismatch"
    )
    require(
        fingerprint(WORK / "original" / QUESTION)
        == fingerprint(WORK / "harbor" / QUESTION / "environment"),
        "Docker contexts differ",
    )


def pair():
    assert_inputs()
    require(not ROOT.exists(), "Existing diagnostic. Refusing replay.")
    preflight(local_key())
    ROOT.mkdir(mode=0o700)
    meta = dict(
        question=QUESTION,
        source=data.REV,
        base=data.PR,
        commit=os.environ["GITHUB_SHA"],
        run_id=os.environ["GITHUB_RUN_ID"],
        adapter_instruction=EXPECTED,
        wording=VARIANT,
        prompt_sha=sha(prompt(QUESTION, "original").encode()),
        environment=fingerprint(WORK / "original" / QUESTION),
        model=RECENT,
        endpoint=TARGETS[RECENT],
        max_calls_per_side=bridge.LIMIT,
        max_tokens=TOKENS,
        agent="qwen-agent==0.0.34",
        parser="default text tools",
        formal=False,
    )
    save(ROOT / "protocol.json", meta)
    status = 0
    for side in SIDES:
        cfg = dict(
            q=QUESTION,
            side=side,
            repeat=1,
            stage="qwen-diagnostic",
            wording=VARIANT,
            url=TARGETS[RECENT],
            model=RECENT,
            protocol=hashed(ROOT / "protocol.json"),
        )
        d = ROOT / f"{QUESTION}-{side}"
        try:
            run.trial(cfg, d)
        except Exception as exc:
            faults.record(d, "runner", exc)
            status = 2
    return status


def seal():
    from private_record import redact
    import gzip

    result = {"protocol": read(ROOT / "protocol.json")}
    for side in SIDES:
        d = ROOT / f"{QUESTION}-{side}"
        if not d.is_dir():
            continue
        entry = {}
        result[side] = entry
        for f in sorted(d.glob("*.json")):
            if f.is_symlink() or not f.is_file():
                continue
            if f.name in (
                "config.json",
                "usage.json",
                "tools.json",
                "answer.json",
                "row.json",
                "pause.json",
                "fault.json",
                "http.json",
            ) or re.fullmatch(r"turn-[0-9]{2}\.json", f.name):
                entry[f.stem] = read(f)
        traces = {}
        for f in list(d.glob("traceback-*.txt")) + list(
            d.glob("jobs/job/*/exception.txt")
        ):
            if f.is_file() and not f.is_symlink():
                traces[str(f.relative_to(d))] = f.read_text(errors="replace")
        for f in d.glob("jobs/job/*/result.json"):
            if f.is_file() and not f.is_symlink():
                err = read(f).get("exception_info")
                if err:
                    traces[str(f.relative_to(d))] = err
        entry["tracebacks"] = traces
    for file in ("runner-failure.txt", "trial.stderr", "trial.stdout"):
        f = ROOT / file
        if f.is_file() and file == "runner-failure.txt":
            result["runner_failure"] = f.read_text(errors="replace")
    payload = redact(json.dumps(result, ensure_ascii=False, allow_nan=False))
    json.loads(payload)
    subprocess.run(
        [
            "openssl",
            "cms",
            "-encrypt",
            "-binary",
            "-aes256",
            "-outform",
            "DER",
            "-out",
            "diagnostics.cms",
            "diagnostic-archive.crt",
        ],
        input=gzip.compress(payload.encode()),
        check=True,
    )


if __name__ == "__main__":
    import traceback
    from private_record import redact

    os.umask(0o077)
    require(QUESTION in PINS, "Unexpected task")
    if sys.argv[1:] == ["prepare"]:
        prepare()
    elif sys.argv[1:] == ["pair"]:
        try:
            code = pair()
        except BaseException:
            ROOT.mkdir(mode=0o700, exist_ok=True)
            (ROOT / "runner-failure.txt").write_text(redact(traceback.format_exc()))
            if not (ROOT / "protocol.json").exists():
                save(
                    ROOT / "protocol.json", dict(question=QUESTION, setup_failure=True)
                )
            code = 3
        finally:
            if (ROOT / "protocol.json").is_file():
                seal()
        sys.exit(code)
    elif sys.argv[1:] == ["seal"]:
        seal()
    else:
        sys.exit(2)
