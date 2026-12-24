#!/bin/bash
set -eu
# This is a reference-answer oracle, not a model inference run.
cp "$(dirname "$0")/answer.json" /workspace/answer.json
