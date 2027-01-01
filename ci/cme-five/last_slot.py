"""One Original trial for Q91, following the unscored upstream interruption."""
import json
import os
import sys
from pathlib import Path

import resume
import round_one as r

BRANCH = "cme-round1-q091-53038708047"
MESSAGE = "Complete only Q91 Original in CME round one after 53038708047"
PARENT = "6aff82d53172d5bc594ba26f6f54470e8f81aab6"
SOURCE = "53038708047"
PRIOR_HASH = "0659c7c819faa7672c50d349d609cd49003a461b2c06d467d55ca237e22e79c1"
TARGET = "q091-original"
MATCH = "d018c2e4be81cad7cb74d18d85724508fe089eb302949d9cd0c913a1ed4357b8"


def invocation(q, side):
    env = os.environ
    r.require((q, side) == ("q091", "original") and env["CME_SLOT"] == TARGET
              and env["CME_QUESTION"] == q and env["CME_LIMIT"] == "1800"
              and env["CME_RELEASE"] == PRIOR_HASH, "Not the one released slot")
    r.require(env["GITHUB_REPOSITORY"] == "Godel-Infinity-Machine/adapters"
              and env["GITHUB_REF"] == "refs/heads/" + BRANCH
              and env["GITHUB_RUN_ATTEMPT"] == "1" and env["GITHUB_EVENT_NAME"] == "push",
              "Wrong repository, branch, event or attempt")
    event = resume.read(Path(env["GITHUB_EVENT_PATH"]))
    r.require(event["before"] == PARENT and event["after"] == env["GITHUB_SHA"]
              and event["head_commit"]["message"] == MESSAGE, "Unexpected push")


def frozen(rows):
    rows = sorted(rows, key=lambda a: a["slot"])
    r.require(len(rows) == 379 and r.digest(rows) == PRIOR_HASH
              and {a["slot"] for a in rows} == resume.slots(r.ALL) - {TARGET},
              "Expected the audited 379 unique slots")
    return rows


def collect(folder):
    prior, = folder.rglob("history.json")
    saved = resume.read(prior)
    r.require(saved["sources"] == [resume.PRIOR_RUN, resume.SECOND_RUN]
              and saved["archives"] == resume.ARCHIVES, "Earlier runs changed")
    rows = resume.history(saved["rows"])
    seen, cuts = set(), []
    for file in folder.rglob("q*.json"):
        item = resume.read(file)
        q = item["question"]
        r.require(q == file.stem and q not in seen and item["run"] == SOURCE
                  and item["commit"] == PARENT, "Invalid third run receipt")
        resume.validate_attempt(q, item["rows"], item["interruptions"])
        seen.add(q)
        rows.extend(item["rows"])
        cuts.extend(item["interruptions"])
    r.require(seen == set(resume.missing()) and cuts == [dict(
        slot=TARGET, reason="incomplete_chunked_read", match=MATCH)], "Unexpected gap")
    return frozen(rows)


def receipt():
    root = r.ROOT
    sealed, = (root / "sealed").glob("*.cms")
    r.require(sealed.stem == TARGET and sealed.stat().st_size > 0, "Wrong archive")
    folder = root / "private" / "original"
    if (folder / "interrupted.json").exists():
        print(f"::warning::Upstream response interrupted for {TARGET}. Unscored, no retry.")
        raise ValueError("Incomplete stream")
    row = resume.read(folder / "verified.json")
    r.require(row["slot"] == TARGET and row["match"] == MATCH, "Q91 profile mismatch")
    dest = root / "checks"
    dest.mkdir(exist_ok=False)
    (dest / "q091.json").write_text(json.dumps(dict(
        run=os.environ["GITHUB_RUN_ID"], commit=os.environ["GITHUB_SHA"], rows=[row])))


def merge(rows, item):
    previous = frozen(rows)
    new, = item["rows"]
    r.require(item["run"] == os.environ["GITHUB_RUN_ID"] and item["commit"] == os.environ["GITHUB_SHA"]
              and new["slot"] == TARGET and new["match"] == MATCH and "reason" not in new,
              "Wrong new slot or source")
    full = previous + [new]
    r.require(r.validate(full, r.ALL) == 10, "Core results changed")
    return full


def finish(folder):
    prior, = folder.rglob("history.json")
    current, = folder.rglob("q*.json")
    rows = merge(resume.read(prior), resume.read(current))
    print(f"Q91 Original: submitted={rows[-1]['submitted']}, timed_out={rows[-1]['timed_out']}")
    print(f"Round 1: 190/190 pairs, {len(rows)}/380 records, "
          f"{sum(a['submitted'] for a in rows)} on-time valid files, "
          f"{sum(a['timed_out'] for a in rows)} timeouts, core 10/10.")
    for side in r.SIDES:
        group = [a for a in rows if a["slot"].endswith("-" + side)]
        print(f"{side}: {len(group)} records, {sum(a['submitted'] for a in group)} on-time valid, "
              f"{sum(a['timed_out'] for a in group)} timeouts.")
    print("Pairing, timing and scorer checks passed. 379 previous records + 1 new record.")
    print("Earlier unscored interruptions excluded. No further rounds.")


if __name__ == "__main__":
    if sys.argv[1:] == ["plan"]:
        Path("history.json").write_text(json.dumps(collect(Path("previous"))))
        print("release=" + PRIOR_HASH)
    elif sys.argv[1:] == ["receipt"]:
        receipt()
    elif sys.argv[1:] == ["finish"]:
        finish(Path("receipts"))
    else:
        raise SystemExit("Invalid command")
