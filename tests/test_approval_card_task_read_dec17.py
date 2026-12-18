"""Approval-card / task-not-read / reply-missing fix (Teji, 2026-12-17).

Live log proof (PC audit DB, Dec 16 08:16 - Dec 17 08:16 EST,
approvals #81-106): 26 cards, 24 executed (8 ok, 16 fail), 2 rejected,
12 exact-duplicate extra, 9 seedha galat-task, galat-ya-duplicate
19/26 (73%), approval ke baad sahi result-reply nahi 21/26.

A clone hijack over-match band; B chat-print par write card nahi;
C duplicate card rok + per-turn 1 card; D read-only shell list;
E resume reply (approve + reject), note me asli task.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import agent, approval_resume, gates, guard, tools
from ora_dot import capability_routing as cr
from ora_dot.config import Settings
from ora_dot.database import Database


def _ctx(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


def _cards(db):
    return db.query_one("SELECT COUNT(*) AS n FROM approvals")["n"]


# --- A: clone hijack over-match --------------------------------------------

def test_a_plan_paste_with_engine_step_opens_no_clone(tmp_path):
    plan = "\n".join(
        f"Step {i}: engine/step scan aur update ka plan hai, "
        "har module/step check hoga." for i in range(30))
    msg = "jarvis plan update kr lena\n" + plan
    assert cr.clone_approval_action(msg, workdir=tmp_path) is None


def test_a_word_slash_word_with_scan_is_not_a_repo(tmp_path):
    assert cr.clone_approval_action(
        "engine/step scan karo aur batao", workdir=tmp_path) is None
    assert cr.clone_approval_action(
        "speed/model check karo, scan bhi kar lena",
        workdir=tmp_path) is None


def test_a_github_url_clone_still_opens_card_action(tmp_path):
    action = cr.clone_approval_action(
        "https://github.com/AuremHQ/ora-dot repo clone karke scan karo",
        workdir=tmp_path)
    assert action is not None and action["owner"] == "AuremHQ"
    assert "git clone" in action["args"]["command"]


def test_a_explicit_clone_owner_repo_still_works(tmp_path):
    for msg in ("AuremHQ/ora-dot clone karo",
                "clone karo AuremHQ/ora-dot",
                "AuremHQ/ora-dot repo scan karo"):
        action = cr.clone_approval_action(msg, workdir=tmp_path)
        assert action is not None, msg
        assert action["repo"] == "ora-dot", msg


def test_a_url_far_from_clone_word_in_paste_is_not_hijack(tmp_path):
    paste = ("jarvis plan update kr lena. Reference "
             "https://github.com/AuremHQ/ora-dot hai.\n"
             + "plan ki lambi detail, koi kaam nahi. " * 40
             + "\nakhir me purani report scan kar lena.")
    assert cr.clone_approval_action(paste, workdir=tmp_path) is None


def test_a_agent_plan_paste_opens_no_card(tmp_path):
    db, settings = _ctx(tmp_path)
    plan = "\n".join(
        f"Step {i}: engine/step scan update plan." for i in range(30))

    class _Plain:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant",
                    "content": "Plan update kar liya, chat me hi hai."}

    result = agent.run_chat(
        db, settings, _Plain(),
        "jarvis plan update kr lena\n" + plan,
        skill_name="general-assistant")
    assert result["pending_approvals"] == []
    assert _cards(db) == 0


# --- B: chat-print intent ----------------------------------------------------

def test_b_refined_version_chat_print_blocks_write_card(tmp_path):
    db, settings = _ctx(tmp_path)
    gate = gates.Gate.chat(
        run_id="run-b1", conversation_id="conv-b",
        user_message="refined version do, chat window main print kro")
    result = tools.run_tool(
        db, settings, "write_file",
        {"path": str(tmp_path / "refined.txt"), "content": "x"},
        gate=gate)
    assert result["ok"] is False
    assert "approval" not in result
    assert "chat" in result["error"].lower()
    assert _cards(db) == 0
    assert not (tmp_path / "refined.txt").exists()


def test_b_no_need_card_blocks_save_document(tmp_path):
    db, settings = _ctx(tmp_path)
    gate = gates.Gate.chat(
        run_id="run-b2", conversation_id="conv-b",
        user_message="no need card just print on chat window")
    result = tools.run_tool(
        db, settings, "save_document",
        {"title": "plan", "content": "x"}, gate=gate)
    assert result["ok"] is False and "approval" not in result
    assert _cards(db) == 0


def test_b_file_ask_still_opens_card(tmp_path):
    db, settings = _ctx(tmp_path)
    gate = gates.Gate.chat(
        run_id="run-b3", conversation_id="conv-b",
        user_message="ek file banao note.txt me hello likho")
    result = tools.run_tool(
        db, settings, "write_file",
        {"path": str(tmp_path / "note.txt"), "content": "hello"},
        gate=gate)
    assert result.get("approval") and _cards(db) == 1


def test_b_agent_turn_chat_print_no_card_reply_in_chat(tmp_path):
    db, settings = _ctx(tmp_path)
    calls = {"n": 0}

    class _Writer:
        def chat(self, messages, tools=None, model=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"role": "assistant", "content": "",
                        "tool_calls": [{"function": {
                            "name": "write_file",
                            "arguments": {
                                "path": str(tmp_path / "r.txt"),
                                "content": "refined"}}}]}
            return {"role": "assistant",
                    "content": "Refined version chat me: ye raha."}

    result = agent.run_chat(
        db, settings, _Writer(),
        "refined version do, chat window main print kro, file mat banao",
        skill_name="general-assistant")
    assert result["pending_approvals"] == []
    assert _cards(db) == 0
    assert "chat me" in result["reply"]


# --- C: duplicate rok + per-turn cap -----------------------------------------

def _fire(db, settings, args, cid="conv-c", run="run-c1", tool="shell",
          gate=None):
    return tools.run_tool(
        db, settings, tool, args,
        gate=gate or gates.Gate.chat(run_id=run, conversation_id=cid))


def test_c_failed_exact_command_second_time_no_new_card(tmp_path):
    db, settings = _ctx(tmp_path)
    args = {"command": "git clone --depth 1 'https://github.com/x/y.git'",
            "shell": "powershell"}
    first = _fire(db, settings, args)
    gates.approve(db, settings, first["approval_id"],
                  executor=lambda t, a: {"ok": False,
                                         "error": "fatal: not found"})
    # Resume = naya run_id, wahi conversation, wahi exact command.
    second = _fire(db, settings, args, run="run-c2-resume")
    assert "approval" not in second
    assert second["ok"] is False
    assert "fatal: not found" in second["error"]
    assert second["approval_id"] == first["approval_id"]
    assert _cards(db) == 1


def test_c_executed_exact_command_new_run_same_chat_no_new_card(tmp_path):
    db, settings = _ctx(tmp_path)
    args = {"path": str(tmp_path / "a.txt"), "content": "x"}
    first = _fire(db, settings, args, tool="write_file")
    gates.approve(db, settings, first["approval_id"],
                  executor=lambda t, a: tools.run_tool(
                      db, settings, t, a,
                      gate=gates.Gate(origin="approved")))
    second = _fire(db, settings, args, run="run-c3-resume",
                   tool="write_file")
    assert second["ok"] is True
    assert "approval" not in second
    assert second["approval_id"] == first["approval_id"]
    assert _cards(db) == 1


def test_c_other_conversation_still_gets_card(tmp_path):
    db, settings = _ctx(tmp_path)
    args = {"command": "touch made.txt"}
    first = _fire(db, settings, args, cid="conv-c")
    gates.approve(db, settings, first["approval_id"],
                  executor=lambda t, a: {"ok": False, "error": "fatal"})
    other = _fire(db, settings, args, cid="conv-other", run="run-c4")
    assert other.get("approval") and _cards(db) == 2


def test_c_one_turn_second_different_mutating_call_no_card(tmp_path):
    db, settings = _ctx(tmp_path)
    gate = gates.Gate.chat(run_id="run-c5", conversation_id="conv-c")
    first = _fire(db, settings,
                  {"path": str(tmp_path / "a.txt"), "content": "x"},
                  tool="write_file", gate=gate)
    second = _fire(db, settings,
                   {"path": str(tmp_path / "b.txt"), "content": "y"},
                   tool="write_file", gate=gate)
    assert first.get("approval")
    assert "approval" not in second and second["ok"] is False
    assert "one" in second["error"].lower() or \
        "ek" in second["error"].lower()
    assert _cards(db) == 1


# --- D: read-only shell -------------------------------------------------------

def test_d_read_only_checks_need_no_card():
    for cmd in ("ollama list", "ollama ps", "Get-Process",
                "netstat -ano", "tasklist",
                "Get-Process | Select-Object Name",
                "Get-ChildItem | Where-Object Name",
                "netstat -ano | findstr :8898",
                "ollama list | Select-Object -First 5"):
        assert guard.classify(cmd) == "read", cmd


def test_d_mutating_shell_still_needs_card():
    for cmd in ("ollama run qwen3:8b", "ollama rm qwen3:8b",
                "ollama pull qwen3:8b", "pytest -q", "npm test",
                "ollama list > out.txt", "Get-Process | Stop-Process",
                "taskkill /IM ollama.exe /F"):
        assert guard.classify(cmd) != "read", cmd


def test_d_ollama_list_runs_without_card(tmp_path, monkeypatch):
    db, settings = _ctx(tmp_path)
    seen = {}
    real = tools._HANDLERS["shell"]

    def fake_shell(db_, settings_, args):
        seen["command"] = args.get("command")
        return {"ok": True, "output": "NAME  ID\nqwen  abc"}

    monkeypatch.setitem(tools._HANDLERS, "shell", fake_shell)
    try:
        result = tools.run_tool(
            db, settings, "shell", {"command": "ollama list"},
            gate=gates.Gate.chat(run_id="run-d", conversation_id="conv-d"))
    finally:
        monkeypatch.setitem(tools._HANDLERS, "shell", real)
    assert result["ok"] is True and "approval" not in result
    assert seen["command"] == "ollama list" and _cards(db) == 0


# --- E: resume reply ------------------------------------------------------------

def _approval_row(db, settings, tmp_path, cid, status="executed",
                  ok=1, result='{"ok": true, "output": "done-out"}'):
    res = tools.run_tool(
        db, settings, "write_file",
        {"path": str(tmp_path / "note.txt"), "content": "hello"},
        gate=gates.Gate.chat(run_id="run-e", conversation_id=cid))
    aid = res["approval_id"]
    db.execute(
        "UPDATE approvals SET status = ?, result_ok = ?, "
        "result_json = ? WHERE id = ?", (status, ok, result, aid))
    return db.query_one("SELECT * FROM approvals WHERE id = ?", (aid,))


def test_e_resume_note_carries_original_task_and_instruction(tmp_path):
    db, settings = _ctx(tmp_path)
    cid = agent.ensure_conversation(db, None, "jarvis plan")
    agent.save_message(db, cid, "user", "jarvis plan update kr lena")
    row = _approval_row(db, settings, tmp_path, cid)
    injected = approval_resume.inject(db, settings, row)
    assert injected is not None
    _cid, note = injected
    assert "jarvis plan update kr lena" in note
    assert "done-out" in note
    assert "chat" in note.lower()  # aage ka instruction: chat me jawab do


def test_e_reject_also_resumes_with_reason(tmp_path):
    db, settings = _ctx(tmp_path)
    cid = agent.ensure_conversation(db, None, "jarvis plan")
    agent.save_message(db, cid, "user", "jarvis plan update kr lena")
    row = _approval_row(db, settings, tmp_path, cid,
                        status="rejected", ok=0, result="{}")
    injected = approval_resume.inject(
        db, settings, row,
        reason="no need card just print on chat window")
    assert injected is not None
    _cid, note = injected
    assert "reject" in note.lower()
    assert "no need card" in note
    assert "jarvis plan update kr lena" in note


def test_e_pending_card_never_resumes(tmp_path):
    db, settings = _ctx(tmp_path)
    cid = agent.ensure_conversation(db, None, "x")
    row = _approval_row(db, settings, tmp_path, cid, status="pending")
    assert approval_resume.inject(db, settings, row) is None


def test_e_resume_exception_writes_audit_row(tmp_path, monkeypatch):
    from ora_dot import api as api_mod
    db, settings = _ctx(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("resume boom")

    monkeypatch.setattr(approval_resume, "inject", boom)
    app = SimpleNamespace(state=SimpleNamespace(
        db=db, settings=settings, runs=None))
    assert api_mod._resume_after_approval(app, 999) is None
    rows = db.query(
        "SELECT * FROM audit_events WHERE kind = 'approval' "
        "AND action LIKE 'resume%' AND status = 'failed'")
    assert rows, "resume failure must reach the audit, not stay silent"


def test_e_frontend_resume_follow_not_blocked_by_running():
    app_tsx = (Path(__file__).resolve().parents[1]
               / "frontend" / "src" / "App.tsx").read_text(
                   encoding="utf-8")
    assert "res.resume_run && res.resume_note && !running" not in app_tsx
    # Reject bhi resume follow kare (approve jaisa hi rasta).
    reject_block = app_tsx.split("async function handleReject", 1)[1]
    reject_block = reject_block.split("async function", 1)[0]
    assert "resume_run" in reject_block
