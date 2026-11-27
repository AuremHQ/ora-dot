"""Lane M — approval card into the thread + diff view + file card
(ORA Dot v2, Part F Week 2; specs 1, 19, 5b; G47).

Backend proofs:
- diffs.py: unified diff for a new file, an edit, identical text,
  and truncation of a huge diff.
- gates: a write_file approval carries its diff while pending and
  keeps the SAME diff after approval (frozen from the snapshot,
  even if the file changes on disk afterwards). A document save
  has no diff while pending (honest None, not an invented diff).
- "Don't ask this kind again": approving with the flag stores a
  standing grant for that exact file; the next identical write
  runs without a card; a different file still asks; deletes and
  shell can never earn a grant; a failed execution earns no grant;
  revoking the grant makes the action ask again.
- Deny with reason: the reason lands in the audit log and comes
  back on the rejected approval.
- File cards (spec 5b): /api/files/download + /api/files/info —
  unauthenticated is refused, traversal and protected files are
  refused, a missing file is a 404, an allowed file downloads.
- Grants endpoints: the list route is not swallowed by
  /api/approvals/{approval_id} (route-order regression).
- Chat run: pending_approvals in the run result carry the diff,
  so the in-thread card can render at once.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, diffs, gates, tools
from ora_dot.config import Settings
from ora_dot.database import Database

from tests.test_p0_security import LOCAL, _authed_headers, _client
from tests.test_v2_gates import _setup


def _chat_gate(run_id="run-test-1", conversation_id="conv-1"):
    return gates.Gate.chat(run_id=run_id, conversation_id=conversation_id)


def _write_approval(db, settings, path="notes.txt", content="new\n"):
    """Open a write_file approval through the chat gate, like the
    agent loop does. Returns the approval dict (with diff)."""
    result = tools.run_tool(
        db, settings, "write_file",
        {"path": path, "content": content},
        gate=_chat_gate())
    assert result.get("approval") is not None
    return result["approval"]


def _executor(db, settings):
    def run(tool, args):
        return tools.run_tool(
            db, settings, tool, args,
            gate=gates.Gate(origin="approved"))
    return run


# --- diffs.py ---------------------------------------------------------------

def test_diff_new_file_is_all_additions():
    d = diffs.unified_diff(None, "a\nb\n", "new.txt")
    assert d is not None
    assert d["added"] == 2 and d["removed"] == 0
    assert "+a" in d["text"] and "--- a/new.txt" in d["text"]
    assert d["truncated"] is False


def test_diff_edit_counts_added_and_removed():
    d = diffs.unified_diff("a\nb\nc\n", "a\nB\nc\nd\n", "f.txt")
    assert d is not None
    assert d["added"] == 2 and d["removed"] == 1
    assert "-b" in d["text"] and "+B" in d["text"]


def test_diff_identical_text_is_none():
    assert diffs.unified_diff("same\n", "same\n", "f.txt") is None
    assert diffs.summarize("same\n", "same\n") == {"added": 0, "removed": 0}


def test_diff_huge_change_is_truncated_honestly():
    old = "".join(f"line {i}\n" for i in range(500))
    new = "".join(f"LINE {i}\n" for i in range(500))
    d = diffs.unified_diff(old, new, "big.txt")
    assert d is not None
    assert d["truncated"] is True
    assert d["total_lines"] > len(d["text"].split("\n"))
    assert d["added"] == 500 and d["removed"] == 500


# --- gates: diff on the approval --------------------------------------------

def test_pending_write_approval_carries_diff(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "notes.txt").write_text("a\nb\n", encoding="utf-8")
    approval = _write_approval(db, settings, "notes.txt", "a\nB\nc\n")
    assert approval["status"] == "pending"
    diff = approval["diff"]
    assert diff is not None
    assert diff["added"] == 2 and diff["removed"] == 1
    assert "-b" in diff["text"] and "+B" in diff["text"]
    assert approval["grantable"] is True
    assert approval["grant_scope"] == "edits to notes.txt"
    assert approval["conversation_id"] == "conv-1"


def test_pending_new_file_diff_is_all_additions(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "fresh.txt", "hello\n")
    diff = approval["diff"]
    assert diff is not None
    assert diff["added"] == 1 and diff["removed"] == 0


def test_executed_approval_diff_is_frozen_from_snapshot(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "notes.txt").write_text("a\nb\n", encoding="utf-8")
    approval = _write_approval(db, settings, "notes.txt", "a\nB\n")
    before = approval["diff"]
    out = gates.approve(db, settings, approval["id"],
                        executor=_executor(db, settings))
    assert out["ok"] is True
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "a\nB\n"
    # The file changes again behind the approval's back — the receipt
    # diff must still be the one the user approved, from the snapshot.
    (tmp_path / "notes.txt").write_text("totally different\n", encoding="utf-8")
    after = gates.get_approval(db, approval["id"], settings)
    assert after["diff"] == before
    assert after["diff"]["added"] == 1 and after["diff"]["removed"] == 1


def test_pending_document_save_has_no_diff(tmp_path):
    db, settings = _setup(tmp_path)
    result = tools.run_tool(
        db, settings, "save_document",
        {"title": "Doc", "content": "v2"},
        gate=_chat_gate())
    approval = result["approval"]
    assert approval["diff"] is None
    assert approval["grantable"] is False  # new doc: no id, no target


def test_delete_approval_is_never_grantable(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "gone.txt").write_text("x", encoding="utf-8")
    result = tools.run_tool(
        db, settings, "delete_file", {"path": "gone.txt"},
        gate=_chat_gate())
    approval = result["approval"]
    assert approval["kind"] == "delete"
    assert approval["grantable"] is False
    assert approval["grant_scope"] is None


# --- "don't ask this kind again" --------------------------------------------

def test_grant_runs_next_identical_write_without_a_card(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "v1\n")
    out = gates.approve(db, settings, approval["id"],
                        executor=_executor(db, settings),
                        dont_ask_again=True)
    assert out["ok"] is True
    assert out["grant_created"] is True
    assert len(gates.list_standing_grants(db)) == 1
    # The same file, same tool: runs at once, no approval opened.
    result = tools.run_tool(
        db, settings, "write_file",
        {"path": "notes.txt", "content": "v2\n"},
        gate=_chat_gate(run_id="run-test-2"))
    assert result.get("ok") is True
    assert result.get("standing_grant") is True
    assert "approval" not in result
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "v2\n"


def test_grant_covers_only_its_exact_target(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "v1\n")
    gates.approve(db, settings, approval["id"],
                  executor=_executor(db, settings), dont_ask_again=True)
    # A different file still opens a card.
    result = tools.run_tool(
        db, settings, "write_file",
        {"path": "other.txt", "content": "v1\n"},
        gate=_chat_gate(run_id="run-test-2"))
    assert result.get("approval") is not None


def test_delete_and_shell_never_earn_a_grant(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "gone.txt").write_text("x", encoding="utf-8")
    result = tools.run_tool(
        db, settings, "delete_file", {"path": "gone.txt"},
        gate=_chat_gate())
    approval = result["approval"]
    out = gates.approve(db, settings, approval["id"],
                        executor=_executor(db, settings),
                        dont_ask_again=True)
    # First delete confirm only records confirmation 1.
    assert out["approval"]["status"] == "awaiting_second"
    out = gates.approve(db, settings, approval["id"],
                        executor=_executor(db, settings),
                        dont_ask_again=True)
    assert out["ok"] is True
    assert out["grant_created"] is False
    assert gates.list_standing_grants(db) == []

    shell = tools.run_tool(
        db, settings, "shell", {"command": "echo hi"},
        gate=_chat_gate(run_id="run-test-2"))
    out = gates.approve(db, settings, shell["approval"]["id"],
                        executor=_executor(db, settings),
                        dont_ask_again=True)
    assert out["grant_created"] is False
    assert gates.list_standing_grants(db) == []


def test_failed_execution_earns_no_grant(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "v1\n")

    def failing_executor(tool, args):
        return {"ok": False, "error": "disk full (test)"}

    out = gates.approve(db, settings, approval["id"],
                        executor=failing_executor, dont_ask_again=True)
    assert out["ok"] is True  # the approval ran; the tool failed
    assert out["grant_created"] is False
    assert gates.list_standing_grants(db) == []


def test_revoke_grant_makes_the_action_ask_again(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "v1\n")
    gates.approve(db, settings, approval["id"],
                  executor=_executor(db, settings), dont_ask_again=True)
    assert len(gates.list_standing_grants(db)) == 1
    grant = gates.list_standing_grants(db)[0]
    assert gates.revoke_standing_grant(db, grant["tool"], grant["target"]) is True
    assert gates.revoke_standing_grant(db, grant["tool"], grant["target"]) is False
    result = tools.run_tool(
        db, settings, "write_file",
        {"path": "notes.txt", "content": "v3\n"},
        gate=_chat_gate(run_id="run-test-3"))
    assert result.get("approval") is not None


# --- deny with reason ---------------------------------------------------------

def test_deny_with_reason_is_in_the_audit_log(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "v1\n")
    out = gates.reject(db, approval["id"], reason="wrong file")
    assert out["ok"] is True
    assert out["approval"]["status"] == "rejected"
    assert out["approval"]["deny_reason"] == "wrong file"
    rows = db.query(
        "SELECT detail FROM audit_events WHERE kind = 'approval' "
        "AND action = 'reject' ORDER BY id DESC LIMIT 1")
    assert rows and "wrong file" in rows[0]["detail"]


def test_deny_without_reason_still_rejects(tmp_path):
    db, settings = _setup(tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "v1\n")
    out = gates.reject(db, approval["id"])
    assert out["ok"] is True
    assert out["approval"]["status"] == "rejected"
    assert "deny_reason" not in out["approval"]


# --- file downloads (spec 5b) --------------------------------------------------

def test_files_download_and_info(tmp_path):
    client, auth = _authed_headers(tmp_path)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "report.pdf").write_bytes(b"%PDF-fake-bytes")
    # Unauthenticated: refused. (LOCAL host header: without it the
    # test client is the TEST_HOST bypass and auth is skipped.)
    assert client.get(
        "/api/files/download?path=downloads/report.pdf",
        headers=LOCAL).status_code == 401
    assert client.get(
        "/api/files/info?path=downloads/report.pdf",
        headers=LOCAL).status_code == 401
    # Allowed file: bytes + attachment disposition.
    r = client.get(
        "/api/files/download?path=downloads/report.pdf", headers=auth)
    assert r.status_code == 200
    assert r.content == b"%PDF-fake-bytes"
    assert "attachment" in r.headers.get("content-disposition", "")
    # Info: name + size.
    info = client.get(
        "/api/files/info?path=downloads/report.pdf", headers=auth).json()
    assert info["name"] == "report.pdf"
    assert info["size_bytes"] == 15
    assert info["exists"] is True
    # Missing file: 404 on download, exists False on info.
    r = client.get(
        "/api/files/download?path=downloads/nope.pdf", headers=auth)
    assert r.status_code == 404
    info = client.get(
        "/api/files/info?path=downloads/nope.pdf", headers=auth).json()
    assert info["exists"] is False


def test_files_download_refuses_traversal_and_protected(tmp_path):
    client, auth = _authed_headers(tmp_path)
    (tmp_path / "ora.sqlite3").write_text("fake-db", encoding="utf-8")
    # ".." escaping every served root is refused (before any
    # existence check — the file need not exist to prove the refusal).
    r = client.get("/api/files/download?path=../outside.txt", headers=auth)
    assert r.status_code == 403
    # The desktop token is never downloadable.
    r = client.get("/api/files/download?path=desktop-token", headers=auth)
    assert r.status_code == 403
    # The database file is never downloadable.
    r = client.get("/api/files/download?path=ora.sqlite3", headers=auth)
    assert r.status_code == 403
    # An absolute path outside every served root is refused.
    r = client.get("/api/files/download?path=/etc/hostname", headers=auth)
    assert r.status_code == 403


# --- grants endpoints (route order) --------------------------------------------

def test_grants_endpoints_list_and_revoke(tmp_path):
    client, auth = _authed_headers(tmp_path)
    # The list route must answer as the grants list — not be
    # swallowed by /api/approvals/{approval_id} as id "grants".
    r = client.get("/api/approvals/grants", headers=auth)
    assert r.status_code == 200
    assert r.json()["grants"] == []
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    assert gates.add_standing_grant(
        db, "write_file", {"path": "notes.txt"}, settings) is True
    r = client.get("/api/approvals/grants", headers=auth)
    assert r.status_code == 200
    assert len(r.json()["grants"]) == 1
    assert r.json()["grants"][0]["label"] == "edits to notes.txt"
    target = r.json()["grants"][0]["target"]
    r = client.delete(
        f"/api/approvals/grants?tool=write_file&target={target}",
        headers=auth)
    assert r.status_code == 200
    assert client.get("/api/approvals/grants", headers=auth).json()["grants"] == []
    r = client.delete(
        f"/api/approvals/grants?tool=write_file&target={target}",
        headers=auth)
    assert r.status_code == 404


def test_approve_endpoint_with_dont_ask_again(tmp_path):
    client, auth = _authed_headers(tmp_path)
    (tmp_path / "notes.txt").write_text("a\n", encoding="utf-8")
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    approval = _write_approval(db, settings, "notes.txt", "b\n")
    r = client.post(
        f"/api/approvals/{approval['id']}/approve",
        json={"credential_authorized": False, "dont_ask_again": True},
        headers=auth)
    assert r.status_code == 200
    assert r.json()["grant_created"] is True
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "b\n"
    # Deny with reason through the endpoint — a different file, so
    # the standing grant above does not swallow the card.
    (tmp_path / "other.txt").write_text("x\n", encoding="utf-8")
    approval2 = _write_approval(db, settings, "other.txt", "y\n")
    r = client.post(
        f"/api/approvals/{approval2['id']}/reject",
        json={"reason": "not yet"},
        headers=auth)
    assert r.status_code == 200
    assert r.json()["approval"]["status"] == "rejected"
    assert r.json()["approval"]["deny_reason"] == "not yet"


# --- chat run carries the diff ---------------------------------------------------

def test_chat_run_pending_approvals_carry_diff(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "notes.txt").write_text("a\nb\n", encoding="utf-8")

    class WritingAdapter:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                return {"role": "assistant", "content": "",
                        "tool_calls": [
                            {"function": {
                                "name": "write_file",
                                "arguments": {
                                    "path": "notes.txt",
                                    "content": "a\nB\nc\n"}}},
                        ]}
            return {"role": "assistant",
                    "content": "That needs your approval first."}

    result = agent.run_chat(db, settings, WritingAdapter(),
                            "update notes.txt")
    assert len(result["pending_approvals"]) == 1
    diff = result["pending_approvals"][0]["diff"]
    assert diff is not None
    assert diff["added"] == 2 and diff["removed"] == 1
    # The file itself is untouched until the user approves.
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "a\nb\n"
