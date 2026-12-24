#!/usr/bin/env bash
# Double-click or run: bash start.sh   (macOS / Linux)
cd "$(dirname "$0")" || exit 1
if [ -x ".venv/bin/python" ]; then PY=".venv/bin/python"; else PY="python3"; fi
exec "$PY" gui.py
