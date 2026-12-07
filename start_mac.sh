#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

# Pick the newest compatible Python 3 (>=3.10)
PY=""
for cand in python3.12 python3.11 python3.13 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      PY="$cand"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "ERROR: Python 3.10+ not found. Install via Homebrew: brew install python@3.12" >&2
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[Apex Hunter] Creating virtual environment (.venv) with $PY..."
  "$PY" -m venv .venv
fi

if ! .venv/bin/python -c "import numpy, scipy, cv2, PIL, imageio_ffmpeg" >/dev/null 2>&1; then
  echo "[Apex Hunter] Installing cross-platform dependencies from requirements.txt..."
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi

exec .venv/bin/python launch_app.py --event "CrazyTaxiway" "$@"
