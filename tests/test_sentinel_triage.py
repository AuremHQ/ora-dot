"""Sentinel v5 PR-2 — four-pit triage tag (S4).

Har finding par ek tag: CODE | MEMORY-CONFIG | SKILL-GAP |
MODEL-ROUTING. CODE = fix lane (draft-only, merge Teji). Baaki
teen = diagnose + PROPOSAL ONLY, auto-fix attempt kabhi nahi.
Galat tag -> re-triage + MISCLASSIFIED. Mid-fix dusra root cause
-> job ROCK (pause) + naya job split.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel import SentinelStore, triage_tag
from ora_dot.sentinel_fix import SentinelFixer

CODE_BUG = {"kind": "error", "component": "calc",
            "title": "calc add wrong",
            "message": "ValueError: add(2,3) gave -1 in calc.py"}
MEM_BUG = {"kind": "error", "component": "persistence",
           "title": "saved list not found in memory store",
           "message": "config drift: notes index missing, "
                      "memory store empty after save"}
MODEL_BUG = {"kind": "error", "component": "producer",
             "title": "producer model routing wrong",
             "message": "ollama qwen model num_ctx temperature "
                        "routing sent job to slow lane"}
SKILL_BUG = {"kind": "error", "component": "shell",
             "title": "powershell command mangling procedure",
             "message": "skill gap: compound powershell command "
                        "procedure wrong, workflow rule missing"}


def _ingest(store, event):
    return store.ingest(event, reproduced=True,
                        confirmation_source="test")


def test_four_pit_tags():
    assert triage_tag(CODE_BUG) == "CODE"
    assert triage_tag(MEM_BUG) == "MEMORY-CONFIG"
    assert triage_tag(MODEL_BUG) == "MODEL-ROUTING"
    assert triage_tag(SKILL_BUG) == "SKILL-GAP"
    # explicit valid tag wins; invalid falls back to rules
    assert triage_tag({**CODE_BUG, "triage_tag": "SKILL-GAP"}) \
        == "SKILL-GAP"
    assert triage_tag({**CODE_BUG, "triage_tag": "bogus"}) == "CODE"


def test_memory_config_proposal_only_no_autofix(tmp_path):
    # Acceptance 3: MEMORY-CONFIG -> sirf proposal, auto-fix nahi.
    data = tmp_path / "data"
    store = SentinelStore(data)
    r = _ingest(store, MEM_BUG)
    assert r["triage_tag"] == "MEMORY-CONFIG"
    assert r["disposition"] == "proposal" and r["job_id"] is None
    d = store.digest()
    assert len(d["proposals"]) == 1
    assert d["proposals"][0]["triage_tag"] == "MEMORY-CONFIG"
    assert d["budget"]["proposals"] == 1 and not d["waiting"]
    repo = tmp_path / "repo"
    repo.mkdir()
    assert SentinelFixer(data, repo).claim_next() is None


def test_code_tag_still_fix_lane(tmp_path):
    store = SentinelStore(tmp_path / "data")
    r = _ingest(store, CODE_BUG)
    assert r["triage_tag"] == "CODE"
    assert r["disposition"] == "job" and r["job_id"]


def test_retriage_misclassified_and_lane_switch(tmp_path):
    # Acceptance 11 (v4): galat tag -> MISCLASSIFIED + re-triage.
    data = tmp_path / "data"
    store = SentinelStore(data)
    r = _ingest(store, CODE_BUG)
    out = store.retriage(r["fingerprint"], "MODEL-ROUTING",
                         reason="asal wajah routing thi")
    assert out["misclassified"] is True
    assert out["triage_tag"] == "MODEL-ROUTING"
    assert out["disposition"] == "proposal"
    d = store.digest()
    assert len(d["proposals"]) == 1 and not d["waiting"]
    assert d["proposals"][0]["misclassified"] is True
    # wapas CODE -> fix lane, flag history me rehta hai
    out2 = store.retriage(r["fingerprint"], "CODE")
    assert out2["disposition"] == "job"
    assert store.digest()["waiting"][0]["misclassified"] is True


def test_rock_and_split_midfix_root_cause(tmp_path):
    data = tmp_path / "data"
    store = SentinelStore(data)
    r = _ingest(store, CODE_BUG)
    out = store.rock_and_split(
        r["fingerprint"], MEM_BUG, reproduced=True,
        confirmation_source="test",
        reason="fix ke beech memory root cause mila")
    assert out["parent_status"] == "rocked"
    assert out["child"]["disposition"] == "proposal"
    assert out["child"]["parent_fingerprint"] == r["fingerprint"]
    d = store.digest()
    assert d["budget"]["rocked"] == 1
    assert len(d["proposals"]) == 1
    repo = tmp_path / "repo"
    repo.mkdir()
    # rocked job claim nahi hota — pause sach me hai
    assert SentinelFixer(data, repo).claim_next() is None


def test_claim_guard_old_state_noncode_job(tmp_path):
    # Purani state me non-CODE job waiting pada ho to bhi claim
    # kabhi nahi — defence in depth.
    import json
    data = tmp_path / "data"
    store = SentinelStore(data)
    r = _ingest(store, CODE_BUG)
    path = data / "sentinel-state.json"
    state = json.loads(path.read_text())
    state["records"][r["fingerprint"]]["triage_tag"] = "SKILL-GAP"
    path.write_text(json.dumps(state))
    repo = tmp_path / "repo"
    repo.mkdir()
    assert SentinelFixer(data, repo).claim_next() is None
