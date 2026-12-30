"""Matched original and Harbor runs using the agent-written file on each side. No upload or PR modification."""

import argparse
import fcntl
import importlib.metadata
import json
import math
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import bridge
import private_record
import httpx2
from wording import SUFFIX, VARIANT
from data import (
    BASE,
    PR,
    REV,
    SCOPE,
    SMOKE,
    SUBSET,
    WORK,
    evaluate,
    fingerprint,
    hashed,
    parse,
    prepare,
    prompt,
    read,
    require,
    save,
    score_file,
    sha,
    shape,
)
from report import export, schedule

OUT = BASE / ("results-" + SCOPE + SUFFIX)


def binding():
    p = OUT / "binding.json"
    preference = os.getenv("CME_HOST", "auto")
    if p.exists():
        host = read(p)["host"]
        require(
            preference in ("auto", host),
            "Cannot switch endpoint inside this experiment",
        )
        return host
    for host in list(bridge.HOSTS) if preference == "auto" else [preference]:
        try:
            # No Authorization header. An auth challenge also confirms an HTTPS route.
            with httpx2.Client(
                trust_env=False, timeout=8, follow_redirects=False
            ) as client:
                response = client.get(bridge.HOSTS[host] + "/models")
            if (
                response.status_code in (200, 401, 403)
                and "json" in response.headers.get("content-type", "").lower()
            ):
                save(p, dict(host=host))
                return host
        except httpx2.HTTPError:
            pass
    raise RuntimeError(
        "No usable TLS route to either authorized endpoint. No key sent."
    )


def protocol():
    files = [
        "run.py",
        "report.py",
        "bridge.py",
        "wording.py",
        "faults.py",
        "data.py",
        "kernel.py",
        "sources.json",
        "layer.txt",
        "requirements.txt",
        "host.lock",
        "kernel.lock",
        "checks.py",
        "trace_audit.py",
    ]
    meta = dict(
        model=bridge.MODEL,
        url=bridge.URL,
        adapter_commit=PR,
        upstream_revision=REV,
        temperature=None,
        thinking_requested="enabled",
        reasoning_effort="high",
        replay_policy="In-memory only for this trial, by assistant turn and tool IDs. No private text in traces or logs.",
        max_tokens=8192,
        max_calls=bridge.LIMIT,
        forced_final_turn=False,
        session_feedback="Both sides show remaining turns, file presence, repeated outputs, and a save reminder after four turns without a file. No grade or reference is available.",
        transport="nonstreaming chat completions, single-message adaptation to Qwen-Agent",
        system_prompt=bridge.SYSTEM_PROMPT,
        empty_response_policy="Pause without a score. Never resend unchanged history.",
        pilot_pause="feedback mismatch or three identical cycles of Python inputs, observations and submission fingerprints; no formal early stopping",
        tool_chars_head_tail=[2048, 2048],
        trial_timeout_s=900,
        full=SUBSET,
        smoke=SMOKE,
        agent="Qwen-Agent Assistant, native tool calls, persistent Jupyter inside Docker",
        harness="pinned upstream CSV prompts and scorer replay vs Harbor CLI, same answer.json submission on both sides, no DB or OpenRouter",
        files={f: hashed(BASE / f) for f in files},
        wording=VARIANT,
        tasks_sha=fingerprint(WORK / "harbor"),
        versions={
            n: importlib.metadata.version(n)
            for n in ["harbor", "openai", "httpx2", "qwen-agent", "scipy", "numpy"]
        },
    )
    meta["id"] = sha(json.dumps(meta, sort_keys=True).encode())
    return meta


def command(args, folder, timeout=900, env=None):
    with (folder / "console.log").open("a") as log:
        job = subprocess.run(
            args, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, env=env
        )
    require(
        job.returncode == 0,
        "Execution failed. Check local " + str(folder / "console.log"),
    )


def original(cfg, folder):
    name = "cme-" + uuid.uuid4().hex[:12]
    root = WORK / "original" / cfg["q"]
    tag = "cme-pilot:" + fingerprint(root)[:20]
    command(["docker", "build", "--quiet", "-t", tag, str(root)], folder, timeout=900)
    try:
        command(
            [
                "docker",
                "run",
                "--rm",
                "-d",
                "--network",
                "none",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "256",
                "--name",
                name,
                tag,
                "sleep",
                "infinity",
            ],
            folder,
            90,
        )
        prefix = [
            "docker",
            "exec",
            "--user",
            "10001",
            "--env",
            "HOME=/home/analyst",
            "--workdir",
            "/workspace",
            name,
        ]
        command(
            prefix
            + [
                "sh",
                "-c",
                'test -w /workspace && test -f /opt/cme/kernel.py && test "$(ls /sys/class/net)" = lo && test ! -e /var/run/docker.sock',
            ],
            folder,
            20,
        )

        def execute(cmd):
            r = subprocess.run(
                prefix + cmd, capture_output=True, text=True, timeout=120
            )
            require(
                r.returncode == 0, "Qwen execution failed in original Docker container"
            )
            return bridge.tool_reply(r.stdout)

        def timed_out(*unused):
            raise TimeoutError("Trial exceeded 900 seconds")

        old = signal.signal(signal.SIGALRM, timed_out)
        signal.alarm(900)
        try:
            bridge.infer(cfg, execute, folder)
        except BaseException as err:
            private_record.failure(folder, "Original Docker runner", err)
            raise
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=40)


def harbor(cfg, folder):
    env = {
        **os.environ,
        "PYTHONPATH": str(BASE),
        "CME_CONFIG": str(folder / "config.json"),
        "HARBOR_TELEMETRY": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    command(
        [
            str(Path(sys.executable).parent / "harbor"),
            "run",
            "--path",
            str(WORK / "harbor" / cfg["q"]),
            "--agent",
            "bridge:ParityAgent",
            "--env",
            "docker",
            "--n-concurrent",
            "1",
            "--max-retries",
            "0",
            "--delete",
            "--quiet",
            "--jobs-dir",
            str(folder / "jobs"),
            "--job-name",
            "job",
        ],
        folder,
        2000,
        env,
    )


def verify_job(folder, q, digest):
    job = folder / "jobs/job"
    run = read(job / "result.json")
    stats = run["stats"]
    require(
        run["n_total_trials"] == stats["n_completed_trials"] == 1
        and all(
            stats["n_" + k] == 0
            for k in (
                "errored_trials",
                "cancelled_trials",
                "pending_trials",
                "running_trials",
                "retries",
            )
        ),
        "Harbor trial incomplete or errored",
    )
    paths = list(job.glob("*/result.json"))
    require(len(paths) == 1, "Unexpected trial count")
    t = read(paths[0])
    env = t["config"]["environment"]
    require(
        env["type"] == "docker" and not env.get("import_path"), "Unexpected backend"
    )
    require(
        t["task_name"] == "cme-spectrumbench/" + q
        and not t.get("exception_info")
        and t["task_checksum"]
        and t["agent_info"]["name"] == "cme-qwen"
        and t["agent_info"]["version"] == "0.0.34",
        "Unexpected trial",
    )
    agent_file = paths[0].parent / "artifacts/workspace/answer.json"
    if agent_file.exists():
        with agent_file.open("rb") as f:
            actual_bytes = f.read(65537)
    else:
        actual_bytes = b""
    require(
        sha(actual_bytes) == digest,
        "Collected Harbor file differs from the submission receipt",
    )
    value = float((paths[0].parent / "verifier/reward.txt").read_text())
    require(
        value == t["verifier_result"]["rewards"]["reward"] and 0 <= value <= 1,
        "Invalid Harbor reward",
    )
    return value


def trial(cfg, folder):
    q, side = cfg["q"], cfg["side"]
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / "config.json"
    if path.exists():
        require(read(path) == cfg, "Incompatible experiment state")
    else:
        save(path, cfg)
    marker = folder / "pause.json"
    if marker.exists():
        raise bridge.PilotPaused(
            f"Unresolved smoke pause in {folder}. No automatic replay."
        )
    if not (folder / "answer.json").exists():
        if (folder / "usage.json").exists() or (folder / "jobs").exists():
            raise RuntimeError(
                "Unfinished trial, check local logs before spending again: "
                + str(folder)
            )
        try:
            (harbor if side == "harbor" else original)(cfg, folder)
        except (ValueError, bridge.PilotPaused):
            if not marker.exists():
                raise
        if marker.exists():
            raise bridge.PilotPaused(
                f"Pilot paused in {folder}. Inspect trace.json and usage.json."
            )
    receipt = read(folder / "answer.json")
    require(
        receipt["config"] == cfg
        and receipt["prompt_sha"] == sha(prompt(q, side).encode()),
        "Stale receipt",
    )
    answer = receipt["answer"]
    submission = folder / "submission.bin"
    raw = submission.read_bytes() if submission.is_file() else b""
    require(
        sha(raw) == receipt["submission_sha"] and parse(raw, q) == answer,
        "Answer file or receipt changed",
    )
    scores = evaluate(q, answer)
    port = score_file(q, submission)
    require(
        scores["signed"] is not None
        and math.isclose(port, scores["signed"], rel_tol=0, abs_tol=1e-12),
        "File score differs from upstream mathematical scorer",
    )
    actual = (
        verify_job(folder, q, receipt["submission_sha"]) if side == "harbor" else None
    )
    mat = scores["signed"]
    parsed = answer is not None and (
        len(answer) == shape(q) if isinstance(answer, list) else shape(q) == 1
    )
    usage = receipt["usage"]

    def tokens(k):
        return (
            sum(i[k] for i in usage) if all(i[k] is not None for i in usage) else None
        )

    row = dict(
        id=folder.name,
        stage=cfg["stage"],
        repeat=cfg["repeat"],
        q=q,
        side=side,
        protocol=cfg["protocol"],
        primary=port if side == "original" else actual,
        file_reward=port,
        submission_sha=receipt["submission_sha"],
        upstream_raw=scores["original"],
        upstream_signed=scores["signed"],
        harbor_verifier=actual,
        parsed=parsed,
        prompt_sha=receipt["prompt_sha"],
        tools=receipt["tools"],
        calls=len(usage),
        reached_cap=receipt["reached_cap"],
        natural_stop=receipt["natural_stop"],
        same_args_run=receipt["same_args_run"],
        same_args_and_output_run=receipt["same_args_and_output_run"],
        distinct_tool_inputs=receipt["distinct_tool_inputs"],
        cycle_period=receipt["cycle_period"],
        input_tokens=tokens("input_tokens"),
        output_tokens=tokens("output_tokens"),
        truncated=receipt["turn_limit"] or any(i["finish"] == "length" for i in usage),
        elapsed_s=receipt["elapsed_s"],
    )
    save(folder / "row.json", row)
    require(
        mat is not None,
        "Non-finite score for a numeric answer. Inspect this receipt before continuing.",
    )
    if side == "harbor":
        require(
            math.isclose(actual, port, rel_tol=0, abs_tol=1e-12),
            "Same answer scored differently. Inspect row.json.",
        )
    return row


def mock_cycle(meta):
    # Separate from the scored mock and from every measured trial.
    for side in ("original", "harbor"):
        cfg = dict(
            stage="mock",
            fixture="repeat",
            side=side,
            q="q126",
            repeat=1,
            protocol=meta["id"],
            url=bridge.URL,
            model=bridge.MODEL,
        )
        folder = OUT / "mock-cycle" / f"{time.time_ns()}-{side}"
        try:
            trial(cfg, folder)
        except bridge.PilotPaused:
            marker = read(folder / "pause.json")
            require(
                marker["cycle_period"] == 1
                and marker["request_count"] == len(read(folder / "usage.json")) == 3
                and len(read(folder / "trace.json")["tool_trace"]) == 3
                and not (folder / "answer.json").exists()
                and not (folder / "row.json").exists(),
                "Improper smoke pause",
            )
            print(
                f"PASS: {side} Docker repeat fixture paused after 3 calls, no fourth request, no score."
            )
        else:
            raise AssertionError("Repeating smoke fixture produced a score")


def batch(stage, meta):
    target = OUT / stage
    rows = []
    plan = list(schedule(stage))
    for idx, (r, q, side) in enumerate(plan, 1):
        if stage == "full" and r == 2 and len(rows) == 2 * len(SUBSET):
            require(
                all(
                    any(t["parsed"] for t in rows if t["side"] == which)
                    for which in ("original", "harbor")
                ),
                "First paired round lacks usable files on one side",
            )
            require(
                all(
                    any(t["natural_stop"] for t in rows if t["side"] == which)
                    for which in ("original", "harbor")
                ),
                "No natural stops on one side of round one. Retain all trials and investigate before scaling.",
            )
            if any(t["truncated"] for t in rows):
                print(
                    "Model token limits reached on some turns. Retaining all scores and truncation flags."
                )
        cfg = dict(
            stage=stage,
            repeat=r,
            q=q,
            side=side,
            protocol=meta["id"],
            url=bridge.URL,
            model=bridge.MODEL,
        )
        folder = target / f"r{r}-{q}-{side}"
        print(f"{stage} {idx}/{len(plan)} {folder.name}", flush=True)
        x = trial(cfg, folder)
        rows.append(x)
        print(
            "  reward",
            round(x["primary"], 6),
            "tools",
            x["tools"],
            "calls",
            x["calls"],
            flush=True,
        )
    result = export(target, rows, stage, meta)
    print(stage, result["primary"], "requests", result["requests"], flush=True)
    if stage == "mock":
        require(
            all(
                x["tools"] == 2
                and x["calls"] == 3
                and x["upstream_raw"] == 0
                and x["primary"] > 0
                for x in rows
            ),
            "Mock failed parser or tool checks",
        )
    if stage == "smoke":
        require(
            all(result["tool_trials"].values()),
            "One side never used Python. Inspect smoke logs.",
        )
        require(
            all(
                any(t["parsed"] for t in rows if t["side"] == side)
                for side in ("original", "harbor")
            ),
            "No usable files on one side of the smoke run",
        )
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["check", "mock"], default="check")
    ap.add_argument(
        "--confirmed-plan",
        action="store_true",
        help="Only after team and budget confirmation for the selected scope",
    )
    ap.add_argument(
        "--checked-smoke",
        action="store_true",
        help="Acknowledge reviewed model failures in smoke only. Infrastructure errors always stop.",
    )
    args = ap.parse_args()
    if args.stage in ("smoke", "all") and not args.confirmed_plan:
        ap.error(
            "Confirm the team-approved scope and budget before enabling live requests."
        )
    os.umask(0o077)
    os.chdir(BASE)
    OUT.mkdir(exist_ok=True)
    lock = (OUT / ".lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    prepare()
    from checks import validate

    validate()
    if args.stage == "check":
        return
    for cmd in (
        ["docker", "version"],
        ["docker", "compose", "version"],
        ["docker", "buildx", "version"],
    ):
        command(cmd, OUT, timeout=45)
    live = args.stage in ("smoke", "all")
    if live:
        bridge.set_host(binding())
        print("Locked provider:", bridge.URL, bridge.MODEL, flush=True)
    elif (OUT / "binding.json").exists():
        bridge.set_host(read(OUT / "binding.json")["host"])
    meta = protocol()
    if live:
        p = OUT / "protocol.json"
        if p.exists():
            require(read(p) == meta, "Protocol changed. Keep previous runs separate.")
        else:
            save(p, meta)
    # Always rerun free Docker tests before first paid work on a new endpoint or binary.
    mockdir = OUT / "mock"
    if mockdir.exists():
        mockdir.rename(OUT / ("mock-archive-" + str(time.time_ns())))
    batch("mock", meta)
    if not live:
        mock_cycle(meta)
        return
    bridge.load_key()
    smoke = batch("smoke", meta)
    if args.stage == "all":
        check_smoke(smoke, args.checked_smoke)
        batch("full", meta)
    print("Local results under", OUT)


def check_smoke(smoke, checked):
    require(
        not smoke["suspected_cycles"],
        "Suspected cycling in smoke. Inspect trace, do not promote this pilot.",
    )
    require(
        all(smoke["natural_stops"].values()),
        "No natural stop on at least one side. Inspect smoke traces before formal runs.",
    )
    if any(
        smoke[name]
        for name in (
            "truncated_trials",
            "invalid_submissions",
            "cap_hits",
            "repeated_calls",
        )
    ):
        require(
            checked,
            "Inspect smoke traces for repeated calls, invalid submissions and cap hits. "
            "Use --checked-smoke only after confirming model behavior and retaining every trial.",
        )


if __name__ == "__main__":
    main()
