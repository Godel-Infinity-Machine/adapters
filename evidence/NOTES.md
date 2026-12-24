# CME-SpectrumBench WIP checks

Harbor 0.31.0, custom local path-mapping backend for the reference-answer oracle and NOP only. No Docker build, model inference or paid parity run. The terminal screenshot captures the Harbor log and an independent check of all saved trial rewards.

Unzip `harbor-jobs.zip` here, then run `python verify_runs.py runs` and `bash report.sh`. The archive includes job and trial results, logs and lock files. Absolute host workspace prefixes were removed from trial URIs. The two top-level job result files are unchanged.

The comparison table reports the adapter and upstream numerical scores with signed JSON input. The last column is the unmodified upstream parser applied to the same oracle answers. It rejects negative array entries for Q126–130. The comparison is a deterministic scorer check. It does not measure model performance.
