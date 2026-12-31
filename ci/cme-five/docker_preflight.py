"""Build each verified pair once. No inference or credentials, no runtime network."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import data as d
from prepare import verify


CHECK_INPUT = """
import hashlib, json, sys
from pathlib import Path
expected = json.load(sys.stdin)
actual = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path('/workspace').iterdir()}
if actual != expected:
    raise SystemExit('Wrong workspace contents')
"""
CHECK_SCORE = """
set -eu
test ! -e /workspace/answer.json
bash /tests/test.sh
test "$(cat /logs/verifier/reward.txt)" = 0.0
bash /solution/solve.sh
bash /tests/test.sh
test "$(cat /logs/verifier/reward.txt)" = 1.0
"""


def check(item):
    q, info = item
    verify(q, info)
    task = d.WORK / "harbor" / q
    # verify() established byte-identical original and Harbor Docker contexts.
    name = f"cme-offline:{q}"
    subprocess.run(["docker", "build", "-q", "-t", name, str(task / "environment")],
                   check=True, stdout=subprocess.DEVNULL, timeout=600)
    run = ["docker", "run", "--rm", "--network", "none"]
    expected = {Path(f).name: d.M["files"][f] for f in d.M["questions"][q]["csv"]}
    subprocess.run([*run, "-i", name, "python", "-I", "-c", CHECK_INPUT],
                   input=json.dumps(expected), text=True, check=True, timeout=60)
    subprocess.run([*run, "-v", f"{task}/tests:/tests:ro", "-v",
                    f"{task}/solution:/solution:ro", name, "bash", "-c", CHECK_SCORE],
                   check=True, timeout=60)
    return q


if __name__ == "__main__":
    info = d.read(d.WORK / "manifest.json")
    d.require(sorted(info) == d.SUBSET and len(info) == 190, "Incomplete pair set")
    # Warm the shared image layers before starting parallel builds.
    items = sorted(info.items())
    print("PASS", check(items[0]), flush=True)
    with ThreadPoolExecutor(3) as pool:
        for q in pool.map(check, items[1:]):
            print("PASS", q, flush=True)
    print("PASS 190/190 Docker pairs: input hashes, missing file = 0, reference = 1")
