"""Recompute only complete paired runs. No network access, uploads or submission edits."""

import argparse
import json
import math
from datetime import date
from urllib.parse import urlsplit

import bridge
from data import (
    PR,
    SUBSET,
    parse,
    read,
    require,
    save,
    sha,
    evaluate,
    score_file,
    prompt,
)
from report import schedule, summarize
from run import OUT, protocol, verify_job, check_smoke
from trace_audit import diagnostics


def checked_rows(stage, meta):
    rows = []
    directory = OUT / stage
    expected = {f"r{r}-{q}-{side}" for r, q, side in schedule(stage)}
    found = {p.name for p in directory.glob("r*-q*-*") if p.is_dir()}
    require(expected == found, "Unexpected or missing trial directories")
    for r, q, side in schedule(stage):
        folder = directory / f"r{r}-{q}-{side}"
        require(
            not (folder / "pause.json").exists(),
            "Diagnostic pause is not a measurement",
        )
        result = read(folder / "row.json")
        cfg = read(folder / "config.json")
        receipt = read(folder / "answer.json")
        require(
            cfg
            == receipt["config"]
            == dict(
                stage=stage,
                repeat=r,
                q=q,
                side=side,
                protocol=meta["id"],
                url=bridge.URL,
                model=bridge.MODEL,
            ),
            "Incompatible trial metadata",
        )
        require(
            all(
                result[k] == cfg[k]
                for k in ("stage", "q", "repeat", "side", "protocol")
            )
            and result["id"] == folder.name,
            "Trial identity mismatch",
        )
        usage = read(folder / "usage.json")
        require(
            usage == receipt["usage"]
            and 0 < len(usage) == result["calls"] <= bridge.LIMIT
            and all(
                x["model"]
                and x["model"].lower() == bridge.MODEL
                and x["finish"] in ("stop", "tool_calls", "length")
                and (x["visible_chars"] > 0 or x["tool_chunks"] > 0)
                and (x["finish"] != "tool_calls" or x["tool_chunks"] > 0)
                for x in usage
            ),
            "Missing or incomplete usage trace",
        )
        require(
            receipt["prompt_sha"]
            == result["prompt_sha"]
            == sha(prompt(q, side).encode()),
            "Prompt digest mismatch",
        )
        require(
            result["truncated"]
            == (receipt["turn_limit"] or any(x["finish"] == "length" for x in usage)),
            "Truncation mismatch",
        )
        trace = read(folder / "trace.json")
        tools = trace["tool_trace"]
        measures = diagnostics(tools)
        require(
            len(tools) == result["tools"] == receipt["tools"]
            and all(result[k] == receipt[k] == v for k, v in measures.items()),
            "Tool audit mismatch",
        )
        require(
            not any(x["final_only"] for x in usage)
            and result["reached_cap"]
            == receipt["reached_cap"]
            == (len(usage) == bridge.LIMIT)
            and result["natural_stop"]
            == receipt["natural_stop"]
            == (usage[-1]["finish"] == "stop" and not receipt["turn_limit"]),
            "Finalization or cap mismatch",
        )
        sub = folder / "submission.bin"
        raw = sub.read_bytes() if sub.exists() else b""
        require(
            sha(raw) == result["submission_sha"] == receipt["submission_sha"],
            "File digest mismatch",
        )
        ans = parse(raw, q)
        require(
            ans == receipt["answer"] and result["parsed"] == (ans is not None),
            "Invalid parsed value",
        )
        port = score_file(q, sub)
        replay = evaluate(q, ans)
        require(
            replay["signed"] is not None
            and math.isclose(port, replay["signed"], abs_tol=1e-12, rel_tol=0),
            "Scorers disagree",
        )
        require(
            result["file_reward"] == port
            and replay["signed"] == result["upstream_signed"]
            and replay["original"] == result["upstream_raw"],
            "Replay mismatch",
        )
        actual = verify_job(folder, q, sha(raw)) if side == "harbor" else None
        require(
            result["harbor_verifier"] == actual
            and result["primary"] == port
            and (actual is None or actual == port),
            "Verifier mismatch",
        )
        rows.append(result)
    return rows


def build(v, repo, day, dataset_pr, parity_pr, model):
    require(
        v["stage"] == "full"
        and v["trials"] == 6 * len(SUBSET)
        and v["tasks"] == SUBSET,
        "Only complete formal runs are reportable",
    )
    require(
        v["primary"]["ranges_overlap"],
        "Run ranges do not overlap. Investigate before submission.",
    )

    require(
        all(
            urlsplit(s).scheme == "https"
            and urlsplit(s).netloc in {"github.com", "huggingface.co"}
            for s in [repo, *dataset_pr, *parity_pr]
        ),
        "Expected HTTPS evidence links",
    )
    metric = {"benchmark_name": "CME-SpectrumBench", "metric": "mean Lorentzian reward"}
    for side in ("original", "harbor"):
        series = v["primary"][side]
        require(len(series["runs"]) == 3, "Each side needs three complete runs")
        metric[side] = f"{series['mean']:.8f} ± {series['sem']:.8f}"
        metric[side + "_runs"] = series["runs"]
    return [
        dict(
            adapter_name="cme-spectrumbench",
            agent="qwen-agent@0.0.34",
            model=model,
            date=date.fromisoformat(day).isoformat(),
            adapted_benchmark_size=190,
            parity_benchmark_size=len(SUBSET),
            number_of_runs=3,
            notes=(
                f"Adapter {PR}. Python/CSV, Harbor 0.31.0. Five smoke pairs excluded. "
                "Shared JSON submission, signed and scientific numbers, null/NaN array components as zero. "
                "Missing and invalid answers receive zero. Each file is replayed separately against upstream numerical functions. "
                f"Invalid submissions {len(v['invalid_submissions'])} of {v['trials']}. MSE of per-question means {v['mse_question_means']:.10g}. "
                f"Trials with at least one generation limit or turn limit {len(v['truncated_trials'])}. "
                f"Cap {bridge.LIMIT} calls, no forced final turn. Cap reached in {len(v['cap_hits'])} trials. "
                f"At least three consecutive identical tool requests in {len(v['repeated_calls'])} trials. "
                f"Paired trial MSE {v['mse_paired_trials']:.10g}. Run ranges overlap. Protocol {v['protocol']['id']}."
            ),
            original_parity_repo=repo,
            adapter_pr=["https://github.com/harbor-index/adapters/pull/151"],
            dataset_pr=dataset_pr,
            parity_pr=parity_pr,
            metrics=[metric],
        )
    ]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--original-repo", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--dataset-pr", action="append", default=[])
    ap.add_argument("--parity-pr", action="append", default=[])
    args = ap.parse_args()
    if not (OUT / "protocol.json").exists():
        ap.error("No live protocol. Run the approved experiment first.")
    bridge.set_host(read(OUT / "binding.json")["host"])
    meta = protocol()
    require(meta == read(OUT / "protocol.json"), "Protocol changed")
    for stage in ["smoke", "full"]:
        rows = checked_rows(stage, meta)
        stats = summarize(stage, rows)
        stats["protocol"] = meta
        require(
            stats == read(OUT / stage / "summary.json"),
            "Summary differs from the verified records",
        )
        if stage == "smoke":
            check_smoke(stats, True)
            require(
                all(
                    any(t["parsed"] for t in rows if t["side"] == s)
                    for s in ("original", "harbor")
                ),
                "Smoke missing valid submissions",
            )
    package = build(
        stats,
        args.original_repo,
        args.date,
        args.dataset_pr,
        args.parity_pr,
        bridge.MODEL,
    )
    dest = OUT / "candidate"
    for side in ("original", "harbor"):
        for r in [1, 2, 3]:
            records = [x for x in rows if x["side"] == side and x["repeat"] == r]
            save(
                dest / "results_collection" / f"result_{side}_trial{r}.json",
                dict(score=stats["primary"][side]["runs"][r - 1], trials=records),
            )
    save(dest / "parity_experiment.json", package)
    print(json.dumps(package[0]["metrics"], ensure_ascii=False, indent=2))
    print(
        "Candidate report only. Check links, exclusions and provider receipts before sharing."
    )


if __name__ == "__main__":
    main()
