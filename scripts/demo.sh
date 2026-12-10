#!/bin/bash
# The whole app on made-up data, from a fresh clone, with one command:
#
#     bash scripts/demo.sh
#
# Creates .venv (Python 3.12+) if needed, installs the project, builds a fully
# synthetic iMessage database (fake people, conversations, photos and voice
# notes) in a temp folder, runs the pipeline on it with scripted stand-in models,
# and serves the dashboard at http://127.0.0.1:8766. No Ollama, no network after
# the install, and nothing here reads your own messages.
set -e
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
  PY=$(command -v python3.14 || command -v python3.13 || command -v python3.12 || command -v python3)
  "$PY" -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -e ".[dev]"
fi
echo "Building the synthetic dataset (about a minute), then serving the dashboard (default http://127.0.0.1:8766)"
exec .venv/bin/python scripts/dashboard_dev.py "$@"
