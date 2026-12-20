#!/usr/bin/env bash
# optterm: one-command launch for macOS and Linux.
#   ./start.sh            first run sets everything up, asks for the owner account, then opens on http://127.0.0.1:8000/
#   ./start.sh seed       add test accounts      ./start.sh check-config    show settings
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null 2>&1 || { echo "optterm needs Python 3.11 or newer: https://www.python.org/downloads/"; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "optterm needs Python 3.11 or newer (found: $("$PY" -V 2>&1))."; exit 1; }
if [ ! -x .venv/bin/python ]; then
  echo "Setting up optterm (first run only)..."
  "$PY" -m venv .venv
fi
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
  touch .venv/.installed
fi
if [ $# -eq 0 ]; then set -- start; fi
exec .venv/bin/python -m optterm_server "$@"
