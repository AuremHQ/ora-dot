"""Sidebar v3 chunk 3: Memory proposals go through the approval engine.

A proposed memory item opens a pending approval (so the Approvals badge
counts it). Approve from the card, the Memory pane or the Approvals
pane all end in ONE approved item; a second approve is blocked.
Reject = the proposal is deleted and the audit log says 'reject'.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_local_voice import _authed_client


def _propose(client, h, key="likes-tea", content="User likes green tea."):
    r = client.post("/api/memory", headers=h, json={
        "key": key, "kind": "preference", "content": content})
    assert r.json()["ok"], r.text
    return r.json()["item"]


def _pending(client, h):
    rows = client.get("/api/approvals", headers=h).json()["approvals"]
    return [a for a in rows if a["status"] == "pending"
            and a["tool"] == "memory_approve"]


def test_proposal_opens_one_pending_approval(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h)
    p = _pending(c, h)
    assert len(p) == 1
    assert p[0]["args"] == {"item_id": item["id"]}
    assert p[0]["source"] == "memory"


def test_user_added_approved_memory_opens_no_approval(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/memory", headers=h, json={
        "key": "k", "kind": "fact", "content": "x", "approved": True})
    assert r.json()["ok"]
    assert _pending(c, h) == []


def test_approve_from_approvals_pane_approves_the_item(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h)
    ap = _pending(c, h)[0]
    r = c.post(f"/api/approvals/{ap['id']}/approve", headers=h).json()
    assert r["ok"] and r["result"]["ok"]
    got = c.get("/api/memory", headers=h).json()["memory"]
    assert [m["status"] for m in got if m["id"] == item["id"]] == ["approved"]
    assert _pending(c, h) == []


def test_approve_from_memory_closes_the_approval(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h)
    assert c.post(f"/api/memory/{item['id']}/approve", headers=h).json()["ok"]
    assert _pending(c, h) == []
    # the approval row is decided, so the Approvals pane cannot approve twice
    rows = c.get("/api/approvals", headers=h).json()["approvals"]
    assert [a["status"] for a in rows if a["tool"] == "memory_approve"] \
        == ["executed"]


def test_double_approve_is_blocked_both_ways(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h)
    ap = _pending(c, h)[0]
    assert c.post(f"/api/approvals/{ap['id']}/approve", headers=h).json()["ok"]
    again = c.post(f"/api/approvals/{ap['id']}/approve", headers=h).json()
    assert again["ok"] is False
    again2 = c.post(f"/api/memory/{item['id']}/approve", headers=h).json()
    assert again2["ok"] is False
    assert len([m for m in c.get("/api/memory", headers=h).json()["memory"]
                if m["status"] == "approved"]) == 1


def test_reject_from_approvals_deletes_the_proposal_and_audits(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h)
    ap = _pending(c, h)[0]
    r = c.post(f"/api/approvals/{ap['id']}/reject", headers=h, json={}).json()
    assert r["ok"]
    assert [m for m in c.get("/api/memory", headers=h).json()["memory"]
            if m["id"] == item["id"]] == []
    ev = c.get("/api/audit", headers=h).json()["events"]
    assert any(e["kind"] == "memory" and e["action"] == "reject"
               and e["target"] == "likes-tea" for e in ev)


def test_reject_from_memory_card_audits_reject_and_closes_approval(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h)
    assert c.delete(f"/api/memory/{item['id']}", headers=h).json()["ok"]
    assert _pending(c, h) == []
    ev = c.get("/api/audit", headers=h).json()["events"]
    assert any(e["kind"] == "memory" and e["action"] == "reject" for e in ev)


def test_forget_approved_item_audits_delete(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/memory", headers=h, json={
        "key": "k2", "kind": "fact", "content": "y", "approved": True}).json()
    c.delete(f"/api/memory/{r['item']['id']}", headers=h)
    ev = c.get("/api/audit", headers=h).json()["events"]
    assert any(e["kind"] == "memory" and e["action"] == "delete" for e in ev)


def test_remember_tool_proposal_also_opens_an_approval(tmp_path):
    from ora_dot import tools
    from ora_dot.config import Settings
    from ora_dot.database import Database

    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    out = tools._remember(db, s, {"key": "a", "kind": "fact", "content": "b"})
    assert out["ok"]
    rows = db.query("SELECT tool, source FROM approvals WHERE status='pending'")
    assert [(r["tool"], r["source"]) for r in rows] == [("memory_approve", "memory")]


def test_memory_approve_is_not_a_model_tool(tmp_path):
    from ora_dot import tools

    assert "memory_approve" not in tools.TOOLS if hasattr(tools, "TOOLS") \
        else True
    from ora_dot.config import Settings
    from ora_dot.database import Database

    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    res = tools.run_tool(db, s, "memory_approve", {"item_id": 1})
    assert res.get("ok") is False


def test_endpoints_need_the_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    anon = {"host": "127.0.0.1:8898"}
    assert c.get("/api/memory", headers=anon).status_code == 401
    # mutating calls without the token are refused (the app answers 403)
    assert c.post("/api/memory/1/approve", headers=anon).status_code in (401, 403)
    assert c.delete("/api/memory/1", headers=anon).status_code in (401, 403)


def test_injection_in_key_is_just_text(tmp_path):
    c, h = _authed_client(tmp_path)
    item = _propose(c, h, key="x'; DROP TABLE approvals;--", content="{\"$ne\": 1}")
    assert item["key"].startswith("x'")
    assert c.get("/api/approvals", headers=h).status_code == 200
