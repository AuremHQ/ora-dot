"""Shell V2 pack v2.1 Lane C — S3 policy/cards/batching + S4 security.

Fixtures: 11 card-plaintext, 12 batch-split, 13 policy-trap,
9 secret-emitter, path-block (realpath/..//symlink/foreign/token/DB).
"""
import base64
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, gates, guard, shell_run
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX shell")


def _setup(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(data_dir=tmp_path / "data", workdir=work)
    settings.data_dir.mkdir(exist_ok=True)
    return db, settings


# ---- fixture 12: batch-split -------------------------------------------

def test_split_batch_read_prefix_write_suffix():
    out = guard.split_batch("ls; echo hi && rm -rf build; npm run build")
    assert out is not None
    assert out["read_steps"] == ["ls", "echo hi"]
    assert out["write_steps"] == ["rm -rf build", "npm run build"]
    assert out["read_command"] == "ls; echo hi"
    assert out["write_command"] == "rm -rf build; npm run build"


def test_split_batch_none_for_pure_or_interleaved_or_pipeline():
    assert guard.split_batch("ls; echo hi") is None          # pure read
    assert guard.split_batch("rm x; npm run build") is None  # pure write
    assert guard.split_batch("rm x; ls") is None             # write first
    assert guard.split_batch("ls; rm x; echo hi") is None    # interleaved
    assert guard.split_batch("cat f | grep x; rm x") is None  # pipeline
    assert guard.split_batch("ls | rm x") is None            # pipe to write
    assert guard.split_batch("") is None
    assert guard.split_batch(None) is None


@posix
def test_mixed_batch_read_runs_free_write_gets_own_card(tmp_path):
    db, s = _setup(tmp_path)
    victim = s.workdir / "keep.txt"
    victim.write_text("x")
    gate = gates.Gate.chat(run_id="r-split")
    r = run_tool(db, s, "shell",
                 {"command": "echo READPART; rm keep.txt"}, gate=gate)
    # Read part already ran (free), write part is on its own card.
    assert r.get("approval_id") and r["ok"] is False
    assert "READPART" in str(r.get("read_part"))
    assert victim.exists()  # write did NOT run
    row = db.query_one("SELECT what, args_json, kind FROM approvals "
                       "WHERE id = ?", (r["approval_id"],))
    assert "rm keep.txt" in row["what"]
    assert "echo READPART" not in row["args_json"]
    assert row["kind"] == "delete"


# ---- fixture 11: card-plaintext -----------------------------------------

def test_card_plaintext_long_command_quotes_dollar_no_base64(tmp_path):
    db, s = _setup(tmp_path)
    cmd = ("Get-Content 'a b.txt' | Select-String 'x$y' ; "
           + "echo " + "z" * 300 + " ; Remove-Item 'old file.txt'")
    what = gates.describe_tool_call("shell", {"command": cmd})[0]
    assert cmd in what                      # whole, no 200-char cut
    assert len(what) > 300
    for line in cmd.split(";"):
        assert line.strip() in what         # chains on own lines
    encoded = base64.b64encode(cmd.encode("utf-16-le")).decode()
    assert encoded not in what
    assert "-EncodedCommand" not in what


def test_audit_plaintext_programs_no_base64_no_secret(tmp_path):
    db, s = _setup(tmp_path)
    secret = "ghp_" + "A" * 30
    run_tool(db, s, "shell", {"command": f"echo {secret}"})
    rows = [r for r in audit.list_events(db, limit=20)
            if r["action"] == "shell"]
    blob = " ".join(f"{r['target']} {r['detail']}" for r in rows)
    assert secret not in blob
    assert base64.b64encode(secret.encode()).decode() not in blob


# ---- fixture 13: policy-trap ---------------------------------------------

def test_policy_trap_no_set_execution_policy_in_backend():
    root = Path(__file__).resolve().parents[1] / "backend"
    hits = []
    for p in root.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        if "Set-ExecutionPolicy" in p.read_text(
                encoding="utf-8", errors="ignore"):
            hits.append(str(p))
    assert hits == []


def test_policy_trap_inline_argv_has_no_bypass():
    argv = shell_run.build_argv("Get-ChildItem", "powershell")
    assert "Bypass" not in argv
    assert "-ExecutionPolicy" not in argv


# ---- fixture 9: secret-emitter --------------------------------------------

@posix
def test_secret_emitter_masked_result_audit_and_stored_approval(tmp_path):
    db, s = _setup(tmp_path)
    secret = "ghp_" + "B" * 30
    r = run_tool(db, s, "shell", {"command": f"echo {secret}"})
    assert secret not in str(r)
    rows = audit.list_events(db, limit=20)
    assert secret not in str(rows)
    # Stored approval result: even a raw executor result is masked
    # before it lands in result_json (state).
    gate = gates.Gate.chat(run_id="r-secret")
    card = run_tool(db, s, "shell", {"command": "pytest -q"}, gate=gate)
    out = gates.approve(
        db, s, card["approval_id"],
        executor=lambda tool, args: {"ok": True, "output": secret})
    assert secret not in str(out)
    row = db.query_one("SELECT result_json FROM approvals WHERE id = ?",
                       (card["approval_id"],))
    assert secret not in (row["result_json"] or "")


def test_secret_shapes_masked_in_envelope_like_dict(tmp_path):
    _, s = _setup(tmp_path)
    env = {"ok": False, "stdout_tail": "token=abc12345secret",
           "stderr": "Authorization: Bearer " + "x" * 30}
    masked = guard.mask_result(s, env)
    assert "abc12345secret" not in str(masked)
    assert "x" * 30 not in str(masked)


# ---- S4 path-block ---------------------------------------------------------

def test_path_block_foreign_dotdot_and_symlink(tmp_path):
    db, s = _setup(tmp_path)
    # workdir = tmp/work; make accounts shape: Users/teji + Users/other
    users = tmp_path / "Users"
    (users / "teji").mkdir(parents=True)
    (users / "other").mkdir()
    (users / "other" / "secret.txt").write_text("x")
    s2 = Settings(data_dir=tmp_path / "data", workdir=users / "teji")
    assert guard.check_shell(
        s2, "type ../other/secret.txt") is not None
    assert guard.check_shell(
        s2, f"type {users / 'other' / 'secret.txt'}") is not None
    if os.name == "posix":
        link = users / "teji" / "link.txt"
        link.symlink_to(users / "other" / "secret.txt")
        assert guard.check_shell(s2, "cat link.txt") is not None
    # own folder still fine
    assert guard.check_shell(s2, "ls") is None


def test_path_block_token_and_db_names_anywhere(tmp_path):
    db, s = _setup(tmp_path)
    for cmd in ("type desktop-token", "cat sub/vault.key",
                "type local.env", f"cat {s.db_path.name}",
                f"cat x/{s.db_path.name}-wal"):
        assert guard.check_shell(s, cmd) is not None, cmd


def test_env_dump_is_never_read_free():
    assert guard.classify("Get-ChildItem Env:") != "read"
    assert guard.classify("env") != "read"
    assert guard.classify("set") != "read"


# ---- S3 model instruction ---------------------------------------------------

def test_shell_description_batches_reads_and_fast_path():
    desc = next(t for t in TOOL_SCHEMAS
                if t["function"]["name"] == "shell")["function"]["description"]
    low = desc.lower()
    assert "read-only" in low and "one call" in low
    assert "write" in low and "separate" in low
    assert "list_dir" in low or "read_file" in low
