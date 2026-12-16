"""AR-3: a session cookie (or password=/token= value) in a tool result
must never reach the database, the chat history or the audit log. The
masked form is [REDACTED:cookie] / [REDACTED:secret]; old rows that
already hold one are cleaned with a report (an audit row with counts,
never the values)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, gates, guard, tools
from ora_dot.config import Settings
from ora_dot.database import Database

COOKIE = "ora_sess=9f8e7d6c5b4a39281706deadbeefCOOKIEVALUE"
RAW = (f"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
       f"Set-Cookie: {COOKIE}; Path=/; HttpOnly\r\n"
       "Set-Cookie: csrf=ZZZtopSecretCsrf99; Path=/\r\n\r\n<html>ok</html>")


def _ctx(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


# --- the masker ---------------------------------------------------------

def test_set_cookie_headers_are_masked_in_text(tmp_path):
    _, s = _ctx(tmp_path)
    out = guard.mask_secrets(s, RAW)
    assert "COOKIEVALUE" not in out and "ZZZtopSecretCsrf99" not in out
    assert out.count("[REDACTED:cookie]") == 2
    assert "HTTP/1.1 200 OK" in out and "<html>ok</html>" in out


def test_request_cookie_header_and_basic_auth_masked(tmp_path):
    _, s = _ctx(tmp_path)
    out = guard.mask_secrets(
        s, "Cookie: a=1; b=SECRETSTUFF\nAuthorization: Basic dXNlcjpwYXNz")
    assert "SECRETSTUFF" not in out and "dXNlcjpwYXNz" not in out


def test_key_value_secrets_masked(tmp_path):
    _, s = _ctx(tmp_path)
    out = guard.mask_secrets(
        s, "curl -d 'password=hunter22xx&user=bob' 'http://x/?token=abcDEF123456&q=1'"
           " -b 'session=SESSIONVALUE99'")
    for leak in ("hunter22xx", "abcDEF123456", "SESSIONVALUE99"):
        assert leak not in out
    assert "user=bob" in out and "q=1" in out


def test_json_secret_fields_masked_even_when_escaped(tmp_path):
    _, s = _ctx(tmp_path)
    plain = guard.mask_secrets(s, '{"password": "pw-SECRET-1", "name": "bob"}')
    esc = guard.mask_secrets(s, '{\\"access_token\\": \\"TOK-SECRET-2\\"}')
    assert "pw-SECRET-1" not in plain and '"name": "bob"' in plain
    assert "TOK-SECRET-2" not in esc


def test_ordinary_text_is_untouched(tmp_path):
    _, s = _ctx(tmp_path)
    text = ("The session started at 5pm. Read our cookie policy. "
            "Tokens are great; a password policy applies. user=bob")
    assert guard.mask_secrets(s, text) == text


def test_mask_result_walks_dicts(tmp_path):
    _, s = _ctx(tmp_path)
    out = guard.mask_result(s, {"ok": True, "stdout": RAW,
                                "headers": [f"Set-Cookie: {COOKIE}"]})
    assert COOKIE not in json.dumps(out)


# --- the three places: approval row, chat history, audit ---------------

def _approved_shell(db, s):
    cmd = "python3 -c \"print('Set-Cookie: " + COOKIE + "; Path=/')\""
    ap = gates.create_approval(
        db, tool="shell", args={"command": cmd}, what="x", why="x",
        files=[], kind="change", source="chat", run_id="r",
        conversation_id=None, settings=s)
    return gates.approve(
        db, s, ap["id"],
        executor=lambda t, a: tools.run_tool(
            db, s, t, a, gate=gates.Gate(origin="approved")))


def test_approval_row_never_stores_the_cookie(tmp_path):
    db, s = _ctx(tmp_path)
    done = _approved_shell(db, s)
    assert done["ok"] is True
    row = db.query_one("SELECT result_json FROM approvals LIMIT 1")
    assert "COOKIEVALUE" not in (row["result_json"] or "")
    # what came back (not the command text itself — the card must show
    # the exact command the user is approving)
    assert "COOKIEVALUE" not in json.dumps(done["result"])
    assert "COOKIEVALUE" not in json.dumps(done["approval"]["result"])


def test_audit_log_never_stores_the_cookie(tmp_path):
    db, s = _ctx(tmp_path)
    _approved_shell(db, s)
    audit.log_event(db, actor="t", kind="x", action="y",
                    detail=f"got {RAW}")
    dump = json.dumps([dict(e) for e in audit.list_events(db)], default=str)
    assert "COOKIEVALUE" not in dump and "ZZZtopSecretCsrf99" not in dump


def test_chat_history_never_stores_a_quoted_cookie(tmp_path):
    db, s = _ctx(tmp_path)

    class Quoting:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant",
                    "content": "The server sent Set-Cookie: " + COOKIE}

    r = agent.run_chat(db, s, Quoting(), "what did the server send?")
    assert "COOKIEVALUE" not in r["reply"]
    stored = " ".join(m["content"] for m in
                      agent.get_history(db, r["conversation_id"]))
    assert "COOKIEVALUE" not in stored


# --- cleaning rows that already hold a cookie (with a report) ----------

def _seed_dirty(db, s):
    ap = gates.create_approval(
        db, tool="shell", args={"command": "curl -i x"}, what="x", why="x",
        files=[], kind="change", source="chat", run_id="r",
        conversation_id=None, settings=s)
    db.execute(
        "UPDATE approvals SET status='executed', result_ok=1, "
        "result_json=? WHERE id=?",
        (json.dumps({"ok": True, "stdout": RAW}), ap["id"]))
    cid = agent.ensure_conversation(db, None, "t")
    agent.save_message(db, cid, "assistant", f"Set-Cookie: {COOKIE}")
    audit.log_event(db, actor="t", kind="x", action="y", detail="clean")
    db.execute("UPDATE audit_events SET detail = ? WHERE detail = 'clean'",
               (f"Set-Cookie: {COOKIE}",))
    return cid


def test_redact_stored_cleans_old_rows_and_reports(tmp_path):
    db, s = _ctx(tmp_path)
    cid = _seed_dirty(db, s)
    report = guard.redact_stored(db, s)
    assert report["approvals"] >= 1 and report["messages"] >= 1
    assert report["audit_events"] >= 1
    alltext = json.dumps(
        [dict(r) for r in db.query("SELECT result_json FROM approvals")]
        + [dict(r) for r in db.query("SELECT content FROM messages")]
        + [dict(r) for r in db.query("SELECT detail FROM audit_events")],
        default=str)
    assert "COOKIEVALUE" not in alltext and "ZZZtopSecretCsrf99" not in alltext
    assert cid  # the chat itself is kept
    # the report is on the record, with counts and no values
    ev = [e for e in audit.list_events(db) if e["action"] == "redact-stored"]
    assert ev and "COOKIEVALUE" not in json.dumps(dict(ev[-1]), default=str)


def test_redact_stored_is_idempotent_and_touches_clean_rows_never(tmp_path):
    db, s = _ctx(tmp_path)
    cid = agent.ensure_conversation(db, None, "t")
    agent.save_message(db, cid, "assistant", "all good, nothing secret")
    first = guard.redact_stored(db, s)
    assert first["messages"] == 0 and first["approvals"] == 0
    _seed_dirty(db, s)
    guard.redact_stored(db, s)
    again = guard.redact_stored(db, s)
    assert again["messages"] == 0 and again["approvals"] == 0


def test_startup_cleans_old_rows_and_reports(tmp_path):
    """The app start runs the cleaning once and says so in the audit log."""
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "t.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_dirty(app.state.db, app.state.settings)
    with TestClient(app):
        pass
    rows = app.state.db.query("SELECT result_json FROM approvals")
    assert all("COOKIEVALUE" not in (r["result_json"] or "") for r in rows)


def test_short_values_and_read_file_content_are_not_over_masked(tmp_path):
    db, s = _ctx(tmp_path)
    _, s2 = db, s
    assert guard.mask_secrets(s2, "short=1 token=2") == "short=1 token=2"
    (tmp_path / "cfg.txt").write_text("api_key=PLAINVALUE12345\n",
                                      encoding="utf-8")
    r = tools.run_tool(db, s, "read_file", {"path": "cfg.txt"})
    assert "PLAINVALUE12345" in r["content"]          # the file asked for
    cookie_file = tmp_path / "hdr.txt"
    cookie_file.write_text(f"Set-Cookie: {COOKIE}\n", encoding="utf-8")
    r2 = tools.run_tool(db, s, "read_file", {"path": "hdr.txt"})
    assert "COOKIEVALUE" not in r2["content"]         # cookies never pass
