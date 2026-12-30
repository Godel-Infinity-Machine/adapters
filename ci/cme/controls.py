"""Docker-only controls on the exact CME-SpectrumBench PR revision. No model calls."""

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REVISION = "1244f5d8665805c826028721a46f77839e38a452"
ALL = [f"q{i:03d}" for i in range(1, 191)]
SPLITS = {"smoke": ["q001", "q012", "q037", "q126", "q190"]}
SPLITS.update({f"part-{i}": ALL[i::4] for i in range(4)})
REWARDS = {"oracle": 1.0, "nop": 0.0}
ADAPTER = Path("src/cme-spectrumbench")
OUT = Path("receipts")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def execute(*args):
    print("+", *args, flush=True)
    subprocess.run(args, check=True)


def digest(tasks, ids):
    """Hash generated paths and bytes, ignoring timestamps and ownership."""
    h = hashlib.sha256()
    for q in ids:
        for path in sorted((tasks / q).rglob("*")):
            if path.is_file():
                h.update(path.relative_to(tasks).as_posix().encode() + b"\0")
                h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_run(folder, agent, ids):
    summary = read(folder / "result.json")
    stats = summary["stats"]
    require(
        summary["n_total_trials"] == stats["n_completed_trials"] == len(ids),
        f"{agent}: incomplete job",
    )
    for key in (
        "n_errored_trials",
        "n_cancelled_trials",
        "n_retries",
        "n_running_trials",
        "n_pending_trials",
    ):
        require(stats[key] == 0, f"{agent}: {key}={stats[key]}")
    observed = {}
    for path in sorted(folder.glob("*/result.json")):
        trial = read(path)
        config = trial["config"]
        env = config["environment"]
        require(
            env["type"] == "docker" and not env.get("import_path"),
            f"{path}: expected Docker",
        )
        require(
            config["agent"]["name"] == agent and not config["agent"].get("import_path"),
            f"{path}: wrong agent",
        )
        require(not trial.get("exception_info"), f"{path}: trial exception")
        q = trial["task_name"].removeprefix("cme-spectrumbench/")
        require(
            trial["task_name"] == f"cme-spectrumbench/{q}"
            and q in ids
            and q not in observed,
            f"{path}: wrong or duplicate task",
        )
        score = float((path.parent / "verifier/reward.txt").read_text())
        require(
            score == trial["verifier_result"]["rewards"]["reward"] == REWARDS[agent],
            f"{path}: reward mismatch",
        )
        require(bool(trial["task_checksum"]), f"{path}: missing checksum")
        observed[q] = {
            "reward": score,
            "checksum": trial["task_checksum"],
            "trial": trial["trial_name"],
        }
    require(set(observed) == set(ids), f"{agent}: missing {set(ids) - set(observed)}")
    return observed


def review_checks(tasks):
    """Separate Q1 checks, never included in control scores. No model inference."""
    for case in ("codex", "claude-code", "malformed", "broken-reference"):
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "q001"
            shutil.copytree(tasks / "q001", task)
            install = case in ("codex", "claude-code")
            if case == "broken-reference":
                (task / "tests/reference.json").write_text("{")
            if case == "malformed":
                (task / "solution/answer.json").write_text("bad")
            name = "check-" + case
            cmd = [
                "harbor",
                "run",
                "--env",
                "docker",
                "--path",
                str(task),
                "--agent",
                case if install else "oracle",
                "--max-retries",
                "0",
                "--delete",
                "--quiet",
                "--jobs-dir",
                str(OUT),
                "--job-name",
                name,
            ]
            if install:
                cmd.append("--install-only")
            print("+", *cmd, flush=True)
            result = subprocess.run(cmd, check=False)
            (trial,) = list((OUT / name).glob("*/result.json"))
            data = read(trial)
            error = (data.get("exception_info") or {}).get("exception_type")
            require(data["config"]["environment"]["type"] == "docker", case)
            if case == "broken-reference":
                require(error == "RewardFileNotFoundError", f"{case}: {error}")
                require(not data.get("verifier_result"), case)
                require(not list((trial.parent / "verifier").glob("reward.*")), case)
                print("Broken reference surfaced as RewardFileNotFoundError; no reward")
            else:
                require(result.returncode == 0 and error is None, f"{case}: {error}")
                if install:
                    require(
                        data["config"]["install_only"]
                        and not data.get("verifier_result"),
                        case,
                    )
                    print(f"Q1 {case} install-only passed")
                else:
                    require(data["verifier_result"]["rewards"]["reward"] == 0, case)
                    print("Malformed submission scored zero without an error")


def run(group):
    ids = SPLITS[group]
    tasks = Path("datasets/cme-spectrumbench").resolve()
    OUT.mkdir(exist_ok=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(sha == REVISION, "Adapter checkout differs from PR #151")
    require(not tasks.exists(), "Use a fresh checkout, refusing to mix datasets")
    print(f"PR #151 {sha} / {group} / {len(ids)} tasks", flush=True)
    execute(
        "uv",
        "run",
        "--project",
        str(ADAPTER),
        "--frozen",
        "cme-spectrumbench",
        "--output-dir",
        str(tasks),
        "--task-ids",
        *ids,
    )
    require(
        sorted(p.name for p in tasks.iterdir()) == ids, "Unexpected generated task IDs"
    )
    for q in ids:
        spec = tomllib.loads((tasks / q / "task.toml").read_text())
        require(spec["task"]["name"] == f"cme-spectrumbench/{q}", f"{q}: task name")
        require(spec["verifier"]["environment_mode"] == "separate", f"{q}: verifier")
        require(spec["artifacts"] == ["/workspace/answer.json"], f"{q}: artifacts")
        require(spec["environment"]["network_mode"] == "public", f"{q}: setup network")
        for phase in ("agent", "verifier"):
            require(
                spec[phase]["network_mode"] == "no-network", f"{q}: {phase} network"
            )
    print(f"Task policy verified on {len(ids)} tasks", flush=True)
    task_digest = digest(tasks, ids)
    expected = read(Path(__file__).with_name("digests.json"))[group]
    require(
        task_digest == expected, "Generated inputs differ from the audited task files"
    )
    print(f"Verified {len(ids)} generated tasks, SHA-256 {task_digest}", flush=True)
    receipts = {
        "revision": sha,
        "group": group,
        "digest": task_digest,
        "backend": "docker",
    }
    for agent in REWARDS:
        execute(
            "harbor",
            "run",
            "--path",
            str(tasks),
            "--agent",
            agent,
            "--env",
            "docker",
            "--n-concurrent",
            "4",
            "--max-retries",
            "0",
            "--delete",
            "--quiet",
            "--jobs-dir",
            str(OUT),
            "--job-name",
            agent,
        )
        receipts[agent] = verify_run(OUT / agent, agent, ids)
    for q in ids:
        require(
            receipts["oracle"][q]["checksum"] == receipts["nop"][q]["checksum"],
            f"{q}: mismatched task",
        )
    if group == "smoke":
        review_checks(tasks)
    (OUT / "verified.json").write_text(json.dumps(receipts, indent=2) + "\n")
    print(
        f"{group}: Docker Oracle {len(ids)}/{len(ids)} full reward, NOP {len(ids)}/{len(ids)} zero, no errors."
    )


def summarize(directory):
    rows = []
    seen = set()
    digests = read(Path(__file__).with_name("digests.json"))
    for group, ids in SPLITS.items():
        if group == "smoke":
            continue  # small preflight is intentionally not counted in the 190
        root = directory / f"cme-{group}"
        report = read(root / "verified.json")
        require(
            report["group"] == group and report["revision"] == REVISION,
            "Wrong shard or version",
        )
        require(
            report["backend"] == "docker" and report["digest"] == digests[group],
            "Wrong data or backend",
        )
        for agent in REWARDS:
            require(
                report[agent] == verify_run(root / agent, agent, ids),
                "Trial records do not match",
            )
        for q in ids:
            require(q not in seen, "Repeated task")
            seen.add(q)
            a, b = report["oracle"][q], report["nop"][q]
            require(a["checksum"] == b["checksum"], f"{q}: task changed")
            rows.append(
                [
                    q,
                    group,
                    a["reward"],
                    b["reward"],
                    a["checksum"],
                    a["trial"],
                    b["trial"],
                ]
            )
    require(seen == set(ALL), "Missing tasks")
    target = Path("summary")
    target.mkdir(exist_ok=True)
    with (target / "trials.csv").open("w", newline="") as file:
        w = csv.writer(file)
        w.writerow(
            [
                "task",
                "shard",
                "oracle_reward",
                "nop_reward",
                "checksum",
                "oracle_trial",
                "nop_trial",
            ]
        )
        w.writerows(sorted(rows))
    lines = [
        "## CME-SpectrumBench · PR #151 · Docker",
        "",
        f"Adapter `{REVISION}` · Harbor 0.31.0 · Ubuntu 24.04",
        "",
        "| Agent | Trials | Mean reward | Errors | Retries |",
        "|---|---:|---:|---:|---:|",
    ]
    for col, agent in enumerate(REWARDS, start=2):
        mean = sum(r[col] for r in rows) / len(rows)
        lines.append(f"| {agent} | {len(rows)} | {mean:.3f} | 0 | 0 |")
    lines.append(
        "\nAll task IDs and checksums matched across both controls. Smoke tests excluded.\n"
    )
    text = "\n".join(lines)
    print(text)
    (target / "results.md").write_text(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as f:
            f.write(text)


if __name__ == "__main__":
    if sys.argv[1] == "summary":
        summarize(Path(sys.argv[2]))
    else:
        run(sys.argv[1])
