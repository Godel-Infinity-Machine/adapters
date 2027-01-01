## CME-SpectrumBench → Harbor Adapter

> Exploratory paired results only. Formal parity is pending maintainer review.

## Overview

This adapter converts all **190 questions** in the default-resolution Python/CSV track of [CME-SpectrumBench][paper] into standalone Harbor tasks (`q001` through `q190`). Each task supplies spectral data and asks the agent to estimate one or more physical quantities, which a separate verifier scores.

Tasks are built from the [pinned dataset][dataset] across 38 question groups with five variants each. Other input formats and resolution settings are out of scope.

## What is CME-SpectrumBench?

CME-SpectrumBench evaluates how accurately language models recover physical quantities from simulated condensed-matter spectra under varying noise and experimental conditions.

For example, Q12 provides four angle-resolved photoemission spectroscopy (ARPES) datasets along with the Fermi velocities for three of them. The agent can check its analysis on the three labeled cases before estimating the velocity for the fourth.

## Adapter Features

- The agent runs in `/workspace` with Python, NumPy, SciPy, pandas, and Matplotlib installed. No custom agent is bundled.
- The agent writes a single JSON number or a flat array of the requested length to `/workspace/answer.json`, and the verifier receives only this declared artifact.
- The verifier divides each prediction by the task's unit scale, computes its error $\delta$ against the reference, and assigns the per-entry Lorentzian reward $\sigma^2/(\sigma^2+\delta^2)$, where $\sigma$ is the task tolerance. The final score is the mean over entries in $[0, 1]$. For two- or three-entry answers, the scorer takes the best permutation; longer arrays keep their original order.

## Generated Task Structure

Each directory under `datasets/cme-spectrumbench/` contains the following files:

| Path | Purpose |
| --- | --- |
| `instruction.md` | Upstream question, CSV filenames, and submission instructions |
| `task.toml` | Question ID, dataset revision, time limits, network policy, and artifact path |
| `environment/Dockerfile`, `environment/data/` | Python environment and the CSV files for this question |
| `solution/solve.sh`, `solution/answer.json` | Oracle that copies the reference answer to the submission path |
| `tests/test.sh`, `tests/score.py`, `tests/reference.json` | Isolated verifier, scoring code, and numerical parameters |

The Docker build context excludes `solution/` and `tests/`.

## Run Evaluation / Harness

Registry publication is pending. Once published, the registry command will use the assigned namespace in `harbor run -d <organization>/cme-spectrumbench -a oracle`.

For local evaluation, generate the tasks as shown below, then run these commands from the adapters repository root:

```bash
harbor trial start -p datasets/cme-spectrumbench/q012 -a oracle
harbor run -c src/cme-spectrumbench/run_cme-spectrumbench.yaml
harbor run -p datasets/cme-spectrumbench -a nop
```

The YAML runs the Oracle once per task with four concurrent Docker trials. [Docker validation][controls] on [adapter revision 1244f5d8][revision] used Harbor 0.31.0, Docker 28.0.4, and Ubuntu 24.04. All 13 unit tests passed.

| Control | Trials | Mean reward | Errors | Retries |
| --- | ---: | ---: | ---: | ---: |
| Reference-answer Oracle | 190/190 | 1.000 | 0 | 0 |
| NOP | 190/190 | 0.000 | 0 | 0 |

These [controls][trials] verify reference scoring and missing-submission handling; the Oracle has access to the answer key.

## Usage: Create Task Directories

From the adapters repository root, generate either the full track or the five questions used in the blind check:

```bash
uv run --project src/cme-spectrumbench cme-spectrumbench --split full --output-dir datasets/cme-spectrumbench
uv run --project src/cme-spectrumbench cme-spectrumbench --task-ids q001 q012 q037 q126 q190 --output-dir datasets/cme-five
```

Pass `--source-dir /path/to/CMESpectrumBench` to use a local copy containing `client/`; otherwise the generator caches downloads under `~/.cache/cme-spectrumbench/<revision>/`. Existing tasks are skipped unless `--overwrite` is set. Use `--split full` for the 190-question comparison (`--split parity` selects an older 19-question pilot).

## Comparison with Original Benchmark (Parity)

**Status.** The results below come from a self-funded five-pair blind check and one full paired round on the contributor's fork. Maintainers have yet to confirm the protocol or whether this round counts toward formal parity. Because only one full run was completed per side, sample SEM and run-range overlap cannot be evaluated yet.

**Paired setup.** Both sides used Docker, [Harbor runtime 974b8743][runtime], stock Codex CLI 0.177.4, and the direct DeepSeek API (`deepseek-flash`, Code Mode, high reasoning effort) with web search disabled. Note that the `deepseek-flash` alias does not pin a fixed model snapshot. Here, *blind* means the agent saw the original prompt examples while having no access to the target answer, verifier, or score during the trial.

| Side | Execution path |
| --- | --- |
| Original | The [bridge][runners] runs Codex on independently prepared upstream CSVs outside Harbor `Trial`. |
| Harbor | The [same runner][runners] runs the generated task through Harbor `Trial` and checks the verifier reward against the signed upstream calculation. |

**Reproduction scripts.** The [five-pair workflow][five-workflow] and [full-round workflow][full-workflow] record the runtime environments and time limits. The [preparation script][prepare] builds both input sets, and the [runner][runners] implements `original()` and `harbor()` with shared [file instructions][wording] and signed-number scoring. The [checkpoint code][checkpoints] logs file state independently of the final reward. These scripts document the historical runs and include execution guards specific to the fork.

### Five-pair blind check (900 s hard limit)

The [blind check][five-run] produced **8/10 valid submissions** by the deadline, short of the suggested 9/10 threshold. Rewards matched on all four completed pairs. Times are elapsed agent seconds, and `-` denotes an unscored timeout.

| Question | Original time (s) | Original reward | Harbor time (s) | Harbor reward |
| --- | ---: | ---: | ---: | ---: |
| Q1 | 60.2 | 1.0000 | 95.7 | 1.0000 |
| Q12 | 194.8 | 1.0000 | 239.8 | 1.0000 |
| Q37 | 307.0 | 0.9985 | 302.2 | 0.9985 |
| Q126 | Timeout | - | Timeout | - |
| Q190 | 352.0 | 0.9926 | 201.5 | 0.9926 |

[Q126 Harbor][late] narrowly missed the cutoff: the file was still absent at 900.25 s, and the response issuing the save command finished around 900.47 s (exact write time unknown). A file recovered afterward scored **0.9832** offline and was excluded from on-time results. Q126 Original had no recoverable submission.

### Round 1 (1,800 s hard limit)

The [first 15 pairs][gate] produced 28/30 valid submissions by the deadline and are counted once in the full round. The five questions above were re-run from scratch, reaching **9/10 valid files at 900 s** and **10/10 by 1,800 s**; Q126 Original finished at 568.8 s (reward 0.4744) and Harbor at 1,052.3 s (reward 0.8438).

The [final audit][audit] covers **190 pairs with one retained trial per side** (380 records). A valid file satisfies the required submission format regardless of its numerical score.

| Agent time | Original valid / 190 | Harbor valid / 190 | Valid files / 380 | Both valid / 190 pairs |
| --- | ---: | ---: | ---: | ---: |
| 900 s checkpoint | 121 | 120 | 241 (63.42%) | 102 |
| 1,200 s checkpoint | 143 | 142 | 285 (75.00%) | 131 |
| 1,500 s checkpoint | 156 | 159 | 315 (82.89%) | 146 |
| 1,800 s hard limit | 168 | 167 | 335 (88.16%) | 157 |

Checkpoint rows reflect the last file check at or before each timestamp (or the final file if the trial had already ended). Active trials continued running up to the 1,800 s hard limit, which was the only enforced deadline in this round, so a file present at an earlier checkpoint could still be overwritten before completion.

In total, **45 trials timed out** (22 Original and 23 Harbor). Both sides submitted on 157 questions, Original alone on 11, Harbor alone on 10, and neither on 12.

| Treatment of timeouts | Pairs | Original mean | Harbor mean | Paired MSE |
| --- | ---: | ---: | ---: | ---: |
| Both sides submitted on time | 157 | 0.7518 | 0.7777 | 0.0611 |
| Assign zero to timeouts | 190 | 0.6423 | 0.6635 | 0.0761 |

Leaving timeouts unscored (first row) can skew the mean toward easier questions; assigning zero to timeouts (second row) serves as a sensitivity check. Paired MSE averages the squared difference between Original and Harbor rewards across the listed pairs.

## Notes & Caveats

- **Prompts.** The adapter preserves the upstream "Print ONLY" instruction, fills the `{num}` placeholder, and lists the actual CSV filenames (E2–E4 provide two files even though the prompt text mentions four). Both diagnostic paths added a plain clarification that only the saved file is graded, while the PR template defaults to 900 s and omits that addition. Neither diagnostic used a starter script, reminders, a request cap, or a forced final turn.
- **Answer extraction.** When tool calls run out, the upstream Qwen-Agent falls back to parsing the first number from the last tool output (such as `1.0`). Requiring `/workspace/answer.json` prevents grading stray numbers from intermediate tool output. The paired comparison keeps the submission rule and agent identical on both sides, without reproducing the published Qwen-Agent end to end.
- **Signed values.** The `isdigit()` filter in the upstream array parser (`client/eval.py`) discards entire negative values and numbers written in scientific notation. This affects Q126–Q130. Both sides of the paired evaluation preserve these values. Across [570 numerical checks][scores], the maximum absolute difference against upstream scoring with signed parsing was at most 1.12 × 10⁻¹⁶.
- **Missing bands.** The adapter encodes missing reference bands as zero, asks for zero on missing predictions, and maps array `null` or `NaN` entries to zero in place. [Forty checks][missing] covered 20 questions. Because this rule is stated explicitly in the prompt, scores on B4 and C are not directly comparable to published figures.
- **Baselines.** [Simple constant predictions][baselines] score well under the upstream metric: all-zero answers reach about 0.60 on Q36–Q40, and a constant energy of 9,000 (the midpoint) scores 1.0 on Q141–Q145.
- **Recovery.** One round spans the [initial run][initial], [continuation][continuation], [recovery][recovery], and [Q91 replacement][q91]. Interrupted Original attempts for Q72, Q94, and Q91 were excluded and replaced once each. For Q91, message hashes differed across sides solely because of the UTC date in the Codex context (verified by reproducing both hashes). Q63 Original remains a timeout. Zero HTTP 429 responses occurred across the 380 retained trials.

## Installation / Prerequisites

Requires Python 3.12+, `uv`, a separately installed Harbor CLI, and Docker with Compose. Task generation needs either access to the [pinned Hugging Face dataset][dataset] or a local copy, and image builds may require network access to install packages. The environment permits public networking during setup, while the agent and separate verifier specify `no-network`. During the paired runs, the agent was permitted to reach the inference endpoint.

## Troubleshooting

- **Missing source file.** Check `client/Prompts_varied/`, `client/Prompts_small/`, and `client/Data_csv/`. Fermi-velocity tasks also require `*_k.txt` and `*_E.txt` in `client/Spectra/` to compute tolerances during generation.
- **Unexpected zero.** Verify that `/workspace/answer.json` is a regular file no larger than 65,536 bytes. Missing files, invalid JSON, or mismatched array shapes after a normal return receive zero. A scorer failure clears stale rewards and surfaces as a verification error.
- **Network setup fails.** Use a backend that supports separate verifiers and network policy changes between setup and execution. A reviewer encountered this limitation with Docker on their Mac and identified the same limitation for Runloop and Blaxel by inspecting Harbor’s code. Default agent and verifier timeouts are 900 s and 60 s.

## Citation

Please cite the [original paper][paper] and credit the [dataset][dataset] under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

```bibtex
@misc{wong2026cmespectrumbench,
  title = {{CME-SpectrumBench}: Can {LLMs} Analyze Condensed Matter Spectral Data?},
  author = {Wong, Jin Gene and Midha, Anjney and Tennyson, Joseph Mathew and
            Chiang, Wei-Lin and Stoica, Ion and Shen, Zhi-Xun},
  year = {2026},
  eprint = {2610.24304},
  archivePrefix = {arXiv},
  url = {https://arxiv.org/abs/2610.24304}
}
```

## Authors & Contributions

The [CME-SpectrumBench authors][paper] created the benchmark, dataset, and original evaluation. [Godel-Infinity-Machine][contributor] implemented the Harbor adapter, isolated verifier, and paired evaluation scripts for [PR #151][pr].

## Acknowledgement

Thanks to the benchmark authors for releasing the data and evaluation code, and to Chen-Yang Su, Xiangnan He, and @jingjia-peng for reviewing the adapter.

[paper]: https://arxiv.org/abs/2610.24304
[dataset]: https://huggingface.co/datasets/jingene/CMESpectrumBench/tree/93bfc26f6e84f16869fbab9a85aa8a75604cf994
[controls]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52684448512
[revision]: https://github.com/Godel-Infinity-Machine/adapters/commit/1244f5d8665805c826028721a46f77839e38a452
[trials]: https://github.com/Godel-Infinity-Machine/adapters/blob/a838e0c57a08080ebf915bed53e4a92949a8581f/evidence/docker-52684448512/trials.csv
[scores]: https://github.com/Godel-Infinity-Machine/adapters/blob/a838e0c57a08080ebf915bed53e4a92949a8581f/evidence/docker-52684448512/score-comparison.csv
[missing]: https://github.com/Godel-Infinity-Machine/adapters/blob/a838e0c57a08080ebf915bed53e4a92949a8581f/evidence/docker-52684448512/missing-values.csv
[baselines]: https://github.com/Godel-Infinity-Machine/adapters/blob/a838e0c57a08080ebf915bed53e4a92949a8581f/evidence/docker-52684448512/baseline.csv
[runtime]: https://github.com/harbor-framework/harbor/commit/974b8743b00bfc78c0d733748bd516eb9d56d9de
[five-workflow]: https://github.com/Godel-Infinity-Machine/adapters/blob/db945933b6aafe91629b67e86cd3bd14bbc43ff3/.github/workflows/cme-five.yml
[full-workflow]: https://github.com/Godel-Infinity-Machine/adapters/blob/7771d630d5adbf4bb5a9dad036e67f171e45c44e/.github/workflows/cme-round-one.yml
[prepare]: https://github.com/Godel-Infinity-Machine/adapters/blob/7771d630d5adbf4bb5a9dad036e67f171e45c44e/ci/cme-five/prepare.py
[runners]: https://github.com/Godel-Infinity-Machine/adapters/blob/7771d630d5adbf4bb5a9dad036e67f171e45c44e/ci/cme-five/pairs.py
[wording]: https://github.com/Godel-Infinity-Machine/adapters/blob/7771d630d5adbf4bb5a9dad036e67f171e45c44e/ci/cme-five/wording.py
[checkpoints]: https://github.com/Godel-Infinity-Machine/adapters/blob/6aff82d53172d5bc594ba26f6f54470e8f81aab6/ci/cme-five/round_one.py
[five-run]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52928028144
[late]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52928028144/job/163863742101
[gate]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52978632062/job/164082217641
[audit]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/53085605855/job/164385134811
[initial]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/52978632062
[continuation]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/53025978391
[recovery]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/53038708047
[q91]: https://github.com/Godel-Infinity-Machine/adapters/actions/runs/53083197606
[contributor]: https://github.com/Godel-Infinity-Machine
[pr]: https://github.com/harbor-index/adapters/pull/151
