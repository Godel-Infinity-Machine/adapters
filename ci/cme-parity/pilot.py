"""Pilot execution in one isolated runner. Reuse the preflight-generated task files."""

import os
import sys
import contextlib
from concurrent.futures import ProcessPoolExecutor
from run import protocol, trial, OUT
from report import export, schedule
from data import save, require, read, WORK, SUBSET
import bridge


def attempt(payload):
    cfg, folder = payload
    folder.mkdir(parents=True, exist_ok=True)
    with (
        open(os.devnull, "w") as null,
        contextlib.redirect_stdout(null),
        contextlib.redirect_stderr(null),
    ):
        try:
            row = trial(cfg, folder)
            return row, None
        except Exception as exc:
            # Only controlled failure categories go to public Actions logs.
            codes = [
                "HTTP 400",
                "HTTP 401",
                "HTTP 402",
                "HTTP 403",
                "HTTP 404",
                "HTTP 408",
                "HTTP 413",
                "HTTP 422",
                "HTTP 429",
                "HTTP 500",
                "HTTP 502",
                "HTTP 503",
                "HTTP 504",
                "Returned model ID differs",
                "Reasoning stream received",
                "Incomplete model stream",
                "APIConnectionError",
                "APITimeoutError",
                "Input too long",
                "Tool execution failed",
                "Unexpected trial",
                "Non-finite score",
                "Docker tool execution failed",
                "Trial exceeded",
                "Scored differently",
                "Same answer scored differently",
                "No complete assistant reply",
                "Harbor trial incomplete",
                "Bad endpoint",
                "Unscorable result",
                "No final assistant reply",
                "Submission mismatch",
                "Execution failed",
            ]
            texts = [str(exc)]
            for path in folder.glob("jobs/job/*/exception.txt"):
                texts.append(path.read_text(errors="ignore"))
            msg = next(
                (s for s in codes if any(s in t for t in texts)), type(exc).__name__
            )
            usage = folder / "usage.json"
            detail = dict(
                category=msg, requests=len(read(usage)) if usage.is_file() else 0
            )
            save(folder / "fault.json", detail)
            return None, detail


def start():
    os.umask(0o077)
    # Credentials live outside the checkout and outside every Docker build context.
    bridge.load_key()
    binding = read(OUT / "binding.json")["host"]
    bridge.set_host(binding)
    require(
        all((WORK / "harbor" / q / "task.toml").is_file() for q in SUBSET),
        "Missing checked tasks",
    )
    meta = protocol()
    save(OUT / "protocol.json", meta)
    stage = os.environ["CME_STAGE"]
    require(stage in ("smoke", "full"), "Unknown stage")
    if stage == "full":
        require(
            meta["id"] == os.environ["CME_EXPECT_PROTOCOL"],
            "Protocol drift after smoke",
        )
    print(
        "Pilot configuration", stage, meta["id"], bridge.URL, bridge.MODEL, flush=True
    )
    plan = list(schedule(stage))
    target = OUT / stage
    if stage == "full":
        shard = int(os.environ["CME_SHARD"])
        size = int(os.environ["CME_SHARDS"])
        require(0 <= shard < size <= 19, "Invalid shard")
        plan = [x for i, x in enumerate(plan) if (i // 2) % size == shard]
    rows = []
    with ProcessPoolExecutor(max_workers=2 if stage == "smoke" else 1) as pool:
        while plan:
            count = 2 if stage == "smoke" and len(rows) >= 2 else 1
            group, plan = plan[:count], plan[count:]
            pending = []
            for repeat, q, side in group:
                folder = target / f"r{repeat}-{q}-{side}"
                cfg = dict(
                    stage=stage,
                    repeat=repeat,
                    q=q,
                    side=side,
                    protocol=meta["id"],
                    url=bridge.URL,
                    model=bridge.MODEL,
                )
                print("Running", folder.name, flush=True)
                pending.append((folder.name, pool.submit(attempt, (cfg, folder))))
            bad = False
            for name, f in pending:
                row, error = f.result()
                if error:
                    print(
                        "STOP",
                        name,
                        error["category"],
                        "requests",
                        error["requests"],
                        flush=True,
                    )
                    bad = True
                else:
                    print(
                        "Verified",
                        name,
                        "calls",
                        row["calls"],
                        "tools",
                        row["tools"],
                        "parsed",
                        row["parsed"],
                        "truncated",
                        row["truncated"],
                        flush=True,
                    )
                    rows.append(row)
            if bad:
                sys.exit(1)
            if stage == "smoke" and len(rows) == 2:
                require(
                    any(x["parsed"] for x in rows),
                    "Neither trial in the first pair submitted a numeric answer",
                )
    if stage == "smoke":
        summary = export(target, rows, stage, meta)
        require(
            len(rows) == 10 and all(summary["tool_trials"].values()),
            "Missing Python tool use on one side",
        )
        require(
            all(
                any(x["parsed"] for x in rows if x["side"] == s)
                for s in ("original", "harbor")
            ),
            "No valid answers on at least one side",
        )
        print(
            "Smoke verified; token counts",
            summary["input_tokens"],
            summary["output_tokens"],
            flush=True,
        )
    print("Finished trial count", len(rows), flush=True)


if __name__ == "__main__":
    start()
