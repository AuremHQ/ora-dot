"""Repo-root pytest config.

The forge skill template (backend/ora_dot/forge/template/) ships a
test_skill.py whose run() raises NotImplementedError by design until
the forge fills it in. Collecting it from the repo root fails every
suite run, so it is ignored here; forged skills run their own copy
inside their skill folder, where this file does not apply.
"""

collect_ignore = ["backend/ora_dot/forge/template"]

# CI runs `pytest -q` from the repo root with no PYTHONPATH; backend/tests
# import `ora_dot` at module level, so backend/ must be importable.
import sys
from pathlib import Path

_BACKEND = str(Path(__file__).resolve().parent / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)
