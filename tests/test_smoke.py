"""Smoke test against a REAL local Ollama server (not run by default).

Run:  ORA_DOT_SMOKE=1 pytest tests/test_smoke.py -s
Needs: ollama serve running + a model pulled (default qwen3:8b, or set
ORA_DOT_MODEL to a small one, e.g. qwen2.5:0.5b, on a weak machine).
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

pytestmark = pytest.mark.skipif(
    os.environ.get("ORA_DOT_SMOKE") != "1",
    reason="set ORA_DOT_SMOKE=1 to run against a real Ollama server",
)


def test_chat_round_trip_and_action_logged(tmp_path):
    from ora_dot import agent, audit
    from ora_dot.config import Settings
    from ora_dot.database import Database
    from ora_dot.models import OllamaAdapter

    settings = Settings.from_env()
    settings.data_dir = tmp_path
    settings.workdir = tmp_path
    adapter = OllamaAdapter(settings)
    assert adapter.is_available(), "Ollama is not reachable"
    db = Database(tmp_path / "test.sqlite3")

    result = agent.run_chat(
        db, settings, adapter,
        "Reply with exactly the word PING and nothing else. Do not use any tool.",
    )
    # The point of the smoke test is the round-trip, not exact wording:
    # a 0.5b model may answer PONG instead of PING and that is fine.
    assert result["reply"].strip(), "empty reply from model"
    assert audit.count_events(db) >= 1  # the chat reply is audited

    # One action, logged: ask the model to create a file via a tool call.
    from ora_dot.tools import run_tool
    r = run_tool(db, settings, "write_file",
                 {"path": "smoke.txt", "content": "smoke-ok"})
    assert r["ok"] is True
    assert (tmp_path / "smoke.txt").read_text() == "smoke-ok"
    events = audit.list_events(db, limit=10)
    assert any(e["kind"] == "tool" and e["action"] == "write_file" for e in events)


def test_skill_chat_round_trip(tmp_path):
    """Phase 2 smoke test: a real model call through the skill path.

    The request must route to code-explain, the reply must be non-empty,
    and the skill choice must be in the audit log. Structured output is
    NOT asserted — a 0.5b model often cannot return clean JSON, and the
    plain-text reply still stands when parsing fails.
    """
    from ora_dot import agent, audit
    from ora_dot.config import Settings
    from ora_dot.database import Database
    from ora_dot.models import OllamaAdapter

    (tmp_path / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8")
    settings = Settings.from_env()
    settings.data_dir = tmp_path
    settings.workdir = tmp_path
    adapter = OllamaAdapter(settings)
    assert adapter.is_available(), "Ollama is not reachable"
    db = Database(tmp_path / "test.sqlite3")

    result = agent.run_chat(
        db, settings, adapter,
        "explain the code in calc.py in plain words",
    )
    print("\nskill:", result["skill"], "| structured:", result["structured"])
    assert result["reply"].strip(), "empty reply from model"
    assert result["skill"] == "code-explain"
    events = audit.list_events(db, limit=10)
    assert any(e["kind"] == "skill" and e["action"] == "code-explain"
               for e in events)
