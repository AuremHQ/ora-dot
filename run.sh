#!/usr/bin/env bash
# Start ORA dot (backend on 127.0.0.1:8898, serves the built frontend).
# Needs Ollama running with a model pulled (default qwen3:8b).
# Usage: ./run.sh [model]   e.g. ./run.sh qwen2.5:0.5b
set -e
cd "$(dirname "$0")"
MODEL="${1:-${ORA_DOT_MODEL:-qwen3:8b}}"
export ORA_DOT_MODEL="$MODEL"
# Dot v2: scheduled tasks run on their own (rule 5 — standing approval).
export ORA_DOT_SCHEDULER=1
export PYTHONPATH=backend
exec .venv/bin/python -m ora_dot.main
