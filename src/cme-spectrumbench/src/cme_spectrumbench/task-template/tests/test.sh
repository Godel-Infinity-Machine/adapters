#!/bin/bash
set -eu
mkdir -p /logs/verifier
rm -f /logs/verifier/reward.txt /logs/verifier/reward.json
# With set -e, a scorer failure leaves no reward for Harbor to mistake for a score.
reward=$(python3 -I "$(dirname "$0")/score.py" /workspace/answer.json)
printf '%s\n' "$reward" > /logs/verifier/reward.txt
