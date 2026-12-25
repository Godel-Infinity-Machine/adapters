#!/usr/bin/env bash
set -euo pipefail
umask 077
docker version --format '{{.Server.Version}}'
docker compose version
docker buildx version
python -m pip install --disable-pip-version-check -q uv==0.13.15
uv venv --python "$(command -v python)" .venv
uv pip install -q --python .venv/bin/python -r host.lock
mkdir -p source/adapter
cp -R ../../src/cme-spectrumbench/src/cme_spectrumbench source/adapter/
