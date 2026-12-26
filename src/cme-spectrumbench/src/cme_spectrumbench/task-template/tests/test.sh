#!/bin/bash
set -eu
mkdir -p /logs/verifier
rm -f /logs/verifier/reward.txt /logs/verifier/reward.json
if ! reward=$(python3 -I "$(dirname "$0")/score.py" /workspace/answer.json); then
    echo 0 > /logs/verifier/reward.txt
    exit 1
fi
printf '%s\n' "$reward" > /logs/verifier/reward.txt
