"""Capability-Routing & Reply-Quality Fix Pack (Teji, 2026-12-16).

S1: repo scan par Browser Agent deferral + jhootha "tools nahi".
S2: image par jhootha "ability nahi" + forge/update sawaal + script mix.
Har fix ka failing-first regression yahin hai.
"""

import base64
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from ora_dot import capability_routing as cr
from ora_dot import claim_guard, gap_detection, house_rules, intent_rules
from ora_dot import mcp_servers, reply_quality, skills
from ora_dot.vision import chat as vision_chat
from ora_dot.vision import router as vision_router


def _png_bytes():
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"\x00" + bytes((255, 255, 255)) * 4
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


# Fix 1 — browser deferral sirf asal web task par --------------------

def test_s1_repo_scan_never_offers_browser_agent():
    msg = "GitHub repo scan karo, code check karo"
    assert intent_rules.is_code_or_repo_task(msg)
    assert not claim_guard.wants_browser_offer(
        msg, "", skills.BROWSER_TASK_SIGNALS)
    reply = (
        "GitHub repo scan karne ke tools nahi. "
        + claim_guard.BROWSER_AGENT_OFFER_MARKER)
    clean, info = cr.strip_browser_offer(msg, reply)
    assert "Browser Agent" not in clean
    assert info["stripped"] is True


def test_explicit_website_login_can_offer_browser_agent():
    msg = "github.com kholo aur login page dikhao"
    assert cr.is_explicit_web_task(msg)
    assert claim_guard.wants_browser_offer(
        msg, "", skills.BROWSER_TASK_SIGNALS)


def test_house_rule_names_repo_browser_negative():
    rules = house_rules.HOUSE_RULES.lower()
    assert "repo" in rules and "browser agent" in rules
    assert "shell" in rules and "github" in rules


# Fix 2 — "nahi hai" se pehle live capability check ------------------

def test_s1_false_no_tools_claim_rewritten_with_checked_line():
    checked = cr.checked_line(
        tool_names=["shell", "browser_open", "github_list_repos"],
        registry_names=["general-assistant", "code-review"],
        mcp_servers=[],
    )
    assert checked == (
        "checked: shell ✓, browser ✓, github ✓, github-mcp ✗, vision ✓")
    reply, info = cr.apply_capability_guard(
        "GitHub repo scan karo",
        "GitHub repo scan karne ke tools nahi. GitHub par login karo "
        "ya shell use karo. Kya ijazat hai?",
        checked=checked,
        routes={"shell": True, "browser": True, "github": True,
                "github_mcp": False, "vision": True},
    )
    assert "tools nahi" not in reply.lower()
    assert "ijazat" not in reply.lower()
    assert "shell" in reply.lower() and "github" in reply.lower()
    assert checked in reply
    assert info["false_claim"] is True


def test_genuinely_absent_capability_gets_checked_honest_no():
    checked = cr.checked_line(
        tool_names=["shell", "browser_open"], registry_names=[],
        mcp_servers=[])
    reply, info = cr.apply_capability_guard(
        "video call karo bina camera ke",
        "Video call ki ability nahi hai.",
        checked=checked,
        routes={"shell": True, "browser": True, "github": False,
                "github_mcp": False, "vision": True},
    )
    assert "nahi" in reply.lower()
    assert checked in reply
    assert info["false_claim"] is False
    assert info["checked"] is True


# Fix 3 — image bytes -> OCR first -> VLM -> forge last ---------------

def test_vision_router_always_probes_ocr_before_vlm(tmp_path):
    image = tmp_path / "photo.png"
    image.write_bytes(_png_bytes())
    calls = []

    def fake_ocr(path):
        calls.append("ocr")
        return {"status": "ok", "text": "one two", "engine": "fake"}

    def fake_vlm(path, question=None):
        calls.append("vlm")
        return {"status": "ok", "description": "a desk"}

    out = vision_router.route(
        image, hint="photo", ocr_fn=fake_ocr, vlm_fn=fake_vlm)
    assert calls == ["ocr", "vlm"]
    assert out["route"] == "vlm"
    assert out["ocr_text"] == "one two"


def test_chat_image_attachment_runs_ocr_and_never_stores_base64(tmp_path):
    settings = SimpleNamespace(data_dir=tmp_path)
    payload = base64.b64encode(_png_bytes()).decode()
    seen = []

    def fake_route(path, hint=None, question=None):
        seen.append(Path(path).read_bytes())
        return {"route": "ocr", "status": "ok",
                "text": "Invoice total 42", "engine": "fake"}

    out = vision_chat.process_image_attachments(
        settings,
        [{"name": "invoice.png", "mime_type": "image/png",
          "data_base64": payload}],
        question="isme kya hai?",
        scope="owner",
        route_fn=fake_route,
    )
    assert seen == [_png_bytes()]
    assert out["ok"] is True
    assert out["results"][0]["route"] == "ocr"
    assert "Invoice total 42" in out["context"]
    assert payload not in out["context"]
    # Temp image kaam ke baad delete — personal photo disk par nahi rukti.
    assert not list(tmp_path.rglob("*.png"))


def test_second_image_works_without_forge(tmp_path):
    settings = SimpleNamespace(data_dir=tmp_path)
    payload = base64.b64encode(_png_bytes()).decode()
    attachment = {"name": "photo.png", "mime_type": "image/png",
                  "data_base64": payload}
    route = lambda path, hint=None, question=None: {
        "route": "ocr", "status": "ok", "text": "hello"}
    first = vision_chat.process_image_attachments(
        settings, [attachment], scope="owner", route_fn=route)
    second = vision_chat.process_image_attachments(
        settings, [attachment], scope="owner", route_fn=route)
    assert first["ok"] and second["ok"]
    assert first["forge_needed"] is False
    assert second["forge_needed"] is False


def test_member_image_scope_is_isolated(tmp_path):
    settings = SimpleNamespace(data_dir=tmp_path)
    payload = base64.b64encode(_png_bytes()).decode()
    paths = []

    def fake_route(path, hint=None, question=None):
        paths.append(str(path))
        return {"route": "ocr", "status": "ok", "text": "member text"}

    out = vision_chat.process_image_attachments(
        settings,
        [{"name": "photo.png", "mime_type": "image/png",
          "data_base64": payload}],
        scope="member:42",
        route_fn=fake_route,
    )
    assert out["ok"] is True
    assert "member" in paths[0]
    assert "owner" not in paths[0]


# Fix 4 — approval card, prose ijazat nahi ---------------------------

def test_clone_request_becomes_shell_approval_action(tmp_path):
    action = cr.clone_approval_action(
        "https://github.com/AuremHQ/ora-dot repo clone karke scan karo",
        workdir=tmp_path,
    )
    assert action["tool"] == "shell"
    assert "git clone" in action["args"]["command"]
    assert "AuremHQ/ora-dot" in action["args"]["command"]
    assert str(tmp_path) in action["args"]["command"]


def test_prose_permission_question_is_stripped_for_card():
    reply, info = cr.strip_prose_permission(
        "Repo clone kar deta hu. Kya ijazat hai?",
        pending_approvals=[{"id": 7, "tool": "shell"}],
    )
    assert "ijazat" not in reply.lower()
    assert "approval card" in reply.lower()
    assert info["stripped"] is True


# Fix 5 — forge progress, ETA honesty, script mix --------------------

def test_forge_gap_sentence_never_asks_if_update_wanted():
    reply, result = gap_detection.apply_gap_gate(
        "Image dekhne ki ability nahi hai.",
        message="image attach bheji hai, isme kya hai",
        registry={},
        persist=False,
        forge_starter=lambda result, message: {
            "id": "forge-bc5fa0085741", "status": "running",
            "progress_percent": 35, "stage": "building"},
    )
    assert result is not None
    assert "update chahiye" not in reply.lower()
    assert "maangne par" not in reply.lower()
    assert "35%" in reply
    assert "khud bata" in reply.lower() or "announce" in reply.lower()


def test_forge_status_question_gets_one_honest_line():
    line = cr.forge_status_line(
        "forge job kitna laga, status batao",
        [{"id": "forge-bc5fa0085741", "status": "running",
          "stage": "building", "progress_percent": 35}],
    )
    assert line.count("\n") == 0
    assert "35%" in line
    assert "estimate" in line.lower()
    assert "update chahiye" not in line.lower()


def test_hinglish_script_mix_is_cleaned():
    clean, info = reply_quality.clean_script_mix(
        "Status dikhawat\u093e. Kya update chaiye?")
    assert "\u093e" not in clean
    assert "dikhawata" in clean
    assert info["fixed"] >= 1


# Fix 6 — MCP presets + governance, no native duplicates --------------

def test_official_time_and_github_mcp_presets_are_pinned():
    presets = {p["id"]: p for p in mcp_servers.list_presets()}
    assert presets["time"]["command"] == [
        "uvx", "mcp-server-time==2026.12.5"]
    assert presets["github"]["command"][:2] == [
        "docker", "run"]
    assert "ghcr.io/github/github-mcp-server:" in " ".join(
        presets["github"]["command"])
    assert "@latest" not in " ".join(presets["github"]["command"])
    assert presets["github"]["env_names"] == ["GITHUB_PERSONAL_ACCESS_TOKEN"]
    assert presets["github"]["requires_approval"] is True


def test_mcp_preset_rejects_native_tool_duplicates():
    for preset in mcp_servers.list_presets():
        assert not (set(preset.get("native_duplicates") or [])
                    & {"shell", "browser_open", "read_file",
                       "web_search", "remember"})


def test_docs_data_libraries_route_to_darja2_forge_not_direct_install():
    route = cr.docs_data_route("PDF table extract karo aur Excel report banao")
    assert route["route"] == "forge-darja2"
    assert route["direct_install"] is False
    assert set(route["libraries"]) <= {"pdfplumber", "pandas",
                                       "openpyxl", "pypdf"}


# Wiring — frontend bytes -> API -> agent, preset API/UI --------------

def test_image_chain_is_wired_frontend_api_agent():
    app = (ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    client = (ROOT / "frontend/src/api/client.ts").read_text(encoding="utf-8")
    api = (ROOT / "backend/ora_dot/api/__init__.py").read_text(
        encoding="utf-8")
    agent = (ROOT / "backend/ora_dot/agent.py").read_text(encoding="utf-8")
    assert "dataBase64" in app and "arrayBuffer" in app
    assert "imageAttachments" in app
    assert "cannot see images yet" not in app
    assert "image_attachments" in client
    assert "class ChatImageAttachment" in api
    assert "run.image_attachments" in api
    assert "image_attachments=getattr(run" in api
    assert "process_image_attachments" in agent
    assert "apply_capability_guard" in agent
    assert "deterministic_reply" in agent


def test_mcp_preset_chain_is_wired_api_and_ui():
    api = (ROOT / "backend/ora_dot/api/__init__.py").read_text(
        encoding="utf-8")
    client = (ROOT / "frontend/src/api/client.ts").read_text(encoding="utf-8")
    pane = (ROOT / "frontend/src/components/ConnectorsPane.tsx").read_text(
        encoding="utf-8")
    assert '"/api/mcp/presets"' in api
    assert '"/api/mcp/presets/{preset_id}/add"' in api
    assert "plugin_loader.scan_skill" in api
    assert "addPreset" in client
    assert "SkillSpector scan required" in pane
    assert "Env names only" in pane


def test_image_validation_rejects_bad_payloads():
    import pytest
    payload = base64.b64encode(_png_bytes()).decode()
    good = {"name": "x.png", "mime_type": "image/png",
            "data_base64": payload}
    with pytest.raises(ValueError):
        vision_chat.validate_attachments([good] * 6)
    with pytest.raises(ValueError):
        vision_chat.validate_attachments(
            [{**good, "data_base64": "not-base64!!"}])
    with pytest.raises(ValueError):
        vision_chat.validate_attachments(
            [{**good, "data_base64": base64.b64encode(b"hello").decode()}])


def test_mcp_preset_add_needs_approval_and_safe_scan(tmp_path):
    settings = SimpleNamespace(data_dir=tmp_path)
    assert mcp_servers.add_preset(
        settings, "time", approved=False, scan_status="safe")["ok"] is False
    assert mcp_servers.add_preset(
        settings, "time", approved=True, scan_status="")["ok"] is False
    out = mcp_servers.add_preset(
        settings, "time", approved=True, scan_status="safe")
    assert out["ok"] is True
    assert out["server"]["command"] == [
        "uvx", "mcp-server-time==2026.12.5"]


def test_docker_mcp_image_must_be_exactly_pinned():
    assert mcp_servers.check_version_pin(
        ["docker", "run", "ghcr.io/github/github-mcp-server:latest"])
    assert mcp_servers.check_version_pin(
        ["docker", "run", "ghcr.io/github/github-mcp-server"])
    assert not mcp_servers.check_version_pin(
        ["docker", "run", "ghcr.io/github/github-mcp-server:2.3.0"])


# Agent end-to-end (fake model, asal guard/gate chain) -----------------

class _FakeAdapter:
    def __init__(self, reply):
        self.reply = reply
        self.messages = None

    def chat(self, messages, tools=None, model=None):
        self.messages = messages
        return {"role": "assistant", "content": self.reply}


def _agent_setup(tmp_path):
    from ora_dot.config import Settings
    from ora_dot.database import Database
    return (Database(tmp_path / "test.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


def test_agent_s1_reply_has_no_browser_offer_or_false_no(tmp_path):
    from ora_dot import agent
    db, settings = _agent_setup(tmp_path)
    adapter = _FakeAdapter(
        "GitHub repo scan karne ke tools nahi. GitHub par login karo "
        "ya shell use karo. Kya ijazat hai? I can start the Browser "
        "Agent for this — reply 'yes, start it'.")
    result = agent.run_chat(
        db, settings, adapter, "GitHub repo scan karo, code check karo",
        skill_name="general-assistant")
    reply = result["reply"].lower()
    assert "browser agent" not in reply
    assert "tools nahi" not in reply
    assert "ijazat" not in reply
    # F3 channel separation: checked line body me nahi, audit me hai.
    assert "checked:" not in reply
    details = [r["detail"] or "" for r in
               db.query("SELECT detail FROM audit_events")]
    assert any("checked: shell" in d for d in details)
    assert result["capability_check"]["false_claim"] is True


def test_agent_clone_opens_approval_card_not_prose(tmp_path):
    from ora_dot import agent
    db, settings = _agent_setup(tmp_path)
    result = agent.run_chat(
        db, settings, _FakeAdapter("Kya ijazat hai?"),
        "https://github.com/AuremHQ/ora-dot repo clone karke scan karo",
        skill_name="general-assistant")
    assert result["pending_approvals"]
    assert "approval card" in result["reply"].lower()
    assert "ijazat" not in result["reply"].lower()
    assert not (tmp_path / "ora-dot").exists()


def test_agent_image_attachment_uses_ocr_context(tmp_path, monkeypatch):
    from ora_dot import agent
    from ora_dot.vision import chat as vc
    monkeypatch.setattr(
        vc._router, "route",
        lambda path, hint=None, question=None: {
            "route": "ocr", "status": "ok", "text": "Invoice total 42",
            "engine": "fake"})
    db, settings = _agent_setup(tmp_path)
    payload = base64.b64encode(_png_bytes()).decode()
    adapter = _FakeAdapter("Invoice total 42 hai.")
    result = agent.run_chat(
        db, settings, adapter, "image attach bheji hai, isme kya hai",
        skill_name="general-assistant",
        image_attachments=[{"name": "invoice.png",
                            "mime_type": "image/png",
                            "data_base64": payload}])
    assert "42" in result["reply"]
    assert result["vision"][0]["route"] == "ocr"
    assert any(a.get("tool") == "vision_route"
               for a in result["actions"])
    assert payload not in str(adapter.messages)
    assert payload not in result["reply"]
