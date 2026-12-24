"""Recheck the four unmodified GitHub Actions archives with Python 3.10+."""

import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
REVISION = "d1d0ab6f2097f58c1506f560b2c676a4060a1511"
SCORES = {"oracle": 1.0, "nop": 0.0}


def check(condition, label):
    if not condition:
        raise ValueError(label)


def inspect_job(z, name, ids, wanted):
    job = json.loads(z.read(f"{name}/result.json"))
    stats = job["stats"]
    check(job["n_total_trials"] == stats["n_completed_trials"] == len(ids), name)
    for k in (
        "n_errored_trials",
        "n_running_trials",
        "n_pending_trials",
        "n_cancelled_trials",
        "n_retries",
    ):
        check(stats[k] == 0, k)
    metrics = stats["evals"][f"{name}__cme-spectrumbench"]
    check(metrics["n_trials"] == len(ids) and metrics["n_errors"] == 0, name)
    check(metrics["metrics"][0]["mean"] == wanted, "job mean")
    rows = {}
    for path in sorted(z.namelist()):
        if not (
            path.startswith(name + "/")
            and path.endswith("/result.json")
            and path.count("/") == 2
        ):
            continue
        trial = json.loads(z.read(path))
        conf = trial["config"]
        env = conf["environment"]
        check(env["type"] == "docker" and not env.get("import_path"), path)
        check(
            conf["agent"]["name"] == name and not conf["agent"].get("import_path"), path
        )
        check(not trial.get("exception_info"), path)
        q = trial["task_name"].removeprefix("cme-spectrumbench/")
        check(
            q in ids
            and q not in rows
            and trial["task_name"] == f"cme-spectrumbench/{q}",
            path,
        )
        check(trial["trial_name"] == path.split("/")[1], path)
        reward = float(z.read(path.removesuffix("result.json") + "verifier/reward.txt"))
        check(reward == trial["verifier_result"]["rewards"]["reward"] == wanted, path)
        check(trial["task_checksum"], path)
        rows[q] = {
            "reward": reward,
            "checksum": trial["task_checksum"],
            "trial": trial["trial_name"],
        }
    check(set(rows) == ids, name)
    return rows


def main():
    records = json.loads((HERE / "archives.json").read_text())
    totals = {name: [] for name in SCORES}
    expected = {}
    print("CME-SpectrumBench   |   Harbor 0.31.0   |   Docker   |   PR #151")
    print(f"Adapter revision    {REVISION}")
    print(f"GitHub Actions      {records['run']}")
    print()
    for index in range(4):
        group = f"part-{index}"
        path = HERE / f"cme-{group}.zip"
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        check(records["files"][path.name]["digest"] == digest, path.name)
        ids = {f"q{i:03d}" for i in range(index + 1, 191, 4)}
        with ZipFile(path) as z:
            check(len(set(z.namelist())) == len(z.namelist()), path.name)
            receipt = json.loads(z.read("verified.json"))
            check(receipt["revision"] == REVISION and receipt["group"] == group, group)
            check(receipt["backend"] == "docker", group)
            for name, wanted in SCORES.items():
                rows = inspect_job(z, name, ids, wanted)
                check(rows == receipt[name], group)
                totals[name].extend(r["reward"] for r in rows.values())
            for q in ids:
                a, b = receipt["oracle"][q], receipt["nop"][q]
                check(a["checksum"] == b["checksum"] and q not in expected, q)
                expected[q] = [
                    q,
                    group,
                    str(a["reward"]),
                    str(b["reward"]),
                    a["checksum"],
                    a["trial"],
                    b["trial"],
                ]
            log = z.read("console.log").decode().splitlines()
            check(log[0] == REVISION and log[6] == "0.31.0", group)
            print(
                "  " + next(line for line in log if line.startswith(group + ": Docker"))
            )
    with (HERE / "trials.csv").open(newline="") as f:
        data = list(csv.reader(f))[1:]
    check(data == [expected[q] for q in sorted(expected)] and len(data) == 190, "CSV")
    print()
    print("  Agent      Trials     Mean reward     Errors     Retries")
    for agent, values in totals.items():
        print(
            f"  {agent:<8} {len(values):>7} {sum(values) / len(values):>15.3f} {0:>10} {0:>11}"
        )
    print()
    print("PASS   190 paired task checksums, 380 trial results and verifier rewards.")
    print("       All four archive SHA-256 digests match. Preflight excluded.")


if __name__ == "__main__":
    main()
