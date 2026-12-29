## CME-SpectrumBench · PR #151 · Docker

Adapter `e0af83a0c85763fc6688778ad60d28bdb3f29365` · Harbor 0.31.0 · Ubuntu 24.04

| Agent | Trials | Mean reward | Errors | Retries |
|---|---:|---:|---:|---:|
| oracle | 190 | 1.000 | 0 | 0 |
| nop | 190 | 0.000 | 0 | 0 |

All task IDs and checksums matched across both controls. Smoke tests excluded.

[GitHub Actions run](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52581088371) · [Summary job](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52581088371/job/162709594199) · [Checkout at the adapter revision](https://github.com/Godel-Infinity-Machine/adapters/blob/fd0eea1ab90ca10af7f3ddeb6ea523305b5567dd/ci/cme/action.yml) · [CI verification script](https://github.com/Godel-Infinity-Machine/adapters/blob/fd0eea1ab90ca10af7f3ddeb6ea523305b5567dd/ci/cme/controls.py)

The workflow ran at `fd0eea1a` on the dedicated CI branch and checked out adapter `e0af83a0` for each test job. Docker 28.0.4 ran both controls with separate verifiers. The 12 unit tests and the preflight on Q001, Q012, Q037, Q126 and Q190 passed. The table includes only the four full-run shards.

- [CI trial pairs](trials.csv) contains the original summary CSV, one row per question.
- [Trial audit](trial-audit.csv) shows the 380 individual trial records. NOP leaves the answer file absent by design. The `failed` collection status describes the absent file. All NOP rewards were valid zeros.
- [Terminal screenshot](oracle.png) and [output](recheck.txt) show the offline recheck of the [six GitHub Actions archives](archives.json). The recheck compared all Oracle answer files against reference files generated at the same revision.
- [Numerical checks](score-comparison.csv) compare each reference, offset and reversal against upstream numerical scoring with signed arrays. The last column shows scores from the unchanged upstream array reader for the reference probes.
- [Missing-value checks](missing-values.csv) cover null and NaN entries for the 20 affected questions.

These are deterministic controls. They do not measure model parity.
