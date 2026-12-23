#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

# The copy of requirements.txt is written last. Without it .venv is missing or unfinished.
if [ ! -f ".venv/requirements.txt" ]; then
  # The pinned packages have no wheels for Python 3.13 and newer.
  PY=""
  for cand in python3.12 python3.11 python3.10 python3; do
    if "$cand" -c 'import sys; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 12))' 2>/dev/null; then
      PY="$cand"
      break
    fi
  done
  if [ -z "$PY" ]; then
    echo "Install Python 3.12, for example with brew install python@3.12. Versions 3.10 and 3.11 work too." >&2
    exit 1
  fi
  echo "Creating .venv with $PY..."
  "$PY" -m venv --clear .venv
fi

# Install again whenever requirements.txt changes.
if ! cmp -s requirements.txt .venv/requirements.txt; then
  echo "Installing the dependencies from requirements.txt..."
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
  cp requirements.txt .venv/requirements.txt
fi

exec .venv/bin/python launch_app.py "$@"
