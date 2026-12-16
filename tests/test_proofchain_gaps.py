"""PROOFCHAIN v2.1 — 10 gap mechanisms, each test walks its chain."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "backend" / "ora_dot" / "plugins_builtin" / "proofchain"


def _v():
    spec = importlib.util.spec_from_file_location(
        "proofchain_verifier", PLUGIN_DIR / "verifier.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gap1_artifact_id_format_and_checksum():
    v = _v()
    aid = v.make_artifact_id("20261216", 42, "pytest 10 passed")
    assert aid.startswith("pc-20261216-000042-")
    assert v.valid_artifact_id(aid, "pytest 10 passed") is True
    assert v.valid_artifact_id(aid, "tampered") is False
    assert v.valid_artifact_id("audit-999") is False


def test_gap2_ledger_append_only_hash_chain(tmp_path):
    v = _v()
    p = tmp_path / "ledger.jsonl"
    v.append_ledger(p, {"file": "a.py", "claim": "x", "state": "WIRED"})
    v.append_ledger(p, {"file": "b.py", "claim": "y", "state": "WIRED"})
    rows = v.read_ledger(p)
    assert len(rows) == 2 and rows[1]["prev_hash"] == rows[0]["hash"]
    lines = p.read_text().splitlines()
    bad = json.loads(lines[0]); bad["claim"] = "jhooth"
    p.write_text(json.dumps(bad) + "\n" + lines[1] + "\n")
    assert v.read_ledger(p, verify=True) is None  # tamper pakda


def test_gap3_verifier_never_author():
    v = _v()
    assert v.select_verifier("dot", ["dot", "loop"], "normal") == "loop"
    assert v.select_verifier("dot", ["dot"], "normal") is None
    assert v.select_verifier("dot", ["loop"], "money") is None  # Teji eye
    assert v.select_verifier("dot", ["loop", "teji"], "money") == "teji"


def test_gap4_adoption_pass_criteria():
    v = _v()
    seven = {k: True for k in v.ADOPTION_SCENARIOS}
    assert len(seven) == 7
    assert v.adoption_verdict(seven)["wired"] is True
    seven["fake_proof"] = False
    out = v.adoption_verdict(seven)
    assert out["wired"] is False and "fake_proof" in out["failed"]
    assert v.adoption_verdict({})["wired"] is False


def test_gap5_rollback_plan_needs_backup():
    v = _v()
    plan = v.rollback_plan(["a.py"], backup_ref="backup-1")
    assert plan["ok"] and "a.py" in str(plan["steps"])
    assert v.rollback_plan(["a.py"], backup_ref="")["ok"] is False
    assert v.rollback_plan([], backup_ref="b")["ok"] is False


def test_gap6_escalation_lower_state_wins():
    v = _v()
    out = v.resolve_disagreement("PROVEN", "WIRED")
    assert out["state"] == "WIRED" and out["decider"] == "teji"
    assert v.resolve_disagreement("WIRED", "WIRED")["state"] == "WIRED"


def test_gap7_cost_budget():
    v = _v()
    assert v.check_budget(calls=10, minutes=5)["status"] == "ok"
    assert v.check_budget(calls=35, minutes=5)["status"] == "warn"
    assert v.check_budget(calls=41, minutes=5)["status"] == "stop"
    assert v.check_budget(calls=1, minutes=46)["status"] == "stop"


def test_gap8_user_override_rules():
    v = _v()
    ok = {"by": "teji", "scope": "H1", "reason": "screen par dekha",
          "expires": "2026-12-17"}
    assert v.validate_override(ok)["ok"] is True
    assert v.validate_override({**ok, "by": "dot"})["ok"] is False
    assert v.validate_override({**ok, "scope": "secrets"})["ok"] is False
    # override state upgrade nahi karta
    assert v.validate_override(ok)["state_cap"] == "WIRED"


def test_gap9_h5_downgrade_ladder():
    v = _v()
    assert v.downgrade_state("PROVEN", proof_ok=False,
                             wired_ok=True)["state"] == "WIRED"
    assert v.downgrade_state("PROVEN", proof_ok=False,
                             wired_ok=False)["state"] == "CODE EXISTS"
    assert v.downgrade_state("PROVEN", proof_ok=True,
                             wired_ok=True)["state"] == "PROVEN"


def test_gap10_concurrency_one_owner_per_file():
    v = _v()
    claims = {}
    assert v.claim_file(claims, "a.py", "task1")["ok"] is True
    assert v.claim_file(claims, "a.py", "task2")["ok"] is False
    assert v.claim_file(claims, "b.py", "task2")["ok"] is True
    v.release_file(claims, "a.py", "task1")
    assert v.claim_file(claims, "a.py", "task2")["ok"] is True
