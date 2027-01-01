"""Audit receipts only. No runner, provider or private keys.

Private checks before publishing the redacted receipts: decrypted the two
digest-verified ZIPs, ran round_one.certify on both finished records, verified
answer digests and scoring, and reproduced the two wire.user hashes from
[Codex environment XML with each actual UTC date, same pinned Q91 prompt].
CI checks archive provenance and these exact receipts. It cannot decrypt them.
"""
from pathlib import Path
import json
import sys

import last_slot as prior
import round_one as r

REFILL = "53083197606"
SHA = "73f1c1c8c695b68fe331783006200154a1b73031"
PROOF = "eee01cfef658cb950c66e6c4b18b1db83cddd00afcdf61eefe7363d27250d260"
FULL = "90a9ffcd241e925e4a562cb2b4fa994a03f795054a11acea62b8ea30f3a16778"


def reconcile(history, proof, archives):
    previous = prior.frozen(history)
    r.require(r.digest(proof) == PROOF, "Unrecognized audit")
    old, new = proof["records"]
    for rec, run, commit, day in (
        (old, prior.SOURCE, prior.PARENT, "2026-12-31"),
        (new, REFILL, SHA, "2027-01-01"),
    ):
        r.require((rec["run"], rec["commit"], rec["date_utc"]) == (run, commit, day),
                  "Wrong source or UTC date")
        meta = archives[run]
        r.require(meta["name"] == "sealed-q091" and meta["digest"] == rec["archive"]
                  and str(meta["workflow_run"]["id"]) == run
                  and meta["workflow_run"]["head_sha"] == commit, "Wrong encrypted archive")
        row = rec["receipt"]
        r.require(row["match"] == r.digest([proof["inputs"], rec["wire"]])
                  and row["ok"] and row["submitted"] and not row["timed_out"]
                  and row["checkpoints"] == 4, "Invalid trial checks")
    r.require(old["receipt"] in previous and old["receipt"]["slot"] == "q091-harbor"
              and old["receipt"]["match"] == prior.MATCH
              and new["receipt"]["slot"] == prior.TARGET, "Wrong replacement")
    a, b = old["wire"], new["wire"]
    r.require(set(a) == set(b) and {k for k in a if a[k] != b[k]} == {"user"},
              "Unexpected field difference")
    rows = sorted(previous + [new["receipt"]], key=lambda x: x["slot"])
    r.require(r.digest(rows) == FULL and len(rows) == len({x["slot"] for x in rows}) == 380,
              "Repeated or unexpected receipt")
    other = [q for q in r.ALL if q != "q091"]
    core = r.validate([x for x in rows if x["slot"].split("-")[0] in other], other)
    r.require(core == 10, "Core changed")
    r.require(all(x["submitted"] != x["timed_out"] for x in rows), "Unclassified trial")
    return rows


def finish():
    read = lambda path: json.loads(Path(path).read_text())
    proof = read(r.ROOT / "q091-audit.json")
    archives = {run: read(run + ".json") for run in (prior.SOURCE, REFILL)}
    rows = reconcile(read(sys.argv[1]), proof, archives)
    print("Local receipt audit + GitHub artifact checks. No agent or model execution.")
    print("Q91 Original submitted on time. Only the UTC date in Codex context differed.")
    print("189 exact profile matches + 1 documented cross-date pair. Raw hashes retained.")
    print("Round 1: 190/190 pairs, 380/380 records, "
          f"{sum(x['submitted'] for x in rows)} on-time valid files, "
          f"{sum(x['timed_out'] for x in rows)} timeouts, core 10/10.")
    for side in r.SIDES:
        group = [x for x in rows if x["slot"].endswith("-" + side)]
        print(f"{side}: {len(group)} records, {sum(x['submitted'] for x in group)} on-time valid, "
              f"{sum(x['timed_out'] for x in group)} timeouts.")
    print("379 preserved + 1 recovered. Unscored interruptions excluded. End of round one.")
    Path("round-one.json").write_text(json.dumps(dict(rows=rows, q091_audit=proof), indent=2))


if __name__ == "__main__":
    finish()
