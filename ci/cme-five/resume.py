"""One continuation, bound to one previous run. Receipts contain no model output."""
import json
import os
import sys
from pathlib import Path

import round_one as r

PRIOR_RUN = "52978632062"
# Digest over all 154 certificates reconstructed from the original encrypted archives.
PRIOR_DIGEST = "373b86f34deb567e13c32d87f3b8d1ad6f497b0e04cead287bb765d6b34fb916"
# Original timed out. This certificate was computed offline by r.certify after
# verifying the sealed archive digest, provenance, input manifest and all four cutoffs.
Q63_ARCHIVE = "sha256:a54af0bf8ad168a046b49be345729c687d730790510364e8b08195e774e38b71"
Q63_ORIGINAL = dict(slot="q063-original", ok=True, submitted=False, timed_out=True,
                    checkpoints=4, match="c08345d4571d2ef03b6f132cd1c1f6bda765b334f13445e0eae9e14abbf34f9a")


def missing():
    r.plan()
    slots = lambda qs: {f"{q}-{s}" for q in qs for s in r.SIDES}
    old = slots(r.CARRIED) | {Q63_ORIGINAL["slot"]}
    todo = [f"{q}-{s}" for q in r.PENDING for s in r.pending_sides(q)]
    r.require(len(r.CARRIED) == 77 and len(r.PENDING) == 113 and len(todo) == 225
              and len(set(todo)) == 225 and not old.intersection(todo)
              and old.union(todo) == slots(r.ALL), "Incorrect continuation scope")
    return r.PENDING


def read_checks(folder, questions, commit, run):
    rows = []
    seen = set()
    for path in sorted(Path(folder).rglob("q*.json")):
        item = json.loads(path.read_text())
        q = item["question"]
        r.require(q == path.stem and q in questions and q not in seen and item["run"] == run and
                  item["commit"] == commit and len(item["rows"]) == 2 and
                  {a["slot"] for a in item["rows"]} == {f"{q}-{s}" for s in r.SIDES},
                  "Receipt provenance or pairing error")
        seen.add(q)
        rows.extend(item["rows"])
    r.require(seen == set(questions), "Missing receipts")
    return sorted(rows, key=lambda z: z["slot"])


def prior(rows):
    r.require(r.digest(rows) == PRIOR_DIGEST, "Existing receipt set changed")
    r.require(r.validate(rows, r.CARRIED) == 10 and sum(a["timed_out"] for a in rows) == 12
              and sum(a["submitted"] for a in rows) == 142, "Old records inconsistent")
    return rows


def receipt(q):
    r.require(q in missing(), "No pending work")
    if q != "q063":
        return r.pair_receipt(q)
    side = json.loads((r.ROOT/"private/harbor/verified.json").read_text())
    r.require(side["slot"] == "q063-harbor" and side["ok"] is True
              and side["match"] == Q63_ORIGINAL["match"], "Q63 configuration changed")
    r.require((r.ROOT/"sealed/q063-harbor.cms").stat().st_size > 0 and
              not (r.ROOT/"sealed/q063-original.cms").exists(), "Wrong Q63 artifacts")
    # Explicitly record both sources instead of attributing the old timeout to this run.
    out = r.ROOT/"checks"
    out.mkdir(exist_ok=True)
    (out/"q063.json").write_text(json.dumps(dict(
        question=q, run=os.environ["GITHUB_RUN_ID"], commit=os.environ["GITHUB_SHA"],
        prior_run=PRIOR_RUN, prior_commit=r.BASE, prior_archive=Q63_ARCHIVE,
        rows=[Q63_ORIGINAL, side])))


def finish(folder):
    folder = Path(folder)
    previous, = folder.rglob("previous.json")
    history = json.loads(previous.read_text())
    r.require(history["commit"] == r.BASE and history["run"] == PRIOR_RUN, "Old provenance")
    old = prior(history["rows"])
    fresh = read_checks(folder, missing(), os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"])
    path, = folder.rglob("q063.json")
    joint = json.loads(path.read_text())
    r.require(joint["prior_run"] == PRIOR_RUN and joint["prior_commit"] == r.BASE and
              joint["prior_archive"] == Q63_ARCHIVE and joint["rows"][0] == Q63_ORIGINAL,
              "Wrong Q63 timeout")
    rows = old + fresh
    core = r.validate(rows, r.ALL)
    r.require(core >= 9, "Core gate failed")
    print(f"Round 1: {len(rows)} trials, {sum(a['submitted'] for a in rows)} on-time valid files, "
          f"{sum(a['timed_out'] for a in rows)} timeouts, core {core}/10. "
          "Transport, pairing, timing and scorer checks passed under the deadline rule. "
          "155 prior slots (including Q63 Original timeout), 225 new slots.")


if __name__ == "__main__":
    command, arg = sys.argv[1:]
    if command == "plan":
        rows = prior(read_checks(arg, r.CARRIED, r.BASE, PRIOR_RUN))
        Path("previous.json").write_text(json.dumps(dict(run=PRIOR_RUN, commit=r.BASE, rows=rows)))
        print("questions=" + json.dumps(missing(), separators=(",", ":")))
        print("release=yes")
    elif command == "sides":
        print(*r.pending_sides(arg))
    elif command == "receipt":
        receipt(arg)
    elif command == "finish":
        finish(arg)
    else:
        raise SystemExit("Unexpected command")
