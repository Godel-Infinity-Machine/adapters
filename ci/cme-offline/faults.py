"""Minimal diagnostics. No source text, prompts, provider content, locals or absolute paths."""

from pathlib import Path
import re
from data import read, save

ALLOWED = {
    "bridge",
    "data",
    "diagnostic",
    "kernel",
    "paper_transport",
    "run",
    "qwen_agent",
    "openai",
    "httpx2",
    "json",
    "pydantic",
}
STAGES = {
    "setup",
    "agent",
    "provider",
    "history",
    "response",
    "tool",
    "checkpoint",
    "submission",
    "transport",
    "runner",
}


def safe(name):
    return name if re.fullmatch(r"[a-zA-Z0-9_.<>]{1,80}", name) else "<redacted>"


def record(folder, stage, exc, request=None):
    from private_record import failure

    failure(folder, stage, exc)
    path = Path(folder) / "fault.json"
    if path.exists():
        return
    frames = []
    tb = exc.__traceback__
    while tb:
        frame = tb.tb_frame
        mod = frame.f_globals.get("__name__", "")
        if mod.split(".")[0] in ALLOWED:
            frames.append(
                {
                    "module": safe(mod),
                    "function": safe(frame.f_code.co_name),
                    "line": tb.tb_lineno,
                }
            )
        else:
            frames.append({"module": "<external>", "line": tb.tb_lineno})
        tb = tb.tb_next
    if request is None and (path.parent / "usage.json").is_file():
        try:
            request = len(read(path.parent / "usage.json"))
        except (ValueError, OSError, TypeError):
            pass
    save(
        path,
        dict(
            stage=stage if stage in STAGES else "runner",
            exception=safe(type(exc).__name__),
            request=request,
            frames=frames[-18:],
        ),
    )
