"""Reply-format + chat-only house rule (Teji 2026-12-17).

Chain: user ask (reply readable ho, ek block jaisa na lage)
-> rule text exists (house_rules.HOUSE_RULES rule 13)
-> wired into every system prompt (agent.py appends HOUSE_RULES)
-> renderer half is frontend Markdown.test.tsx.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _house_rules():
    spec = importlib.util.spec_from_file_location(
        "house_rules", ROOT / "backend/ora_dot/house_rules.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.HOUSE_RULES


def test_rule_13_answer_first_and_markdown():
    rules = _house_rules()
    assert "13. REPLY FORMAT" in rules
    low = rules.lower()
    assert "first line" in low
    assert "heading" in low
    assert "inline code" in low
    assert "fenced" in low


def test_rule_13_chat_only_output():
    rules = _house_rules()
    assert "CHAT-ONLY" in rules
    assert "save karo" in rules
    assert "file banao" in rules


def test_house_rules_wired_into_system_prompt():
    agent = (ROOT / "backend/ora_dot/agent.py").read_text()
    assert "from .house_rules import HOUSE_RULES" in agent
    assert '+ "\\n\\n" + HOUSE_RULES' in agent
