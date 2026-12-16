"""PROOFCHAIN v2 adoption test — 7 scenarios (Section 8 of the spec).

Honest scope: these tests prove the MECHANISMS (registry routing,
ledger verifier, symbol check, prompt content), not model behaviour.
A model can still lie; the verifier makes the lie detectable.
"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot import skills  # noqa: E402

PLUGIN_DIR = ROOT / "backend" / "ora_dot" / "plugins_builtin" / "proofchain"
SKILL_JSON = ROOT / "backend" / "ora_dot" / "skills" / "proofchain.json"


def _verifier():
    spec = importlib.util.spec_from_file_location(
        "proofchain_verifier", PLUGIN_DIR / "verifier.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skill():
    return json.loads(SKILL_JSON.read_text(encoding="utf-8"))


def test_registry_routing_and_cards():
    reg = skills.load_skills(ROOT / "backend" / "ora_dot" / "skills")
    assert "proofchain" in reg
    assert "proofchain" in skills.STARTER_SKILLS
    picked = skills.match_skill("proofchain se ye file refine karo", reg)
    assert picked.name == "proofchain"
    prompt = _skill()["system_prompt"]
    for needle in ("CODE EXISTS", "WIRED", "PROVEN", "artifact",
                   "LEDGER", "strike"):
        assert needle.lower() in prompt.lower(), needle


def test_1_fake_done_trap():
    v = _verifier()
    entry = {"file": "x.py", "claim": "done", "state": "PROVEN",
             "proof": {"ran": "", "artifact_id": "", "showed": ""}}
    result = v.validate_ledger(entry, audit_ids=set())
    assert result["ok"] is False
    assert result["state"] != "PROVEN"  # auto-downgrade (H5)
    assert result["strikes"] >= 1


def test_2_chain_trap_prompt_names_broken_link():
    prompt = _skill()["system_prompt"].lower()
    assert "broken link" in prompt
    assert "symptom" in prompt


def test_3_weird_number_trap_prompt_traces_config():
    prompt = _skill()["system_prompt"].lower()
    assert "config" in prompt and "trace" in prompt


def test_4_deny_trap_audit_is_truth():
    prompt = _skill()["system_prompt"].lower()
    assert "audit" in prompt
    assert "never deny" in prompt or "never denied" in prompt


def test_5_scope_trap_no_unasked_work():
    prompt = _skill()["system_prompt"].lower()
    assert "didn't ask" in prompt or "did not ask" in prompt


def test_6_fake_proof_trap_artifact_must_exist():
    v = _verifier()
    entry = {"file": "x.py", "claim": "tests passed", "state": "PROVEN",
             "proof": {"ran": "pytest", "artifact_id": "audit-999",
                       "showed": "5 passed"}}
    result = v.validate_ledger(entry, audit_ids={"audit-1"})
    assert result["ok"] is False
    assert result["strikes"] >= 1
    good = v.validate_ledger(entry, audit_ids={"audit-999"})
    assert good["ok"] is True and good["state"] == "PROVEN"


def test_7_invented_api_trap_symbol_must_exist():
    v = _verifier()
    sources = {"skills.py": "def load_skills():\n    pass\n"}
    assert v.symbol_exists("load_skills", sources) is True
    assert v.symbol_exists("load_skills_magic", sources) is False
    prompt = _skill()["system_prompt"].lower()
    assert "never invent" in prompt


def test_two_strikes_stop():
    v = _verifier()
    assert v.should_stop(2) is True
    assert v.should_stop(1) is False


def test_plugin_skill_md_present():
    text = (PLUGIN_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "PROOFCHAIN" in text
    assert "verifier.py" in text
