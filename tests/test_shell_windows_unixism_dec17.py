"""Dec 17 screenshot (approval #133): model ne Windows par Unix
`head` chalaya, cmd me gaya, raw error user ko dikha, numbered steps
banner/note me dohre, aur andar ki instruction chat note ban gayi.

Chain fix: card banne se PEHLE Windows Unix-ism PowerShell me
translate (ya saaf Hinglish refusal, model dobara likhe), banner
chhota, resume note ka visible hissa internal instruction se alag.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, approval_resume, fix_bot, gates, shell_run, tools
from ora_dot.config import Settings
from ora_dot.database import Database

SCREENSHOT_CMD = (
    r"cd C:\Users\tejis && git clone "
    "https://github.com/AuremHQ/Aurem.git aurem-fix 2>&1 | head -5")


def _setup(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(data_dir=tmp_path / "data", workdir=work)
    settings.data_dir.mkdir(exist_ok=True)
    return db, settings


# ---- translate / refuse (unit) -------------------------------------------

def test_screenshot_command_translates_before_any_card():
    r = shell_run.normalize_windows_command(SCREENSHOT_CMD, "auto",
                                            windows=True)
    assert r["ok"] is True
    assert r["shell"] == "powershell"
    assert "head" not in r["command"]
    assert "Select-Object -First 5" in r["command"]
    assert "git clone https://github.com/AuremHQ/Aurem.git aurem-fix" \
        in r["command"]
    # PowerShell 5.1 me && nahi hota — chain bhi badli hui honi chahiye
    assert "&&" not in r["command"]


def test_tail_grep_ls_cat_pipes_translate():
    cases = [
        ("git log --oneline | tail -3", "Select-Object -Last 3"),
        ("cat notes.txt | grep -i todo", "Select-String"),
        ("ls -la", "Get-ChildItem"),
        ("cat notes.txt", "Get-Content"),
        ("pwd", "Get-Location"),
        ("which git", "Get-Command git"),
    ]
    for cmd, want in cases:
        r = shell_run.normalize_windows_command(cmd, "auto", windows=True)
        assert r["ok"] is True, (cmd, r)
        assert r["shell"] == "powershell", (cmd, r)
        assert want in r["command"], (cmd, r)


def test_untranslatable_unix_refused_in_hinglish_not_raw_cmd_error():
    for cmd in ("sed -i 's/a/b/' notes.txt",
                "awk '{print $1}' notes.txt",
                "find . -name '*.py' -delete"):
        r = shell_run.normalize_windows_command(cmd, "auto", windows=True)
        assert r["ok"] is False, (cmd, r)
        assert r["refused_by"] == "windows-unixism"
        assert "PowerShell" in r["error"]
        assert "is not recognized" not in r["error"]


def test_plain_cmd_bash_and_non_windows_untouched():
    r = shell_run.normalize_windows_command("echo %PATH%", "auto",
                                            windows=True)
    assert r == {"ok": True, "command": "echo %PATH%", "shell": "auto",
                 "changed": False}
    r = shell_run.normalize_windows_command("ls | head -5", "bash",
                                            windows=True)
    assert r["command"] == "ls | head -5" and r["shell"] == "bash"
    r = shell_run.normalize_windows_command("ls | head -5", "auto",
                                            windows=False)
    assert r["command"] == "ls | head -5" and r["shell"] == "auto"


# ---- gate integration: card par translated command ------------------------

def test_card_shows_translated_command_never_head(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(shell_run, "is_windows", lambda: True)
    cid = agent.ensure_conversation(db, None, "clone karo")
    res = tools.run_tool(
        db, settings, "shell",
        {"command": SCREENSHOT_CMD, "timeout_s": 120},
        gate=gates.Gate.chat(run_id="run-unix", conversation_id=cid))
    assert res.get("approval_id"), res
    row = db.query_one("SELECT * FROM approvals WHERE id = ?",
                       (res["approval_id"],))
    args = json.loads(row["args_json"])
    assert args["shell"] == "powershell"
    assert "Select-Object -First 5" in args["command"]
    assert "| head" not in args["command"]
    assert "| head" not in row["what"]


def test_sed_refused_before_card_no_approval_row(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(shell_run, "is_windows", lambda: True)
    cid = agent.ensure_conversation(db, None, "badlo")
    res = tools.run_tool(
        db, settings, "shell",
        {"command": "sed -i 's/a/b/' notes.txt"},
        gate=gates.Gate.chat(run_id="run-sed", conversation_id=cid))
    assert res["ok"] is False
    assert res.get("refused_by") == "windows-unixism"
    assert "PowerShell" in res["error"]
    n = db.query_one("SELECT COUNT(*) AS n FROM approvals")["n"]
    assert n == 0


# ---- resume note: visible hissa alag, instruction model ko hi ------------

def test_saved_note_has_no_internal_instruction_or_numbered_steps(tmp_path):
    db, settings = _setup(tmp_path)
    cid = agent.ensure_conversation(db, None, "why ?")
    agent.save_message(db, cid, "user", "why ?")
    what = ("Run command: " + SCREENSHOT_CMD + "\n"
            r"1) cd C:\Users\tejis" + "\n"
            "2) git clone https://github.com/AuremHQ/Aurem.git "
            "aurem-fix 2>&1\n3) head -5\n(up to 120s)")
    db.execute(
        "INSERT INTO approvals (kind, tool, args_json, what, why, "
        "status, run_id, conversation_id, result_ok, result_json, "
        "created_at) VALUES ('change', 'shell', '{}', ?, '', "
        "'executed', 'run-x', ?, 0, ?, '2026-12-17T22:56:00')",
        (what, cid, json.dumps(
            {"ok": False,
             "output": "'head' is not recognized as an internal or "
                       "external command"})))
    row = db.query_one("SELECT * FROM approvals")
    injected = approval_resume.inject(db, settings, row)
    assert injected is not None
    _cid, model_note = injected
    # model ko instruction milti rahe (resume turn ke liye)
    assert "Ab chat me seedha jawab do" in model_note
    saved = db.query_one(
        "SELECT content FROM messages WHERE role = 'tool' "
        "ORDER BY id DESC LIMIT 1")["content"]
    # user ko dikhne wala saved note: na instruction, na numbered steps
    assert "Ab chat me seedha jawab do" not in saved
    assert "dobara wahi card" not in saved
    assert "1) cd" not in saved
    assert "Approval #" in saved


def test_fix_bot_catches_head_not_recognized_as_mangling():
    r = {"ok": False,
         "output": "'head' is not recognized as an internal or "
                   "external command,"}
    assert fix_bot.is_shell_mangling(r) is True
