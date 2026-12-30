"""Independent replay of synthetic files against pinned upstream numerical functions."""

import csv
import json
import math
import tempfile
from pathlib import Path

from data import SUBSET, WORK, evaluate, read, require, score_file, parse


def main():
    out = WORK / "numerical"
    out.mkdir(exist_ok=True)
    require(len(SUBSET) == 190, "Requires CME_TASKS=190")
    comparisons = []
    missing = []
    baseline = []
    with tempfile.TemporaryDirectory() as folder:
        answer = Path(folder) / "answer.json"

        def probe(q, val):
            raw = json.dumps(val).encode()
            answer.write_bytes(raw)
            score = score_file(q, answer)
            check = evaluate(q, parse(raw, q))
            require(math.isclose(score, check["signed"], abs_tol=1e-12, rel_tol=0), q)
            return score, check["signed"], check["original"]

        for q in SUBSET:
            task = WORK / "harbor" / q
            solution = read(task / "solution/answer.json")
            ref = read(task / "tests/reference.json")
            vector = isinstance(solution, list)
            offset = ref["sigma"] * ref["scale"] * 1.375
            for label, value in [
                ("oracle", solution),
                (
                    "offset",
                    [v + offset for v in solution] if vector else solution + offset,
                ),
                ("reverse", solution[::-1] if vector else solution),
            ]:
                actual, signed, legacy = probe(q, value)
                comparisons.append(
                    [
                        q,
                        label,
                        actual,
                        signed,
                        abs(actual - signed),
                        legacy if label == "oracle" else "",
                    ]
                )
            if vector and 0.0 in solution:
                for label, sub in (("null", None), ("NaN", float("nan"))):
                    actual, signed, _ = probe(
                        q, [sub if v == 0.0 else v for v in solution]
                    )
                    require(actual == signed == 1, q)
                    missing.append([q, label, solution.count(0.0), actual, signed])
            i = int(q[1:])
            if 36 <= i <= 40:
                answer.write_text(json.dumps([0] * len(solution)))
                baseline.append([q, "all zeros", 0, score_file(q, answer)])
            if 141 <= i <= 145:
                f = next((task / "environment/data").glob("F2d*.csv"))
                with f.open() as stream:
                    axis = [float(r[0]) for r in list(csv.reader(stream))[1:]]
                x = axis[len(axis) // 2]
                answer.write_text(json.dumps(x))
                baseline.append([q, "central energy row", x, score_file(q, answer)])
    require(
        len(comparisons) == 570 and len(missing) == 40 and len(baseline) == 10,
        "Coverage",
    )
    for name, cols, rows in (
        (
            "score-comparison",
            "task,probe,adapter,upstream_signed,absolute_difference,legacy_oracle",
            comparisons,
        ),
        ("missing-values", "task,probe,positions,adapter,upstream_signed", missing),
        ("baseline", "task,constant_rule,submission_value,reward", baseline),
    ):
        with (out / (name + ".csv")).open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols.split(","))
            w.writerows(rows)
    print(
        "Signed numerical probes:",
        len(comparisons),
        "max abs delta",
        max(r[4] for r in comparisons),
    )
    print(
        "Unmodified oracle mismatches:",
        [r[0] for r in comparisons if r[1] == "oracle" and r[-1] != 1],
    )
    print("Null/NaN probes:", len(missing))
    print("Constant baselines:", baseline)


if __name__ == "__main__":
    main()
