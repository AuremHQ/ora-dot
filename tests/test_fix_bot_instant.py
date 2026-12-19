"""Fix Bot instant catch (Dec 17): tool error -> turant event;
PowerShell compound mangling -> simple-command retry (read-only
pieces only; a mutating piece is needs_approval, never retried)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import fix_bot, gates, shell_run, tools
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


@pytest.fixture(autouse=True)
def _clean():
    fix_bot.clear_for_tests()
    yield
    fix_bot.clear_for_tests()


def _setup(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(data_dir=tmp_path / "data", workdir=work)
    settings.data_dir.mkdir(exist_ok=True)
    return db, settings


# ---- contract: record / recent / update / clear -------------------------

def test_record_recent_update_contract_and_scrub():
    ev = fix_bot.record({
        "tool": "shell", "title": "Tool failed: shell",
        "step": "run", "status": "caught",
        "detail": "token=supersecretvalue " + "x" * 900})
    assert ev["id"] and isinstance(ev["ts"], float)
    assert ev["status"] == "caught"
    assert "supersecretvalue" not in ev["detail"]
    assert len(ev["detail"]) <= 500
    assert fix_bot.recent()[0]["id"] == ev["id"]
    upd = fix_bot.update(ev["id"], status="fixed", step="retry")
    assert upd["status"] == "fixed" and upd["step"] == "retry"
    assert fix_bot.recent(1)[0]["status"] == "fixed"
    assert fix_bot.update("no-such-id", status="fixed") is None


def test_record_bounded_50_and_bad_status_and_junk_fail_open():
    for i in range(60):
        fix_bot.record({"tool": "t", "title": f"e{i}",
                        "status": "bogus", "detail": "d"})
    rows = fix_bot.recent(100)
    assert len(rows) == 50
    assert rows[0]["title"] == "e59"          # newest first
    assert all(r["status"] == "caught" for r in rows)
    assert fix_bot.record(None)["status"] == "caught"   # never raises
    assert fix_bot.recent("junk")               # never raises


# ---- instant catch in run_tool ------------------------------------------

def test_run_tool_failure_caught_instantly(tmp_path):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "read_file",
                 {"path": str(s.workdir / "missing.txt")})
    assert r["ok"] is False
    rows = fix_bot.recent()
    assert len(rows) == 1
    assert rows[0]["tool"] == "read_file"
    # Generic failure par auto-fix chal hi nahi raha — sach
    # "waiting" hai, latka "caught" 0% nahi (Teji 19:22).
    assert rows[0]["status"] == "waiting"
    assert rows[0]["reason"]
    assert rows[0]["detail"]


def test_run_tool_audit_events_false_suppresses(tmp_path):
    db, s = _setup(tmp_path)
    r = run_tool(db, s, "read_file",
                 {"path": str(s.workdir / "missing.txt")},
                 audit_events=False)
    assert r["ok"] is False
    assert fix_bot.recent() == []


def test_needs_approval_is_not_caught(tmp_path):
    db, s = _setup(tmp_path)
    gate = gates.Gate.chat(run_id="r-fixbot")
    r = run_tool(db, s, "shell", {"command": "Remove-Item x"},
                 gate=gate)
    assert r["ok"] is False and r.get("approval_id")
    assert fix_bot.recent() == []


@pytest.mark.parametrize("result", [
    {"ok": True},
    {"ok": False, "held_for_review": {"x": 1}, "error": "held"},
    {"ok": False, "refused_by": "deny", "error": "refused"},
    {"ok": False, "paused": True, "error": "paused"},
    {"ok": False, "approval_id": "a1",
     "error": "needs approval — the user must approve"},
])
def test_decisions_are_not_caught(result):
    assert fix_bot.observe_tool_result("shell", result) is None
    assert fix_bot.recent() == []


# ---- shell mangling: split + corrected quoting ---------------------------

def test_split_simple_commands_respects_quotes_and_braces():
    cmd = 'echo "a;b" && echo \'c|d\' | echo e; if ($x) { echo f; echo g }'
    assert fix_bot.split_simple_commands(cmd) == [
        'echo "a;b"', "echo 'c|d'", "echo e",
        "if ($x) { echo f; echo g }"]
    assert fix_bot.split_simple_commands("") == []
    assert fix_bot.correct_quoting('echo \\"hi\\"') == 'echo "hi"'


def _fake_run_factory(monkeypatch, outcomes):
    calls = []

    def fake(settings, command, *, cwd=None, timeout_s=None,
             shell="auto", on_output=None, run_id=None):
        calls.append({"command": command, "shell": shell})
        return dict(outcomes[min(len(calls) - 1, len(outcomes) - 1)])

    monkeypatch.setattr(shell_run, "run", fake)
    return calls


_MANGLED = {"ok": False, "returncode": 1,
            "error": '") was unexpected at this time.',
            "output": '") was unexpected at this time.'}


def test_mangling_retry_read_pieces_fixed(tmp_path, monkeypatch):
    db, s = _setup(tmp_path)
    calls = _fake_run_factory(monkeypatch, [
        _MANGLED,
        {"ok": True, "returncode": 0, "output": "one\n"},
        {"ok": True, "returncode": 0, "output": "two\n"},
    ])
    r = run_tool(db, s, "shell",
                 {"command": 'echo one; echo \\"two\\"'})
    assert r["ok"] is True
    assert "one" in r["output"] and "two" in r["output"]
    assert r["fix_bot"]["status"] == "fixed"
    # retry = simple commands, corrected quoting, via powershell
    assert calls[1:] == [
        {"command": "echo one", "shell": "powershell"},
        {"command": 'echo "two"', "shell": "powershell"}]
    rows = fix_bot.recent()
    assert len(rows) == 1 and rows[0]["status"] == "fixed"


def test_mangling_mutating_piece_needs_approval_no_retry(
        tmp_path, monkeypatch):
    db, s = _setup(tmp_path)
    calls = _fake_run_factory(monkeypatch, [_MANGLED])
    # _shell directly = the already-approved execution path; the
    # retry itself must still refuse a mutating piece.
    r = tools._shell(db, s,
                     {"command": "echo one; Remove-Item x"})
    assert r["ok"] is False
    assert r["error"] == _MANGLED["error"]     # original preserved
    assert len(calls) == 1                     # NO retry ran
    rows = fix_bot.recent()
    assert len(rows) == 1
    assert rows[0]["status"] == "needs_approval"


def test_mangling_retry_failure_could_not_fix_original_kept(
        tmp_path, monkeypatch):
    db, s = _setup(tmp_path)
    calls = _fake_run_factory(monkeypatch, [
        {"ok": False, "returncode": 1,
         "error": "ParserError: Missing closing '}'",
         "output": "ParserError: Missing closing '}'"},
        {"ok": True, "returncode": 0, "output": "one\n"},
        {"ok": False, "returncode": 1, "error": "still broken",
         "output": "still broken"},
    ])
    r = tools._shell(db, s, {"command": "echo one; echo two"})
    assert r["ok"] is False
    assert "ParserError" in r["error"]         # original preserved
    assert len(calls) == 3                     # one retry round only
    assert fix_bot.recent()[0]["status"] == "could_not_fix"


def test_mangling_too_many_pieces_no_retry(tmp_path, monkeypatch):
    db, s = _setup(tmp_path)
    calls = _fake_run_factory(monkeypatch, [_MANGLED])
    cmd = "; ".join(f"echo {i}" for i in range(6))
    r = tools._shell(db, s, {"command": cmd})
    assert r["ok"] is False and r["error"] == _MANGLED["error"]
    assert len(calls) == 1
    assert fix_bot.recent()[0]["status"] == "could_not_fix"


def test_plain_failure_is_not_retried(tmp_path, monkeypatch):
    db, s = _setup(tmp_path)
    calls = _fake_run_factory(monkeypatch, [
        {"ok": False, "returncode": 1, "error": "file not found",
         "output": "file not found"}])
    r = tools._shell(db, s, {"command": "echo one; echo two"})
    assert r["ok"] is False
    assert len(calls) == 1
    assert fix_bot.recent() == []   # run_tool catches it, not _shell
