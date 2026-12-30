## CME-SpectrumBench · PR #151 · Docker

Adapter `1244f5d8665805c826028721a46f77839e38a452` · Harbor 0.31.0 · Ubuntu 24.04

| Agent | Trials | Mean reward | Errors | Retries |
|---|---:|---:|---:|---:|
| oracle | 190 | 1.000 | 0 | 0 |
| nop | 190 | 0.000 | 0 | 0 |

All task IDs and checksums matched across both controls. Smoke tests excluded.

[Actions run](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52684448512) · [Summary](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52684448512/job/163056435334) · [Preflight](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52684448512/job/163046114693) · [Pinned checkout](https://github.com/Godel-Infinity-Machine/adapters/blob/1a1b8e547dddb69a6df6be802041acbf8ee1e043/ci/cme/action.yml) · [Checks](https://github.com/Godel-Infinity-Machine/adapters/blob/1a1b8e547dddb69a6df6be802041acbf8ee1e043/ci/cme/controls.py)

The workflow at `1a1b8e54` checked out adapter `1244f5d8`. All four shards used Docker 28.0.4, Harbor 0.31.0 and a separate verifier. Only those shards count in the table above. These are deterministic controls.

- [Task pairs](trials.csv) and [individual records](trial-audit.csv) cover 380 trials. For NOP, collection of the absent answer is marked `failed` and the verifier correctly returns zero.
- [Terminal screenshot](oracle.png) and [output](recheck.txt) show an offline recheck of [six Actions archives](archives.json), including per-task checksums, verifier mode, submitted Oracle files, rewards, errors and retries.

### Review regressions

All 13 unit tests passed. The preflight ran Q1, Q12, Q37, Q126 and Q190 once for each control. Four extra Q1 checks used disposable copies and are excluded from the table.

| Q1 check | Observed result |
| --- | --- |
| Codex and Claude Code, each with `--install-only` | Both installed. No inference. |
| Malformed submission | Reward 0, no exception |
| Damaged reference | `RewardFileNotFoundError`, no reward file |

Task setup uses `public`. The agent and verifier phases specify `no-network`. Harbor may allow an agent's configured inference host. Installation alone does not test model behavior.

### Scoring checks

[570 numerical comparisons](score-comparison.csv) cover reference, +1.375 sigma and reversed inputs for every question. Maximum absolute difference against upstream numerical functions with signed arrays was 1.12e-16 or less. With the unmodified upstream reader, the reference fails on Q126–130. All [40 null and NaN probes](missing-values.csv) matched on the 20 affected questions.

[Constant-answer checks](baseline.csv) reproduce the upstream behavior on Q36–40 (about 0.60 for all zeros) and Q141–145 (1.0 for the middle energy row). Explicitly requesting zero in missing band positions changes the B4 and C instructions, so results are not directly comparable with published scores.

### Historical pilot diagnostics

[December 25 log summary](pilot.csv) includes the [10 smoke trials](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/51692454360) and [114 trials on 19 tasks](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/51693442103). The [old bridge](https://github.com/Godel-Infinity-Machine/adapters/blob/12e64ce12c27dae9eb00f04d6d33e4fff2e8f868/ci/cme-parity/bridge.py#L236-L254) removed tools and forced a final response on call 12. All 124 trials reached that call. Both pilots are excluded from formal parity.

For the 57 original-side trials in the larger pilot, the CSV lists the Qwen-Agent prompt token counts. In 32 cases the final three or more increments were equal. Equal sizes cannot establish whether the same tool inputs or outputs recurred. The archived traces are encrypted and were not inspected in plaintext.

### Offline Qwen-Agent smoke test

A [separate Docker check](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52685938535/job/163050931622) at [2b548c46](https://github.com/Godel-Infinity-Machine/adapters/tree/2b548c469bf70cb4d3d78d5034a4806824bacb9c/ci/cme-offline) used scripted responses, with no provider credentials or model calls. The original and Harbor paths used matching instructions and Docker build inputs for all 190 tasks. On Q126, both ran the Python interpreter twice, wrote byte-identical signed JSON files and produced identical scores. The fixture deliberately returned different numbers in the final text. Neither path used them for scoring.

Additional scripted tests covered early stopping, stopping on the last allowed call, and repeating a tool through the cap at both 12 and 20 calls. Tool arguments and outputs were checked separately. These tests verify the bridge and cannot establish how the live model will behave.
