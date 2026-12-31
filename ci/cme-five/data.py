"""Recreate the independent CSV inputs and use the actual pinned upstream scoring functions."""

import ast
import hashlib
import io
import json
import math
import os
import re
import runpy
import tempfile
import time
from contextlib import chdir, redirect_stdout
from functools import cache
from pathlib import Path
from urllib.request import urlopen

import numpy as np
import scipy.special
from wording import clarify

VARIANT = "clarified"

BASE = Path(__file__).resolve().parent
SRC = BASE / "source"
SCOPE = "190"
if SCOPE not in ("19", "190"):
    raise ValueError("CME_TASKS must be 19 or 190")
WORK = BASE / "prepared"
M = json.loads((BASE / "sources.json").read_text())
SUBSET = sorted(M["questions"])
SMOKE = ["q001", "q012", "q037", "q126", "q190"]
REV = "93bfc26f6e84f16869fbab9a85aa8a75604cf994"
PR = "1244f5d8665805c826028721a46f77839e38a452"


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hashed(path):
    return sha(path.read_bytes())


def save(p, x):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(x, indent=2, allow_nan=False, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(p)


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def obtain(name):
    p = SRC / name
    digest = M["files"][name]
    if not p.is_file() and os.getenv("CME_ALLOW_DOWNLOAD") != "1":
        raise FileNotFoundError(name)
    if not p.is_file():
        if name.startswith("adapter/"):
            url = (
                f"https://raw.githubusercontent.com/Godel-Infinity-Machine/adapters/{PR}/src/cme-spectrumbench/src/"
                + name.removeprefix("adapter/")
            )
        else:
            url = (
                f"https://huggingface.co/datasets/jingene/CMESpectrumBench/resolve/{REV}/"
                + name
            )
        for attempt in range(4):
            try:
                with urlopen(url, timeout=45) as r:
                    content = r.read()
                require(sha(content) == digest, "Upstream content mismatch: " + name)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(1 + attempt)
    require(hashed(p) == digest, "Upstream file changed: " + name)


def check_code(name):
    path = SRC / name
    require(hashed(path) == M["files"][name], name)
    return path.read_text(encoding="utf-8")


@cache
def upstream(mode):
    # Only definitions needed for the Python/CSV track. No DB, SDK, or module-level jobs.
    ns = dict(
        np=np, scipy=scipy, math=math, re=re, json=json, write_to_text=lambda *a: None
    )
    names = {
        "server/query.py": {"parse_answer_reasoning_tags", "extract_value"},
        "client/init.py": {"get_band_linear_params_d", "get_band_quadratic_params_d"},
        "client/eval.py": {
            "get_response_arrays",
            "get_response_floats",
            "get_solution_arrays",
            "get_solution_floats",
            "get_score_duple",
            "get_score_triple",
            "get_score_single",
            "get_score_array",
            "read_array",
            "read_spectrum",
            "score_response_floats_all",
            "score_response_arrays_all",
            "score_various_main",
        },
    }
    require(mode in ("original", "signed"), "Unknown scoring mode")
    for filename, keep in names.items():
        text = check_code(filename)
        tree = ast.parse(text)
        tree.body = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in keep
        ]
        # Restrict upstream Q_num loops to the requested question. Keep tolerances,
        # unit conversions, invalid handling and the numerical scorer unchanged.
        for fn in tree.body:
            if fn.name == "score_various_main":
                loops = [
                    n
                    for n in fn.body
                    if isinstance(n, ast.For)
                    and getattr(n.target, "id", None) == "Q_num"
                ]
                require(len(loops) == 34, "Unexpected evaluator structure")
                for loop in loops:
                    loop.iter = ast.Call(
                        ast.Name("selected", ast.Load()), [loop.iter], []
                    )
        exec(compile(ast.fix_missing_locations(tree), filename, "exec"), ns)
    if mode == "signed":
        # The only deviation from the upstream numerical evaluator. The file
        # has already passed the same JSON shape and number checks on both sides.
        def arrays(solution_name, response_name):
            values = json.loads(Path(response_name).read_text())["answer"]
            return ns["get_solution_arrays"](solution_name), [
                np.array(values, dtype=float)
            ]

        ns["get_response_arrays"] = arrays
    return ns


def shape(q):
    p = SRC / M["questions"][q]["solution"]
    return len(p.read_text().strip().strip("[]").split())


@cache
def port():
    return runpy.run_path(str(WORK / "harbor/q001/tests/score.py"))


def parse(raw, q):
    if not raw or len(raw) > 65536:
        return None
    try:
        x = json.loads(raw)
        if shape(q) == 1:
            return x if type(x) in (int, float) and math.isfinite(x) else None
        if not isinstance(x, list) or len(x) != shape(q):
            return None
        x = [0 if v is None or (type(v) is float and math.isnan(v)) else v for v in x]
        return (
            x if all(type(v) in (int, float) and math.isfinite(v) for v in x) else None
        )
    except (RecursionError, ValueError, OverflowError):
        return None


def score_file(q, path):
    ref = read(WORK / "harbor" / q / "tests/reference.json")
    return port()["evaluate"](path, ref)


def evaluate(q, answer):
    if answer is None:
        return {"original": None, "signed": 0.0}
    number = int(q[1:])
    with tempfile.TemporaryDirectory() as name:
        tmp = Path(name)
        for d in ["Prompts_small", "Spectra"]:
            (tmp / d).symlink_to(SRC / "client" / d, target_is_directory=True)
        save_dir = tmp / "Responses_varied"
        save_dir.mkdir()
        data = json.dumps({"answer": answer, "reasoning": ""}, allow_nan=False)
        (save_dir / f"replay-Q{number}_C_T.jsonl").write_text(data + "\n")
        results = {}
        for mode in ("original", "signed"):
            fn = upstream(mode)
            fn["selected"] = lambda seq: [number] if number in seq else []
            with chdir(tmp), np.errstate(all="ignore"), redirect_stdout(io.StringIO()):
                value = fn["score_various_main"]("replay", True, False, True)[3][
                    number - 1
                ]
            results[mode] = float(value) if math.isfinite(value) else None
        return results


def prompt(q, side):
    item = M["questions"][q]
    if side == "original":
        body = (
            (SRC / item["prompt"]).read_text().strip().replace("{num}", str(shape(q)))
        )
        names = ", ".join(f"`{Path(path).name}`" for path in item["csv"])
        kind = (
            f"a flat JSON array of {shape(q)} numbers"
            if shape(q) > 1
            else "one JSON number"
        )
        body += (
            "\n\n## Harbor submission\n\n"
            f"Use Python in the terminal. The CSV files in `/workspace` are {names}.\n"
            "Use these files if the prompt gives a conflicting count.\n"
            f"Save {kind} to `/workspace/answer.json`. Use the same units as the reference\n"
            "examples and CSV files. The file must contain only that JSON value.\n"
            "For arrays, keep every position and write `0` for any missing band value."
        )
        if VARIANT == "clarified":
            body = clarify(body)
    else:
        require(side == "harbor", "Unknown side")
        body = (WORK / "harbor" / q / "instruction.md").read_text().strip()
    return body + "\n"


def fingerprint(root):
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(
                p.relative_to(root).as_posix().encode()
                + b"\0"
                + hashlib.sha256(p.read_bytes()).digest()
            )
    return h.hexdigest()
