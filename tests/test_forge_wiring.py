"""Wiring fixes after Self-Ability v3 merges (#202-#205).

1. F3 behavior_probe payload = input_schema sample, {"probe": True}
   nahi — required field wali asal skill probe me crash na ho.
2. F4 Darja2 card pending queue: card bane -> pending me dikhe ->
   Teji approve par register + queue se hate; deny par hate,
   register kuch na ho. (Frontend ForgedSkillApprovalCards isi
   pending endpoint ko padhti hai; CapabilitySummaryCard apna
   endpoint pehle se padhti thi, App.tsx me dono render hote hain.)
3. Registry version update par gate statuses pending wapas
   (F2 pinning, merge-resolve me chhoota tha).
"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.forge import runtime_monitor
from ora_dot.forge.registry import SkillRegistry


def manifest(**over):
    m = {
        "name": "shout-text", "version": "1.0.0",
        "description": "Uppercase a piece of text.",
        "trigger": {"keywords": ["shout text"],
                    "examples": ["shout this"]},
        "input_schema": {"type": "object",
                         "properties": {"text": {"type": "string"}},
                         "required": ["text"]},
        "output_schema": {"type": "object",
                          "properties": {"shouted": {"type": "string"}},
                          "required": ["shouted"]},
        "risk_class": "low",
        "permissions": {"file_roots": [], "domains": [],
                        "shell": False},
        "dependencies": [],
    }
    m.update(over)
    return m


# --- 1. probe payload = input_schema sample ---------------------------

def test_probe_payload_is_input_schema_sample():
    payload = runtime_monitor.probe_payload(manifest())
    assert payload == {"text": "sample"}
    assert payload != {"probe": True}


def test_behavior_probe_passes_skill_needing_required_field(tmp_path):
    # payload["text"] seedha — {"probe": True} par KeyError crash,
    # sample payload par pass. Yahi wiring kami thi.
    code = ("def run(payload, ctx):\n"
            "    return {'shouted': payload['text'].upper()}\n")
    verdict = runtime_monitor.behavior_probe(
        code, manifest(), workdir=tmp_path)
    assert verdict["ok"] is True, verdict
    assert verdict["result"] == {"shouted": "SAMPLE"}


# --- 2. Darja2 pending queue (frontend card ka backend) ---------------

PASS = {"status": "pass", "output": "ok"}
CODE = "def run(payload, ctx):\n    return {'path': payload['path']}\n"


def darja2_body():
    return {
        "manifest": manifest(
            name="resize-image", risk_class="medium",
            description="Resize an image file.",
            trigger={"keywords": ["resize image"],
                     "examples": ["resize this"]},
            input_schema={"type": "object",
                          "properties": {"path": {"type": "string"}},
                          "required": ["path"]},
            output_schema={"type": "object",
                           "properties": {"path": {"type": "string"}},
                           "required": ["path"]},
            permissions={"file_roots": ["workspace"], "domains": [],
                         "shell": False}),
        "code": CODE, "previous_code": "",
        "scan": PASS, "test": PASS, "lint": PASS,
    }


def make_client(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from ora_dot.forge.api import router as forge_router

    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    app.include_router(forge_router)
    return TestClient(app)


def test_darja2_card_pending_then_teji_approve_registers(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/api/forge/darja2/pending").json() == {
        "cards": []}
    r = client.post("/api/forge/darja2/card", json=darja2_body())
    assert r.status_code == 200, r.text
    card_id = r.json()["id"]
    pending = client.get("/api/forge/darja2/pending").json()["cards"]
    assert len(pending) == 1
    assert pending[0]["id"] == card_id
    assert pending[0]["card"]["name"] == "resize-image"
    assert "+def run(" in pending[0]["card"]["diff"]

    # Dot khud approve nahi kar sakta (P9) — card pending rehti hai.
    r = client.post("/api/forge/darja2/approve",
                    json={"id": card_id, "approver": "dot"})
    assert r.status_code == 422
    assert len(client.get(
        "/api/forge/darja2/pending").json()["cards"]) == 1

    r = client.post("/api/forge/darja2/approve",
                    json={"id": card_id, "approver": "teji"})
    assert r.status_code == 201, r.text
    assert r.json()["skill"]["name"] == "resize-image"
    assert client.get("/api/forge/darja2/pending").json() == {
        "cards": []}
    skills = client.get("/api/forge/skills").json()["skills"]
    assert [s["name"] for s in skills] == ["resize-image"]


def test_darja2_deny_removes_card_registers_nothing(tmp_path):
    client = make_client(tmp_path)
    card_id = client.post(
        "/api/forge/darja2/card", json=darja2_body()).json()["id"]
    r = client.post("/api/forge/darja2/deny", json={"id": card_id})
    assert r.status_code == 200
    assert client.get("/api/forge/darja2/pending").json() == {
        "cards": []}
    assert client.get("/api/forge/skills").json() == {"skills": []}
    assert client.post(
        "/api/forge/darja2/deny",
        json={"id": card_id}).status_code == 404


def test_capability_summary_endpoint_feeds_card(tmp_path):
    client = make_client(tmp_path)
    r = client.get("/api/forge/capability-summary")
    assert r.status_code == 200, r.text
    assert "skills" in r.json()["card"]


# --- 3. registry gate reset on version update -------------------------

def test_update_manifest_resets_gate_statuses(tmp_path):
    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    reg.register(manifest())
    for kind in ("test", "scan", "probe", "lint"):
        reg.set_status("shout-text", kind, "pass")
    entry = reg.update_manifest(manifest(version="2.0.0"))
    assert entry["version"] == "2.0.0"
    for kind in ("test", "scan", "probe", "lint"):
        assert entry[f"{kind}_status"] == "pending"


def test_update_version_resets_gate_statuses(tmp_path):
    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    reg.register(manifest())
    for kind in ("test", "scan", "probe", "lint"):
        reg.set_status("shout-text", kind, "pass")
    entry = reg.update_version(
        "shout-text", manifest(version="2.0.0"))
    for kind in ("test", "scan", "probe", "lint"):
        assert entry[f"{kind}_status"] == "pending"
