"""Offline diagnostics for local Qwen trace.json. Never print code or model output."""

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path


def signature(tool):
    params = tool["params"]
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            pass
    encoded = json.dumps(params, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).digest(), hashlib.sha256(
        tool["output"].encode()
    ).digest()


def diagnostics(trace):
    pairs = [signature(t) for t in trace]

    def longest(items):
        longest_run = streak = 0
        previous = None
        for item in items:
            streak = streak + 1 if item == previous else 1
            longest_run = max(longest_run, streak)
            previous = item
        return longest_run

    return dict(
        same_args_run=longest([args for args, _ in pairs]),
        same_args_and_output_run=longest(pairs),
        distinct_tool_inputs=len({args for args, _ in pairs}),
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "directory", type=Path, help="Root containing plaintext trace.json files"
    )
    args = ap.parse_args()
    rows = []
    for path in sorted(args.directory.rglob("trace.json")):
        trace = json.loads(path.read_text())["tool_trace"]
        usage = json.loads(path.with_name("usage.json").read_text())
        rows.append(
            dict(
                trial=path.parent.name,
                calls=len(usage),
                tools=len(trace),
                forced_last_turn=bool(usage and usage[-1].get("final_only")),
                **diagnostics(trace),
            )
        )
    if not rows:
        ap.error("No plaintext trace.json under that directory")
    out = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]))
    out.writeheader()
    out.writerows(rows)


if __name__ == "__main__":
    main()
