#!/usr/bin/env bash
set -euo pipefail
export HARBOR_TELEMETRY=0
mkdir -p receipts
{
  git rev-parse HEAD
  uname -sm
  python --version
  docker version --format '{{.Server.Version}}'
  docker compose version
  docker buildx version
  python -m pip install --disable-pip-version-check -q 'uv==0.13.15' 'harbor==0.31.0'
  harbor --version
  uv --version
  if [[ "$1" == smoke ]]; then
    (cd src/cme-spectrumbench && uv run --frozen python -m unittest discover -s tests -v)
  fi
  python ../ci-tools/ci/cme/controls.py "$1"
} 2>&1 | tee receipts/console.log
