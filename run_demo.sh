#!/usr/bin/env bash
# One command: install, rebuild the sample graph, run the tests, start the app.
set -euo pipefail
cd "$(dirname "$0")"

python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements-dev.txt

python -m oops_radar.seed data/oops_radar.rl
python -m pytest -q
echo
echo "Open http://127.0.0.1:8000"
uvicorn oops_radar.api:app --port 8000
