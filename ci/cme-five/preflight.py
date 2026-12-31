"""Validate all 190 pairs locally, without an agent, provider key or model requests."""

import csv
import io
import os
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import data as d
from prepare import prepare_selected


def check_csv():
    refs = [f for row in d.M["questions"].values() for f in row["csv"]]
    files = set(refs)
    d.require(files == {f for f in d.M["files"] if f.endswith(".csv")}, "CSV coverage")
    for name in sorted(files):
        with (d.SRC / name).open(newline="") as source:
            rows = list(csv.reader(source, strict=True))
        d.require(len(rows) > 1 and rows[0] and all(len(row) == len(rows[0]) for row in rows),
                  f"Empty or ragged CSV: {name}")
    print(f"CSV files: {len(files)}, references: {len(refs)}")


def check_cold(q, expected):
    # Start empty and materialize only the files requested by the real selector.
    cache, verify_file = d.SRC, d.obtain

    def copy_pinned(name):
        target = d.SRC / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(cache / name, target)
        verify_file(name)

    with TemporaryDirectory() as tmp, patch.object(d, "SRC", Path(tmp) / "source"), \
            patch.object(d, "WORK", Path(tmp) / "prepared"), patch.object(d, "obtain", copy_pinned), \
            patch.object(sys, "path", sys.path.copy()), redirect_stdout(io.StringIO()):
        d.port.cache_clear()
        actual = prepare_selected([q])
        d.require(set(actual) == {"q001", q}, f"{q}: unexpected task selection")
        d.require(actual[q] == expected, f"{q}: per-question preparation differs")
        return len(list((d.SRC / "client/Spectra").glob("*.txt")))


def main():
    d.require(os.getenv("CME_ALLOW_DOWNLOAD") != "1", "Disable downloads after staging")
    before = d.read(d.BASE / "sources.json")
    for name in before["files"]:
        d.obtain(name)
    check_csv()
    full = prepare_selected(d.SUBSET)
    d.require(set(full) == set(before["generated"]) and len(full) == 190, "Task coverage")
    counts = []
    for q in sorted(full):
        counts.append(check_cold(q, full[q]))
    d.port.cache_clear()
    d.require(d.M == before and sorted(full) == d.SUBSET, "Global manifest was modified")
    d.require(counts.count(3) == 15 and counts.count(0) == 175, "Wrong spectra coverage")
    print("PASS 190/190 cold pairs, 15/15 spectral triplets, identical CSV contexts, "
          "prompts and base fingerprints. Both signed reference scores equal 1 for every task.")


if __name__ == "__main__":
    main()
