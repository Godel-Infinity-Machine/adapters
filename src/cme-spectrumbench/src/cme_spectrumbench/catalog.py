"""Default-resolution CSV track in client/ask.py question order (Q1–Q190)."""

import math
from dataclasses import dataclass
from pathlib import Path

GROUPS = [
    "A1",
    "B1",
    "B1_vF",
    "B2",
    "B2_vF",
    "B3",
    "B3_vF",
    "B4",
    "B4_bbE",
    "B5",
    "B6",
    "C1",
    "C2",
    "C3",
    "C4",
    "C5",
    "D1_L05",
    "D1_L075",
    "D1_L1",
    "D1_L2",
    "D1_L5",
    "D2",
    "D3",
    "E1",
    "E2",
    "E3",
    "E4",
    "F1",
    "F2",
    "F3",
    "F4",
    "G1",
    "G2",
    "G3",
    "G4",
    "G5",
    "G6",
    "G7",
]

# Proposed 10% subset. Cover all seven families, all five variation levels,
# signed answers, vF, band bottom, two/three-band and long-vector scoring.
PARITY = (
    1,
    9,
    12,
    25,
    33,
    37,
    44,
    55,
    56,
    73,
    87,
    109,
    113,
    120,
    126,
    137,
    154,
    163,
    190,
)


def numbers(path: Path) -> list[float]:
    # The upstream reference reader maps missing band positions to zero.
    text = path.read_text().strip().strip("[]").replace("nan", "0")
    return [float(token) for token in text.split()]


@dataclass(frozen=True)
class Question:
    number: int

    @property
    def task_id(self) -> str:
        return f"q{self.number:03d}"

    @property
    def group(self) -> str:
        return GROUPS[(self.number - 1) // 5]

    @property
    def category(self) -> str:
        return self.group[:2]

    @property
    def variant(self) -> str:
        i = (self.number - 1) % 5
        if self.group == "A1":
            return f"r75_n{20 * i}"
        if self.group[0] in "FG":
            return f"r75_e{10 * (i + 1)}"
        if self.group.startswith("C"):
            return f"r100_n{5 * i}"
        resolution = {"E1": 80, "E2": 110, "E3": 110, "E4": 110}.get(self.category, 100)
        return f"r{resolution}_n{10 * i}"

    @property
    def csv_files(self) -> list[str]:
        cat = self.category
        stem = f"client/Data_csv/Plots/{cat}/{cat}"
        letters = "ab" if cat in ("E2", "E3", "E4") else "abcd"
        width = self.group[2:] if cat == "D1" else ""
        files = [f"{stem}{letter}{width}_{self.variant}.csv" for letter in letters]
        if self.group in ("B1", "B2", "B3", "B4") or cat[0] in "CG":
            files.extend(f"{stem}{letter}.csv" for letter in "abc")
        return files

    @property
    def prompt(self) -> str:
        return f"client/Prompts_varied/{self.category}/{self.group}_{self.variant}_C_T_Q.txt"

    @property
    def solution(self) -> str:
        name = "D1" if self.category == "D1" else self.group
        return f"client/Prompts_small/{self.category}/{name}_S.txt"

    @property
    def axes(self) -> list[str]:
        if not self.group.endswith("_vF"):
            return []
        return [
            f"client/Spectra/{self.category}_{self.variant}_{axis}.txt"
            for axis in ("k", "E")
        ]

    def files(self) -> list[str]:
        return [self.prompt, self.solution, *self.axes, *self.csv_files]

    def parameters(self, root: Path, value: float) -> tuple[float, float]:
        """Return native sigma and response unit multiplier from eval.score_various_main."""
        if self.axes:
            k, energy = [numbers(root / path) for path in self.axes]
            k = k[1:]  # match read_array(...)[1:] in upstream eval.py
            # Reproduce the asymmetric powers in the published vF formula.
            variance = (0.005 / (max(k) - min(k))) ** 2 + 0.003 / (
                max(energy) - min(energy)
            ) ** 2
            return abs(value) * math.sqrt(variance), 0.1
        if self.group == "B4":
            return 0.005, 1000.0
        if self.group in ("B1", "B2", "B3") or self.group.startswith("C"):
            return 0.005, 10000.0
        if self.group.startswith("D"):
            return 0.003 * 3, 1000.0
        if self.group.startswith("E"):
            return 0.01, 1.0
        return 0.003, 1000.0
