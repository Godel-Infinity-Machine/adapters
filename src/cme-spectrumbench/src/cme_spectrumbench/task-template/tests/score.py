"""Lorentzian reward for one answer, following client/eval.py (code + tabular)."""

import json
import math
import os
import stat
import sys
from itertools import permutations
from pathlib import Path


def read_answer(path: Path):
    # Do not follow a symlink into tests/ or block on a named pipe.
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None
        data = f.read(65537)
        if len(data) > 65536:
            return None
        return json.loads(data)


def score(answer, values, sigma, scale):
    if len(values) == 1:
        answer = [answer]
    if not isinstance(answer, list) or len(answer) != len(values):
        return 0.0
    if len(values) > 1:
        # Upstream extract_value converts NaN to null in arrays, then
        # get_response_arrays scores null as zero without dropping positions.
        answer = [
            0.0 if v is None or (isinstance(v, float) and math.isnan(v)) else v
            for v in answer
        ]
    if not all(type(v) in (int, float) and math.isfinite(v) for v in answer):
        return 0.0
    predicted = [v / scale for v in answer]
    # Upstream treats the two- and three-band solutions as unordered sets.
    options = permutations(predicted) if len(values) in (2, 3) else [predicted]
    width = sigma * sigma

    def reward(candidate):
        errors = (a - b for a, b in zip(values, candidate, strict=True))
        return sum(width / (delta * delta + width) for delta in errors) / len(values)

    return max(reward(candidate) for candidate in options)


def evaluate(path: Path, reference: dict) -> float:
    try:
        return score(read_answer(path), **reference)
    except (OSError, ValueError, OverflowError, RecursionError):
        return 0.0


if __name__ == "__main__":
    reference = json.loads(Path(__file__).with_name("reference.json").read_text())
    print(evaluate(Path(sys.argv[1]), reference))
