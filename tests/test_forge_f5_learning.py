"""F5: Seekhna (Self-Ability v3, Phase F5 only).

Pinned: fail-rate auto-disable, repair path (naya version + pinning P6),
ledger + monthly health report, user-feedback P19 (naya badge, galat
flag -> auto-disable candidate), capability summary card D9
("tu kya kar sakta hai").
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.forge import learning
from ora_dot.forge import registry as reg_mod


def manifest(name="resize-image", version="1.0.0", **over):
    m = {
        "name": name, "version": version,
        "description": f"{name} does a transform.",
        "trigger": {"keywords": [name.replace("-", " ")], "examples": []},
        "input_schema": {"type": "object",
                         "properties": {"path": {"type": "string"}},
                         "required": ["path"]},
        "output_schema": {"type": "object",
                          "properties": {"path": {"type": "string"}},
                          "required": ["path"]},
        "risk_class": "medium",
        "permissions": {"file_roots": ["workspace"], "domains": [],
                        "shell": False},
        "dependencies": [],
    }
    m.update(over)
    return m


@pytest.fixture()
def store(tmp_path):
    registry = reg_mod.SkillRegistry(tmp_path / "forge.sqlite3")
    return learning.LearningStore(registry, tmp_path / "forge.sqlite3")


# --- fail-rate auto-disable ---------------------------------------------

def test_fail_rate_auto_disables(store):
    store.registry.register(manifest())
    for _ in range(4):
        out = store.record_outcome("resize-image", ok=False)
        assert out["auto_disabled"] is False  # sample chhota hai abhi
    out = store.record_outcome("resize-image", ok=False)  # 5/5 fail
    assert out["auto_disabled"] is True
    assert store.registry.get("resize-image")["enabled"] is False
    assert out["fail_rate"] == 1.0


def test_healthy_skill_stays_enabled(store):
    store.registry.register(manifest())
    for _ in range(9):
        store.record_outcome("resize-image", ok=True)
    out = store.record_outcome("resize-image", ok=False)  # 1/10 fail
    assert out["auto_disabled"] is False
    assert store.registry.get("resize-image")["enabled"] is True


# --- repair: naya version + pinning (P6) --------------------------------

def test_repair_registers_new_version_old_pinned(store):
    store.registry.register(manifest(version="1.0.0"))
    pinned = store.pin("resize-image")  # chal raha task
    assert pinned == "1.0.0"
    entry = store.repair("resize-image", manifest(version="1.1.0"),
                         note="fail-rate fix")
    assert entry["version"] == "1.1.0"
    assert entry["enabled"] is True  # repair ke baad wapas on
    # pinned task ab bhi purane version par, naya task naye par
    assert store.pinned_version("resize-image", pinned) == "1.0.0"
    assert store.pin("resize-image") == "1.1.0"
    versions = store.versions("resize-image")
    assert [v["version"] for v in versions] == ["1.0.0", "1.1.0"]


def test_repair_same_or_older_version_refused(store):
    store.registry.register(manifest(version="1.1.0"))
    with pytest.raises(learning.LearningError):
        store.repair("resize-image", manifest(version="1.1.0"))
    with pytest.raises(learning.LearningError):
        store.repair("resize-image", manifest(version="1.0.0"))


# --- ledger + monthly health ---------------------------------------------

def test_ledger_and_monthly_health(store):
    store.registry.register(manifest(), forge_cost=2.5)
    store.registry.register(manifest(name="merge-pdf"))
    store.record_outcome("resize-image", ok=True)
    store.record_outcome("resize-image", ok=False)
    store.record_outcome("merge-pdf", ok=True)
    ledger = store.ledger()
    kinds = {e["kind"] for e in ledger}
    assert "outcome" in kinds
    now = datetime.now(timezone.utc)
    report = store.monthly_health(now.year, now.month)
    assert report["month"] == f"{now.year:04d}-{now.month:02d}"
    by_name = {s["name"]: s for s in report["skills"]}
    assert by_name["resize-image"]["uses"] == 1
    assert by_name["resize-image"]["fails"] == 1
    assert by_name["resize-image"]["fail_rate"] == 0.5
    assert report["total_forge_cost"] == 2.5
    assert report["auto_disabled"] == []


def test_monthly_health_names_auto_disabled(store):
    store.registry.register(manifest())
    for _ in range(5):
        store.record_outcome("resize-image", ok=False)
    now = datetime.now(timezone.utc)
    report = store.monthly_health(now.year, now.month)
    assert report["auto_disabled"] == ["resize-image"]


# --- P19: user feedback, naya badge, galat flag --------------------------

def test_naya_badge(store):
    store.registry.register(manifest())
    entry = store.registry.get("resize-image")
    assert learning.is_new(entry) is True
    old = dict(entry)
    old["created_at"] = (datetime.now(timezone.utc)
                         - timedelta(days=30)).isoformat()
    old["use_count"] = 50
    assert learning.is_new(old) is False


def test_galat_flag_becomes_auto_disable_candidate(store):
    store.registry.register(manifest())
    out = store.flag_wrong("resize-image", "galat size diya")
    assert out["wrong_flags"] == 1
    assert out["auto_disable_candidate"] is False
    store.flag_wrong("resize-image", "phir galat")
    out = store.flag_wrong("resize-image", "teesri baar galat")
    assert out["wrong_flags"] == 3
    assert out["auto_disable_candidate"] is True
    # candidate hai, khud disable nahi — Teji/learning decide karega
    assert store.registry.get("resize-image")["enabled"] is True
    assert "galat size diya" in store.registry.get(
        "resize-image")["feedback"]


def test_good_feedback_clears_candidate(store):
    store.registry.register(manifest())
    for _ in range(3):
        store.flag_wrong("resize-image", "galat")
    out = store.feedback("resize-image", ok=True, text="ab sahi hai")
    assert out["auto_disable_candidate"] is False


# --- D9: capability summary card -----------------------------------------

def test_capability_summary_card(store):
    store.registry.register(manifest())
    store.registry.register(manifest(
        name="read-pdf", risk_class="low",
        description="Read text out of a PDF."))
    store.registry.register(manifest(name="merge-pdf"))
    store.registry.set_enabled("merge-pdf", False)
    card = store.capability_summary()
    assert card["kind"] == "capability_summary"
    assert "kar sakta" in card["title"] or "can do" in card["title"]
    names = [s["name"] for s in card["skills"]]
    assert "resize-image" in names and "read-pdf" in names
    assert "merge-pdf" not in names  # disabled capability nahi dikhti
    assert card["disabled_count"] == 1
    resize = [s for s in card["skills"] if s["name"] == "resize-image"][0]
    assert resize["is_new"] is True  # P19 badge card par bhi
    assert resize["darja"] == 2


# --- API ------------------------------------------------------------------

def test_api_f45_routes(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from ora_dot.forge.api import router as forge_router

    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    app.include_router(forge_router)
    client = TestClient(app)

    code = "def run(payload, ctx):\n    return {'path': payload['path']}\n"
    body = {"manifest": manifest(), "code": code, "previous_code": "",
            "scan": {"status": "pass", "output": "ok"},
            "test": {"status": "pass", "output": "3 passed"},
            "lint": {"status": "pass", "output": "ok"}}
    r = client.post("/api/forge/darja2/card", json=body)
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert "+def run(" in card["diff"] and card["can_approve"] is True

    # diff bina approve -> 422
    bad = dict(body, code="", previous_code="")
    r = client.post("/api/forge/darja2/approve",
                    json={**bad, "approver": "teji"})
    assert r.status_code == 422, r.text
    # Dot khud approve nahi kar sakta (P9)
    r = client.post("/api/forge/darja2/approve",
                    json={**body, "approver": "dot"})
    assert r.status_code == 422, r.text
    # Teji GO -> register
    r = client.post("/api/forge/darja2/approve",
                    json={**body, "approver": "teji"})
    assert r.status_code == 201, r.text
    assert r.json()["skill"]["name"] == "resize-image"

    r = client.get("/api/forge/capability-summary")
    assert r.status_code == 200
    assert r.json()["card"]["skills"][0]["name"] == "resize-image"

    r = client.post("/api/forge/skills/resize-image/feedback",
                    json={"ok": False, "text": "galat"})
    assert r.status_code == 200 and r.json()["wrong_flags"] == 1

    now = datetime.now(timezone.utc)
    r = client.get(f"/api/forge/health/monthly?year={now.year}"
                   f"&month={now.month}")
    assert r.status_code == 200 and r.json()["report"]["skills"]

    r = client.get("/api/forge/quota")
    assert r.status_code == 200
    assert r.json()["per_skill_limit_bytes"] == 200 * 1024 * 1024
    assert r.json()["global_limit_bytes"] == 5 * 1024 * 1024 * 1024
