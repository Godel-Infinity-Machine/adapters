"""Strict paired results. Smoke, mock and full measurements never share a denominator."""

import csv
import math
from statistics import fmean, stdev

from data import SMOKE, SUBSET, require, save

SIDES = ("original", "harbor")


def schedule(stage):
    tasks = {"mock": ["q126"], "smoke": SMOKE, "full": SUBSET}[stage]
    count = 3 if stage == "full" else 1
    for r in range(1, count + 1):
        for i, q in enumerate(tasks):
            for side in SIDES if (i + r) % 2 else SIDES[::-1]:
                yield r, q, side


def series(x):
    return dict(
        runs=x, mean=fmean(x), sem=stdev(x) / math.sqrt(len(x)) if len(x) > 1 else None
    )


def metrics(a, b):
    ma, mb = series(a), series(b)
    return dict(
        original=ma,
        harbor=mb,
        delta_harbor_minus_original=mb["mean"] - ma["mean"],
        ranges_overlap=max(a) >= min(b) and max(b) >= min(a) if len(a) > 1 else None,
    )


def summarize(stage, rows):
    lookup = {(x["repeat"], x["q"], x["side"]): x for x in rows}
    require(
        len(lookup) == len(rows) and set(lookup) == set(schedule(stage)),
        "Duplicate or incomplete results",
    )
    require(
        all(x["stage"] == stage for x in rows)
        and len({x["protocol"] for x in rows}) == 1,
        "Mixed stage, provider, or protocol",
    )
    tasks = sorted({x["q"] for x in rows})
    reps = sorted({x["repeat"] for x in rows})
    for x in rows:
        require(
            type(x["primary"]) in (int, float) and 0 <= x["primary"] <= 1,
            "Unscorable result",
        )
        require(
            x["prompt_sha"] == lookup[x["repeat"], x["q"], "harbor"]["prompt_sha"],
            "Prompt mismatch",
        )

    def runs(side, key):
        return [fmean(lookup[r, q, side][key] for q in tasks) for r in reps]

    a, b = runs("original", "primary"), runs("harbor", "primary")
    diffs = [
        [
            lookup[r, q, "harbor"]["primary"] - lookup[r, q, "original"]["primary"]
            for r in reps
        ]
        for q in tasks
    ]
    raw = None
    if all(x["upstream_raw"] is not None for x in rows if x["side"] == "original"):
        raw = metrics(runs("original", "upstream_raw"), b)
    output = dict(
        stage=stage,
        status="SYNTHETIC TEST ONLY"
        if stage == "mock"
        else "LOCAL MEASUREMENT - REVIEW REQUIRED",
        trials=len(rows),
        tasks=tasks,
        scoring="Matched file scoring with independent upstream numerical replay",
        primary=metrics(a, b),
        sensitivity_original_unpatched_vs_harbor=raw,
        mse_question_means=fmean(fmean(d) ** 2 for d in diffs),
        mse_paired_trials=fmean(v * v for d in diffs for v in d),
        tool_trials={
            s: sum(x["tools"] > 0 for x in rows if x["side"] == s) for s in SIDES
        },
        changed_by_signed_parser=[
            x["id"]
            for x in rows
            if x["upstream_raw"] is not None
            and not math.isclose(
                x["upstream_raw"], x["upstream_signed"], abs_tol=1e-12, rel_tol=0
            )
        ],
        raw_missing=[x["id"] for x in rows if x["upstream_raw"] is None],
        invalid_submissions=[x["id"] for x in rows if not x["parsed"]],
        truncated_trials=[x["id"] for x in rows if x["truncated"]],
        cap_hits=[x["id"] for x in rows if x["reached_cap"]],
        natural_stops={
            s: sum(x["natural_stop"] for x in rows if x["side"] == s) for s in SIDES
        },
        suspected_cycles=[x["id"] for x in rows if x["cycle_period"]],
        repeated_calls=[x["id"] for x in rows if x["same_args_run"] >= 3],
        repeated_calls_and_outputs=[
            x["id"] for x in rows if x["same_args_and_output_run"] >= 3
        ],
        requests=sum(x["calls"] for x in rows) if stage != "mock" else 0,
        missing_usage=[
            x["id"]
            for x in rows
            if x["input_tokens"] is None or x["output_tokens"] is None
        ],
    )
    for k in ("input_tokens", "output_tokens"):
        output[k] = (
            sum(x[k] for x in rows)
            if not output["missing_usage"] and stage != "mock"
            else None
        )
    return output


def export(folder, rows, stage, protocol):
    path = folder / "trials.csv"
    tmp = folder / "trials.tmp"
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)
    result = summarize(stage, rows)
    result["protocol"] = protocol
    save(folder / "summary.json", result)
    return result
