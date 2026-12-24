#!/bin/bash
set -e
head -n 21 runs.log
echo
python verify_runs.py runs
sleep 0.7
