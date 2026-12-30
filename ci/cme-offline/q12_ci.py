"""One isolated Q12 pair. No formal runs, branch updates or pull request actions."""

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
QUESTION = "q012"
EXPECTED = "5d0d4d58e25d35e14bb454e4a69adf8159e8d5c8556091b6137709f57efe17bf"


def local_key():
    require(
        os.environ.get("GITHUB_REPOSITORY") == "Godel-Infinity-Machine/adapters"
        and os.environ.get("GITHUB_REF") == "refs/heads/cme-spectrumbench-qwen-q012"
        and os.environ.get("GITHUB_EVENT_NAME") == "push"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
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
    # Q001 provides the shared verifier module and Q126 checks the signed parser.
    data.SUBSET = ["q001", "q012", "q126"]
    needed = {
        n
        for n in data.M["files"]
        if n.startswith(("adapter/", "client/Spectra/B1_r100_n10_"))
        or n.endswith(".py")
    }
    for q in data.SUBSET:
        item = data.M["questions"][q]
        needed.update([item["prompt"], item["solution"], *item["csv"]])
    data.M["files"] = {n: data.M["files"][n] for n in sorted(needed)}
    data.prepare()
    assert_inputs()
    import checks

    checks.no_calls()
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "answer.json"
        p.write_text("1.25")
        result = data.evaluate(QUESTION, 1.25)
        require(
            abs(data.score_file(QUESTION, p) - result["signed"]) <= 1e-12,
            "Scoring differs",
        )
    print("Validated pinned Q12 and independent submission paths. Zero live requests.")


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
        d = ROOT / f"q012-{side}"
        print("Starting one Docker trial on", side, flush=True)
        try:
            row = run.trial(cfg, d)
        except bridge.PilotPaused:
            print("Paused", side, "without retry or score", flush=True)
            return 2
        except Exception as exc:
            if not (d / "pause.json").exists():
                faults.record(d, "runner", exc)
            print("Stopped", side, "without retry", flush=True)
            return 3
        print(
            "Recorded",
            side,
            "calls",
            row["calls"],
            "tools",
            row["tools"],
            "valid",
            row["parsed"],
            "natural",
            row["natural_stop"],
            flush=True,
        )
    print("Completed two scored diagnostic trials. No formal run.", flush=True)
    return 0


def seal():
    # No credentials, free text, prompts, stdout, raw model replies or reasoning.
    out = {"protocol": read(ROOT / "protocol.json")}
    for side in SIDES:
        d = ROOT / f"q012-{side}"
        if not d.is_dir():
            continue
        out[side] = {}
        for name in ("usage", "tools", "fault", "http", "pause", "row"):
            p = d / (name + ".json")
            if p.is_file() and not p.is_symlink():
                out[side][name] = read(p)
        if (d / "answer.json").is_file():
            value = read(d / "answer.json")["answer"]
            require(
                value is None or type(value) in (int, float), "Unexpected answer type"
            )
            out[side]["submission"] = value
    blob = json.dumps(out, allow_nan=False).encode()
    require(len(blob) < 200000 and b"sk-" not in blob, "Unexpected content")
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
            "q12-results.cms",
            "q12-public.crt",
        ],
        input=blob,
        check=True,
    )


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["prepare"]:
        prepare()
    elif sys.argv[1:] == ["pair"]:
        sys.exit(pair())
    elif sys.argv[1:] == ["seal"]:
        seal()
    else:
        sys.exit(2)
