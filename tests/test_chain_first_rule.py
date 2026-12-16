"""Chain-First Protocol (Teji 2026-12-16) — regression test walking
the same chain the rule describes:

user ask -> rule text exists (house_rules.HOUSE_RULES)
-> wired into every system prompt (agent.py appends HOUSE_RULES)
-> the three DoD states + scope/truth links are in the text the
   model actually receives.
"""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _house_rules():
    spec = importlib.util.spec_from_file_location(
        "house_rules", ROOT / "backend/ora_dot/house_rules.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.HOUSE_RULES


def test_chain_first_rule_exists_with_all_links():
    rules = _house_rules()
    for phrase in (
        "CHAIN-FIRST",
        "user ask",
        "routed to the",
        "dependency present",
        "result returns to chat",
        "user sees it on screen",
        "MAP the chain",
        "CHECK each",
        "FIX missing links",
        "PROVE it end to end",
        "never ship or claim",
        "a half-chain silently",
        "trace backwards",
        "12,288",
        "16,384",
    ):
        assert phrase in rules, phrase


def test_three_dod_states_never_confused():
    rules = _house_rules()
    for phrase in ("CODE EXISTS", "WIRED", "PROVEN",
                   "only this is done",
                   "is never 'done'",
                   "name the exact blocking"):
        assert phrase in rules, phrase


def test_scope_and_truth_links():
    rules = _house_rules()
    assert "scope-check every write" in rules
    assert "no sample files" in rules
    assert "audit log and tool results are the source of truth" in rules
    assert "never deny" in rules
    assert "executed work" in rules


def test_rule_is_wired_into_every_system_prompt():
    agent = (ROOT / "backend/ora_dot/agent.py").read_text()
    assert "from .house_rules import HOUSE_RULES" in agent
    assert '+ "\\n\\n" + HOUSE_RULES' in agent
