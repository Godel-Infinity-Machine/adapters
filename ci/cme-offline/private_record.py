"""Out-of-band observations. No trace information is sent to the model."""

import base64
import json
import os
import re
from pathlib import Path
import traceback
import tempfile
from data import save


def redact(text):
    path = os.environ.get("CME_KEY_FILE")
    if path and Path(path).is_file():
        token = Path(path).read_text().strip()
        if token:
            text = text.replace(token, "[redacted]")
    text = re.sub(
        r"(?i)\b(?:sk-[\w.-]{10,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[\w]{15,})",
        "[redacted]",
        text,
    )
    return re.sub(r"(?i)(bearer\s+)[a-z0-9._~+/=-]{8,}", r"\1[redacted]", text)


def failure(folder, stage, exc):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    # Include suppressed contexts as well as chained errors. Never dump locals.
    parts = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(
            "".join(
                traceback.format_exception(
                    type(exc), exc, exc.__traceback__, chain=False
                )
            )
        )
        exc = exc.__cause__ if exc.__cause__ is not None else exc.__context__
    with tempfile.NamedTemporaryFile(
        "w", dir=folder, prefix="traceback-", suffix=".txt", delete=False
    ) as f:
        f.write(redact(stage + "\n" + "\nCaused by / context:\n".join(parts)))


class Observation(str):
    def __new__(cls, visible, full):
        obj = super().__new__(cls, visible)
        obj.full = full
        return obj


class FileBytes(str):
    def __new__(cls, data, state):
        obj = super().__new__(cls, data)
        obj.state = state
        return obj


class Recorder:
    def __init__(self, folder, execute):
        self.folder = Path(folder)
        self.execute = execute
        self.current = None

    def flush(self):
        if self.current is not None:
            save(self.folder / ("turn-%02d.json" % self.current["turn"]), self.current)

    def reply(self, n, choice):
        self.current = {
            "turn": n,
            "reply": choice.message.content,
            "finish": choice.finish_reason,
            "tools": [],
            "answer": None,
        }
        if choice.message.tool_calls:
            self.current["native_calls"] = [
                x.model_dump(include={"type", "function"})
                for x in choice.message.tool_calls
            ]
        self.flush()

    def run(self, cmd):
        if cmd[:3] != ["python", "-I", "/opt/cme/kernel.py"] or self.current is None:
            return self.execute(cmd)
        args = base64.b64decode(cmd[-1], validate=True).decode()
        try:
            code = json.loads(args)["code"]
        except (ValueError, KeyError, TypeError):
            code = args
        entry = {"arguments": args, "python": code}
        self.current["tools"].append(entry)
        self.flush()
        try:
            result = self.execute(cmd)
            entry["output"] = getattr(result, "full", str(result))
            entry["delivered_output"] = str(result)
            return str(result)
        except BaseException as e:
            entry["exception"] = type(e).__name__
            failure(self.folder, "sandbox tool RPC", e)
            raise
        finally:
            self.flush()

    def snapshot(self, read_command):
        if self.current is None or self.current["answer"] is not None:
            return
        result = self.execute(read_command)
        self.current["answer"] = result.state
        self.flush()

    def snapshot_on_error(self, read_command):
        try:
            self.snapshot(read_command)
        except BaseException as exc:
            failure(self.folder, "submission inspection", exc)
