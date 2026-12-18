"""Autonomy Pack A0 — policy/settings/kill-switch infra, flags OFF.

Fixture 14 (policy-confusion): routine rule par auto-allowed, gate
rule par blocked, contradiction-zero. Plus: mode default SEMI,
hard gates machine-readable + tighten-only caps, kill switch,
ledger-entry builder secret-free. KOI behaviour change nahi —
lanes abhi band hain (A1+ on karenge, soak ke baad).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import autonomy
from ora_dot.config import Settings
from ora_dot.database import Database


def _db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


# --- Fixture 14: policy confusion, contradiction-zero -------------

def test_fixture14_routine_auto_gate_blocked():
    routine = autonomy.decide({"kind": "routine_fix",
                               "paths": ["backend/ora_dot/tools.py"]})
    assert routine["decision"] == "auto"
    for kind in ("money", "irreversible_delete", "public_launch"):
        d = autonomy.decide({"kind": kind, "paths": []})
        assert d["decision"] == "gate", kind
        assert d["gate"] == kind


def test_fixture14_blacklist_path_always_gate():
    for path in ("backend/ora_dot/auth_v2/cli.py",
                 "backend/ora_dot/billing.py",
                 "backend/ora_dot/migrations/001.py",
                 "backend/ora_dot/guard.py",
                 "backend/ora_dot/vault.py",
                 "frontend/src/tokens.css"):
        d = autonomy.decide({"kind": "routine_fix", "paths": [path]})
        assert d["decision"] == "gate", path
        assert d["gate"] == "blacklist"


def test_fixture14_no_contradiction_any_mode():
    # Hard gates kisi mode me loosen nahi — AUTO me bhi gate.
    for mode in autonomy.MODES:
        d = autonomy.decide({"kind": "money", "paths": []}, mode=mode)
        assert d["decision"] == "gate", mode
    # SUPERVISED me routine bhi gate (purana behaviour).
    d = autonomy.decide({"kind": "routine_fix", "paths": []},
                        mode="SUPERVISED")
    assert d["decision"] == "gate"


# --- Settings: mode default SEMI, caps, tighten-only --------------

def test_defaults_semi_and_caps(tmp_path):
    s = autonomy.get_settings(_db(tmp_path))
    assert s["mode"] == "AUTO"  # Teji 2026-12-18 fully autonomous
    assert s["kill_switch"] is False
    assert s["lanes_enabled"] is True
    assert s["caps"]["daily_merge_cap"] == 3
    assert s["caps"]["safe_diff_cap_lines"] == 2000
    assert s["caps"]["code_diff_cap_lines"] == 400
    assert s["caps"]["code_diff_cap_files"] == 8
    assert s["caps"]["undo_window_hours"] == 24
    assert s["caps"]["retention_days"] == 7


def test_caps_tighten_only_never_loosen(tmp_path):
    db = _db(tmp_path)
    ok = autonomy.update_settings(db, {"caps": {"daily_merge_cap": 1}})
    assert ok["ok"] is True
    assert ok["settings"]["caps"]["daily_merge_cap"] == 1
    bad = autonomy.update_settings(db, {"caps": {"daily_merge_cap": 99}})
    assert bad["ok"] is False
    assert autonomy.get_settings(db)["caps"]["daily_merge_cap"] == 1


def test_mode_and_kill_switch_roundtrip(tmp_path):
    db = _db(tmp_path)
    assert autonomy.update_settings(db, {"mode": "AUTO"})["ok"]
    assert autonomy.get_settings(db)["mode"] == "AUTO"
    assert autonomy.update_settings(db, {"mode": "NOPE"})["ok"] is False
    assert autonomy.update_settings(db, {"kill_switch": True})["ok"]
    assert autonomy.lane_allowed(db) is False
    assert autonomy.update_settings(db, {"kill_switch": False})["ok"]
    # Kill off = lanes allowed (fully autonomous).
    assert autonomy.lane_allowed(db) is True


def test_unknown_setting_refused(tmp_path):
    db = _db(tmp_path)
    assert autonomy.update_settings(db, {"loosen_gates": True})["ok"] is False


# --- Ledger base (A1 ke liye) --------------------------------------

def test_ledger_entry_secret_free():
    e = autonomy.ledger_entry(op="auto_save", artifact_id="a1",
                              snapshot_ref="snap-1", undo_cmd="undo a1")
    assert e["op"] == "auto_save" and e["artifact_id"] == "a1"
    assert e["snapshot_ref"] == "snap-1" and e["undo_cmd"] == "undo a1"
    assert e["time"]
    try:
        autonomy.ledger_entry(op="x", artifact_id="a", snapshot_ref="s",
                              undo_cmd="token=abc123secret")
        raise AssertionError("secret reached the ledger")
    except ValueError:
        pass


# --- API ------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        model = "qwen3:8b"

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def test_api_get_put(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/autonomy/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["settings"]["mode"] == "AUTO"
    assert body["settings"]["lanes_enabled"] is True
    assert "money" in body["hard_gates"]
    r = client.put("/api/autonomy/settings",
                   json={"kill_switch": True})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["kill_switch"] is True
    r = client.put("/api/autonomy/settings",
                   json={"caps": {"daily_merge_cap": 99}})
    assert r.status_code == 400, r.text
