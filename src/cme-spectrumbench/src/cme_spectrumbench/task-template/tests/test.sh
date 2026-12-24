#!/bin/bash
set -eu
mkdir -p /logs/verifier
python3 -I "$(dirname "$0")/score.py" /workspace/answer.json > /logs/verifier/reward.txt
