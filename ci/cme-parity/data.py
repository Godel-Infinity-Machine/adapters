"""Recreate the parity subset and use the actual pinned upstream scoring functions."""

import ast
import hashlib
import io
import json
import math
import re
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, redirect_stdout
from functools import cache
from pathlib import Path
from urllib.request import urlopen
import numpy as np
import scipy.special

BASE = Path(__file__).resolve().parent
SRC = BASE / "source"
WORK = BASE / "work"
M = json.loads((BASE / "sources.json").read_text())
SUBSET = list(M["questions"])
SMOKE = ["q001", "q012", "q037", "q126", "q190"]
REV = "93bfc26f6e84f16869fbab9a85aa8a75604cf994"
PR = "d1d0ab6f2097f58c1506f560b2c676a4060a1511"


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
    require(mode in ("original", "minus"), "Unknown scoring mode")
    for filename, keep in names.items():
        text = check_code(filename)
        if mode == "minus" and filename == "client/eval.py":
            lines = text.splitlines(keepends=True)
            require("if val.replace(" in lines[381], "Unexpected E3 predicate")
            lines[381] = lines[381].replace(
                "if val.replace(", "if val.removeprefix('-').replace("
            )
            text = "".join(lines)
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
    return ns


def shape(q):
    p = SRC / M["questions"][q]["solution"]
    return len(p.read_text().strip().strip("[]").split())


def extract(text, q):
    try:
        n = shape(q)
        v = upstream("original")["extract_value"](text, n if n > 1 else 0)["answer"]
        values = v if isinstance(v, list) else [v]
        if any(i is None or not math.isfinite(i) for i in values):
            return None
        return v
    except (ValueError, OverflowError, TypeError):
        return None


def evaluate(q, answer):
    if answer is None:
        return {"original": 0.0, "minus": 0.0}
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
        for mode in ("original", "minus"):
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
            (SRC / item["prompt"])
            .read_text(encoding="utf-8")
            .strip()
            .replace("{num}", str(shape(q)))
        )
    else:
        # The host bridge writes the submission file for the assistant.
        body = (
            (WORK / "harbor" / q / "instruction.md")
            .read_text(encoding="utf-8")
            .split("## Harbor submission")[0]
            .strip()
        )
    files = "\n".join("File: /workspace/" + Path(x).name for x in item["csv"])
    return files + "\n\n" + body


def prepare():
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(obtain, M["files"]))
    sys.path.insert(0, str(SRC / "adapter"))
    from cme_spectrumbench.adapter import CMESpectrumBenchAdapter

    WORK.mkdir(exist_ok=True)
    dest = WORK / "harbor"
    CMESpectrumBenchAdapter(dest, source_dir=SRC, split="parity", overwrite=True).run()
    require(sorted(p.name for p in dest.iterdir()) == SUBSET, "Split mismatch")
    for q in SUBSET:
        t = dest / q
        require(prompt(q, "original") == prompt(q, "harbor"), f"Prompt differs: {q}")
        original = WORK / "original" / q
        if original.exists():
            shutil.rmtree(original)
        (original / "data").mkdir(parents=True)
        for path in M["questions"][q]["csv"]:
            shutil.copyfile(SRC / path, original / "data" / Path(path).name)
        env = t / "environment"
        build = (env / "Dockerfile").read_text()
        require(build.count("COPY data/") == 1, "Unexpected image")
        build = build.replace(
            "COPY data/", (BASE / "layer.txt").read_text() + "\nCOPY data/"
        )
        for d in (env, original):
            (d / "Dockerfile").write_text(
                build
                + "\nRUN chown analyst:analyst /workspace && chmod 0644 /opt/cme/kernel.py /workspace/*.csv\n"
            )
            (d / "docker-compose.yaml").write_text(
                "services:\n  main:\n    network_mode: none\n    security_opt: [no-new-privileges:true]\n    pids_limit: 256\n"
            )
            for item in ("kernel.py", "kernel.lock"):
                shutil.copyfile(BASE / item, d / item)
        require(
            fingerprint(env) == fingerprint(original),
            q + " Docker contexts are different",
        )
    print("PASS: all 19 question prompts and Docker contexts match. No model calls.")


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


if __name__ == "__main__":
    prepare()
