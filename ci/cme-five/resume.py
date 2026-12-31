"""Join two frozen sets of receipts and one new attempt per missing side."""
import json
import os
import sys
from pathlib import Path

import round_one as r

PRIOR_RUN = "52978632062"
SECOND_RUN = "53025978391"
Q63_ARCHIVE = "sha256:a54af0bf8ad168a046b49be345729c687d730790510364e8b08195e774e38b71"
# From the two failed jobs' encrypted archives. Only their Harbor sides passed
# certify(). Preserve the Original interruptions in the old run, outside scores.
ARCHIVES = {
    "q072": "sha256:9797349300e0d4d788aa5d602860405abcdb0b203edae8e49a182b6c9f12cff2",
    "q094": "sha256:578e6fc622ec9d6e65df8b75ff7a794019cbe9ac292c1c5ed2613ca754cdc18e",
}
HARBOR = {
    "q072": dict(slot="q072-harbor", ok=True, submitted=False, timed_out=True, checkpoints=4,
                 match="925a40c774fe6a99e218dbaed3e0443bc893169425632209a75ea8633f1036e8"),
    "q094": dict(slot="q094-harbor", ok=True, submitted=True, timed_out=False, checkpoints=4,
                 match="09eb7758731ef5c5e1c69cc828027e10e804e7fad18244105cc385353c874f1c"),
}
HISTORY_DIGEST = "b83b5b9d1476772a746e3ed0c00514bfc9e4eacd2fedc9ff239e7c213b5d6a9f"


def slots(qs):
    return {f"{q}-{s}" for q in qs for s in r.SIDES}


def missing():
    r.plan()
    old = slots(r.CARRIED) | {a["slot"] for a in HARBOR.values()}
    todo = [f"{q}-{s}" for q in r.PENDING for s in r.pending_sides(q)]
    r.require(len(old) == 194 and len(r.PENDING) == 94 and len(todo) == 186
              and len(set(todo)) == 186 and not old.intersection(todo)
              and old.union(todo) == slots(r.ALL), "Incorrect continuation scope")
    return r.PENDING


def read(path):
    return json.loads(path.read_text())


def history(rows):
    rows = sorted(rows, key=lambda a: a["slot"])
    r.require(r.digest(rows) == HISTORY_DIGEST, "Frozen history mismatch")
    paired = [a for a in rows if a["slot"].split("-")[0] in r.CARRIED]
    r.require(r.validate(paired, r.CARRIED) == 10 and len(rows) == 194
              and sum(a["submitted"] for a in rows) == 165
              and sum(a["timed_out"] for a in rows) == 29, "Invalid prior totals")
    return rows


def merge_previous(folder):
    previous, = folder.rglob("previous.json")
    first = read(previous)
    r.require(first["run"] == PRIOR_RUN and first["commit"] == r.FIRST_SHA
              and r.validate(first["rows"], r.INITIAL) == 10, "First run provenance")
    rows = list(first["rows"])
    seen = set()
    for path in folder.rglob("q*.json"):
        item = read(path)
        q = item["question"]
        r.require(q == path.stem and q in r.SECOND and q not in seen
                  and item["run"] == SECOND_RUN and item["commit"] == r.BASE
                  and {a["slot"] for a in item["rows"]} == slots([q])
                  and len(item["rows"]) == 2, "Second run provenance")
        if q == "q063":
            r.require(item["prior_run"] == PRIOR_RUN and item["prior_commit"] == r.FIRST_SHA
                      and item["prior_archive"] == Q63_ARCHIVE, "Wrong Q63 source")
        seen.add(q)
        rows.extend(item["rows"])
    r.require(seen == set(r.SECOND), "Missing prior pair")
    return history(rows + list(HARBOR.values()))


def validate_attempt(q, rows, cuts):
    entries = rows + cuts
    expected = {f"{q}-{s}" for s in r.pending_sides(q)}
    r.require(len(entries) == len(expected) and {a["slot"] for a in entries} == expected,
              "Missing, repeated or unexpected side")
    paired = entries + ([HARBOR[q]] if q in HARBOR else [])
    r.require(paired[0]["match"] and paired[0]["match"] == paired[1]["match"],
              "Mismatched input or agent profile")
    for a in rows:
        r.require(a["ok"] is True and a["checkpoints"] == 4 and "reason" not in a
                  and type(a["submitted"]) is bool and type(a["timed_out"]) is bool
                  and not (a["submitted"] and a["timed_out"]), "Invalid trial")
    for a in cuts:
        r.require(set(a) == {"slot", "reason", "match"} and a["reason"] == "incomplete_chunked_read",
                  "Unrecognized interruption")


def receipt(q):
    rows, cuts = [], []
    sides = r.pending_sides(q)
    sealed = r.ROOT / "sealed"
    r.require({p.stem for p in sealed.glob("*.cms")} == {f"{q}-{s}" for s in sides},
              "Incorrect set of encrypted trials")
    for side in sides:
        slot = f"{q}-{side}"
        r.require((sealed / (slot + ".cms")).stat().st_size > 0, "Empty trace")
        folder = r.ROOT / "private" / side
        verified, cut = folder / "verified.json", folder / "interrupted.json"
        r.require(verified.exists() != cut.exists(), "Ambiguous result")
        a = read(verified if verified.exists() else cut)
        r.require(a["slot"] == slot, "Wrong slot")
        (rows if verified.exists() else cuts).append(a)
    validate_attempt(q, rows, cuts)
    out = r.ROOT / "checks"
    out.mkdir(exist_ok=True)
    (out / (q + ".json")).write_text(json.dumps(dict(
        question=q, run=os.environ["GITHUB_RUN_ID"], commit=os.environ["GITHUB_SHA"],
        rows=rows, interruptions=cuts)))
    for a in cuts:
        print(f"::warning::Upstream response interrupted for {a['slot']}. Unscored, no retry.")


def finish(folder):
    prior, = folder.rglob("history.json")
    saved = read(prior)
    r.require(saved["sources"] == [PRIOR_RUN, SECOND_RUN] and saved["archives"] == ARCHIVES,
              "Incorrect source runs")
    rows = history(saved["rows"])
    seen, cuts = set(), []
    for path in sorted(folder.rglob("q*.json")):
        item = read(path)
        q = item["question"]
        r.require(q == path.stem and q not in seen and item["commit"] == os.environ["GITHUB_SHA"]
                  and item["run"] == os.environ["GITHUB_RUN_ID"], "Invalid current receipt")
        validate_attempt(q, item["rows"], item["interruptions"])
        seen.add(q)
        rows.extend(item["rows"])
        cuts.extend(a["slot"] for a in item["interruptions"])
    recorded = {a["slot"] for a in rows}
    gaps = sorted(slots(r.ALL) - recorded)
    complete = [q for q in r.ALL if slots([q]) <= recorded]
    r.require(len(rows) == len(recorded) and set(cuts) <= set(gaps), "Overlapping records")
    core = r.validate([a for a in rows if a["slot"].split("-")[0] in complete], complete)
    print(f"Round 1: {len(complete)}/190 pairs, {len(rows)}/380 records, "
          f"{sum(a['submitted'] for a in rows)} on-time valid files, "
          f"{sum(a['timed_out'] for a in rows)} timeouts, core {core}/10.")
    print(f"Current interrupted streams ({len(cuts)}): {sorted(cuts)}")
    print(f"Missing sides ({len(gaps)}): {gaps}")
    r.require(not gaps and not cuts and seen == set(missing()) and core >= 9,
              "Incomplete round. Keep the valid records. Do not auto-retry.")
    r.validate(rows, r.ALL)
    print("Transport, pairing, timing and scorer checks passed for 380 records. "
          "194 prior and 186 new. Two earlier interrupted Original attempts excluded.")


if __name__ == "__main__":
    command, arg = sys.argv[1:]
    if command == "plan":
        rows = merge_previous(Path(arg))
        Path("history.json").write_text(json.dumps(dict(
            sources=[PRIOR_RUN, SECOND_RUN], archives=ARCHIVES, rows=rows)))
        print("questions=" + json.dumps(missing(), separators=(",", ":")))
        print("release=yes")
    elif command == "sides":
        print(*r.pending_sides(arg))
    elif command == "receipt":
        receipt(arg)
    elif command == "finish":
        finish(Path(arg))
    else:
        raise SystemExit("Unexpected command")
