## CME-SpectrumBench · bp-001519

[Discord proposal (Lily)](https://discord.com/channels/1360039261361012928/1369824642545750178/1585766126586040491) · [Paper](https://arxiv.org/abs/2610.24304) · [Pinned dataset and code](https://huggingface.co/datasets/jingene/CMESpectrumBench/tree/93bfc26f6e84f16869fbab9a85aa8a75604cf994)

This adapter covers all 190 default-resolution Python/CSV questions. It preserves the original inputs, fills the array-length placeholder and adds JSON file submission instructions. The reference-answer oracle and verifier stay outside the image build context.

## Checks

[Docker verification](https://github.com/Godel-Infinity-Machine/adapters/actions/runs/51677061388) passed on Ubuntu 24.04 with Harbor 0.31.0 and Docker 28.0.4 at [d1d0ab6f](https://github.com/Godel-Infinity-Machine/adapters/commit/d1d0ab6f2097f58c1506f560b2c676a4060a1511). Four shards covered all 190 questions per agent. The five-question preflight is excluded.

| Agent | Trials | Mean reward | Errors | Retries |
| --- | ---: | ---: | ---: | ---: |
| Oracle | 190 | 1.000 | 0 | 0 |
| NOP | 190 | 0.000 | 0 | 0 |

![Terminal verification of the four Docker job archives](https://raw.githubusercontent.com/Godel-Infinity-Machine/adapters/71b6cd0f19daf5014abc926843113e2b5ef8e5fe/evidence/docker-51677061388/oracle.png)

[Results](https://github.com/Godel-Infinity-Machine/adapters/blob/71b6cd0f19daf5014abc926843113e2b5ef8e5fe/evidence/docker-51677061388/results.md) · [Per-task rewards](https://github.com/Godel-Infinity-Machine/adapters/blob/71b6cd0f19daf5014abc926843113e2b5ef8e5fe/evidence/docker-51677061388/trials.csv) · [Original job archives and verification script](https://github.com/Godel-Infinity-Machine/adapters/tree/71b6cd0f19daf5014abc926843113e2b5ef8e5fe/evidence/docker-51677061388) · [Scoring checks](https://github.com/Godel-Infinity-Machine/adapters/blob/ec224b93b772dc165ada59de077b97ea78fbd34d/evidence/score-comparison.csv)

All 380 rewards and task checksums match the [local controls](https://github.com/Godel-Infinity-Machine/adapters/blob/ec224b93b772dc165ada59de077b97ea78fbd34d/evidence/trials.csv). All eight unit tests passed. All prompts and CSV sets match the upstream loader. No model calls were made.

**Scoring question.** The upstream JSONL array parser filters out negative values, so five E3 references (Q126–130) score zero. The adapter reads signed JSON numbers. Against the original numerical scoring functions with signed arrays, all 570 reference, offset and reversal checks agreed within 3e-17. Would you approve signed parsing on both sides for parity?

## Proposed parity plan

- Use the upstream Qwen-Agent Python interpreter path with `qwen-agent==0.0.34` and DeepSeek V4.1 Flash (`deepseek-flash`, proposed snapshot `DeepSeek-V4.1-Flash-1214`). Please confirm the model ID and the same provider integration on both sides.
- Match prompts, data, image, Python tools, non-thinking mode, temperature 0, 8,192 output tokens per turn, 12 turns and a 900-second task timeout.
- `--split parity` selects 19 questions across A–G and all five variation levels. Q1, 9, 12, 25, 33, 37, 44, 55, 56, 73, 87, 109, 113, 120, 126, 137, 154, 163 and 190.
- After approval, smoke-test Q1, 12, 37, 126 and 190 once per side. Then interleave three full subset runs per side. Compare mean Lorentzian reward ± sample SEM, range overlap and paired question-level MSE.
- **Estimated API cost of $1.34** for 124 trials at 20k uncached input and 4k output tokens each, using [peak rates](https://api-docs.deepseek.com/quick_start/pricing/) of $0.30 and $1.20 per million tokens. Excludes retries and sandbox costs. No model calls yet.

Model parity, the contributor-written README and `parity_experiment.json` are pending.