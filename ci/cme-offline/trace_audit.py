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


def cycle_period(trace):
    """Three exact repetitions of a sequence of complete Python turns.

    Old logs without round IDs are approximate (one call per turn). The smoke
    probe also compares the file digest. Hidden kernel state can still change.
    """
    turns = []
    last = None
    for i, tool in enumerate(trace, 1):
        turn = tool.get("request_no", i)
        if turn != last:
            if last is not None and turn != last + 1:
                turns.clear()
            turns.append([])
            last = turn
        turns[-1].append((*signature(tool), tool.get("file_sha")))
        if i < len(trace) and trace[i].get("request_no", i + 1) == turn:
            continue
        for n in range(1, len(turns) // 3 + 1):
            if turns[-n:] == turns[-2 * n : -n] == turns[-3 * n : -2 * n]:
                return n
    return 0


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
        cycle_period=cycle_period(trace),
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
                paused=(path.parent / "pause.json").exists(),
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
