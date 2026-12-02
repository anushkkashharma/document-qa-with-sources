#!/usr/bin/env bash
# One command, no Docker: creates a virtualenv on first run, then starts the
# API and the indexing worker.   ./run.sh            ./run.sh --samples
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ]; then
  echo "First run: creating .venv and installing dependencies..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
fi
exec .venv/bin/python run.py "$@"
