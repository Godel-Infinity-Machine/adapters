"""Five fixed diagnostic pairs only. No formal runs, no retries and no raw console output."""

import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "diagnostic"
PAIRS = {
    "q001": ("original", "harbor"),
    "q190": ("harbor", "original"),
    "q012": ("original", "harbor"),
    "q037": ("harbor", "original"),
    "q126": ("original", "harbor"),
}


def collect():
    # Only per-turn trial data, never credentials, environment or console logs.
    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td) / "probe.tgz"
        with tarfile.open(bundle, "w:gz") as dest:
            for p in sorted(OUT.rglob("*.json")):
                if (
                    p.is_symlink()
                    or not p.is_file()
                    or p.name
                    not in {
                        "config.json",
                        "row.json",
                        "usage.json",
                        "trace.json",
                        "answer.json",
                        "pause.json",
                        "failure.json",
                        "paired.json",
                        "protocol.json",
                    }
                    or "jobs" in p.parts
                ):
                    continue
                raw = p.read_bytes()
                json.loads(raw)
                entry = tarfile.TarInfo(str(p.relative_to(OUT)))
                entry.mode = 0o600
                entry.size = len(raw)
                dest.addfile(entry, io.BytesIO(raw))
        subprocess.run(
            [
                "openssl",
                "cms",
                "-encrypt",
                "-aes-256-gcm",
                "-binary",
                "-outform",
                "DER",
                "-in",
                str(bundle),
                "-out",
                str(ROOT / "diagnostic.cms"),
                str(ROOT / "diagnostic.crt"),
            ],
            check=True,
        )


def diagnose():
    import bridge
    import run
    from data import WORK, prompt, save, read, require, fingerprint, sha
    from trace_audit import diagnostics

    q = os.environ["CME_PAIR"]
    require(
        q in PAIRS and bridge.LIMIT == 20 and run.SCOPE == "190",
        "Bad diagnostics scope",
    )
    require(
        prompt(q, "original") == prompt(q, "harbor")
        and fingerprint(WORK / "original" / q)
        == fingerprint(WORK / "harbor" / q / "environment"),
        "Unequal inputs",
    )
    bridge.load_key()
    OUT.mkdir(mode=0o700, exist_ok=False)
    protocol = run.protocol()
    save(OUT / "protocol.json", protocol)
    results = []
    for side in PAIRS[q]:
        cfg = dict(
            stage="smoke",
            q=q,
            repeat=1,
            side=side,
            url=bridge.URL,
            model=bridge.MODEL,
            protocol=protocol["id"],
        )
        folder = OUT / f"r1-{q}-{side}"
        require(not folder.exists(), "Repeated run")
        print("Starting", q, side, flush=True)
        try:
            row = run.trial(cfg, folder)
            status = (
                "natural"
                if row["natural_stop"]
                else "capped"
                if row["reached_cap"]
                else "other"
            )
        except bridge.PilotPaused:
            row = {}
            status = read(folder / "pause.json")["reason"]
            require(
                status
                in (
                    "suspected_repetition",
                    "feedback_mismatch",
                    "empty_stop",
                    "unconsumed_stop",
                    "empty_stream",
                    "missing_tool_delta",
                ),
                "Unexpected pause",
            )
        except Exception as exc:
            # Keep the failure class, counts, and a restricted error code only.
            calls = (
                len(read(folder / "usage.json"))
                if (folder / "usage.json").exists()
                else 0
            )
            msg = str(exc)
            if (folder / "console.log").exists():
                msg += (folder / "console.log").read_text(errors="replace")[-4000:]
            flag = next(
                (
                    t
                    for t in (
                        "Tool order changed",
                        "Assistant history was truncated",
                        "unsupported inline format",
                        "HTTP 401",
                        "HTTP 403",
                        "HTTP 402",
                        "HTTP 400",
                        "HTTP 404",
                        "HTTP 429",
                        "HTTP 500",
                        "HTTP 503",
                        "APIConnectionError",
                        "APITimeoutError",
                        "Returned model ID differs",
                        "Reasoning stream received",
                        "Incomplete model stream",
                        "Tool execution failed",
                        "RewardFileNotFoundError",
                    )
                    if t in msg
                ),
                "check-runner",
            )
            error = dict(
                q=q, side=side, requests=calls, fault=type(exc).__name__, flag=flag
            )
            detail = getattr(exc, "__context__", None)
            if isinstance(detail, bridge.openai.APIStatusError):
                data = str(getattr(detail, "body", None)).lower()
                error["category"] = next(
                    (
                        label
                        for label, pattern in (
                            (
                                "edge-rejection",
                                r"<!doctype|cloudflare|captcha|access denied",
                            ),
                            (
                                "quota",
                                r"余额|额度|不足|quota|insufficient|credit|balance|充值",
                            ),
                            (
                                "restricted",
                                r"restricted|permission|拒绝|禁止|受限|权限|无权",
                            ),
                            ("rate", r"rate.limit|并发|频率|限速|过于频繁"),
                            ("model", r"模型|model"),
                            ("credentials", r"key|令牌|authorization|认证"),
                            ("tool", r"tool|function"),
                        )
                        if re.search(pattern, data)
                    ),
                    "unclassified",
                )
            save(folder / "failure.json", error)
            print("Diagnostic fault", json.dumps(error), flush=True)
            raise RuntimeError("Diagnostic stopped") from None
        usage = read(folder / "usage.json")
        trace = read(folder / "trace.json")["tool_trace"]
        require(
            0 < len(usage) <= bridge.LIMIT
            and all(i["transport"] == "json" and i["thinking_requested"] for i in usage)
            and not any(i["final_only"] for i in usage)
            and all(i["model"] and i["model"].lower() == bridge.MODEL for i in usage),
            "Request contract failed",
        )
        counts = diagnostics(trace)
        summary = dict(
            q=q,
            side=side,
            status=status,
            calls=len(usage),
            thinking_detected=sum(
                bool(u.get("thinking_nonempty") or u.get("reasoning_tokens"))
                for u in usage
            ),
            reasoning_token_total=sum(u["reasoning_tokens"] for u in usage)
            if all(u.get("reasoning_tokens") is not None for u in usage)
            else None,
            wrong_tool_turns=sum("<unregistered>" in t["tool_names"] for t in usage),
            empty_turns=sum(
                not t["tool_chunks"] and not t["visible_chars"] for t in usage
            ),
            tools=len(trace),
            parsed=row.get("parsed"),
            score=row.get("primary"),
            file_first=next(
                (t["request_no"] for t in trace if t.get("file_sha") != sha(b"")), None
            ),
            feedback_mismatches=sum(
                t.get("outbound_feedback_matches") is False for t in trace
            ),
            clipped=sum("[tool output truncated]" in t["output"] for t in trace),
            errors_seen=sum(
                bool(re.search(r"\w+(Error|Exception):", t["output"])) for t in trace
            ),
            **counts,
        )
        for k in ("input_tokens", "output_tokens"):
            summary[k] = (
                sum(x[k] for x in usage)
                if all(x[k] is not None for x in usage)
                else None
            )
        results.append(summary)
        print(
            "DIAGNOSTIC",
            json.dumps(
                {k: v for k, v in summary.items() if k != "score"}, sort_keys=True
            ),
            flush=True,
        )
        save(OUT / "paired.json", results)
    require(len(results) == 2, "Incomplete pair")
    print("Diagnostic pair recorded. No formal parity.", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["seal"]:
        collect()
    elif sys.argv[1:] == ["run"]:
        diagnose()
    else:
        sys.exit(2)
