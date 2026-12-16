"""Tests for Phase 3: memory, documents, notes — the stores, the new
tools, the agent context injection, and the API endpoints.

No Ollama needed except the smoke test at the bottom (skipped unless
ORA_DOT_SMOKE=1).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, documents, memory, notes
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


# --- memory ---------------------------------------------------------------

def test_memory_propose_approve_list_delete(tmp_path):
    db, _ = _setup(tmp_path)
    r = memory.propose_memory(db, "preferred editor", "preference", "VS Code")
    assert r["ok"] is True
    item = r["item"]
    assert item["status"] == "proposed"
    # Proposed items are NOT in the agent's context.
    assert memory.approved_context(db) == ""

    r2 = memory.approve_memory(db, item["id"])
    assert r2["ok"] is True
    assert r2["item"]["status"] == "approved"
    ctx = memory.approved_context(db)
    assert "preferred editor" in ctx and "VS Code" in ctx

    # Approving twice is an error, not a silent no-op.
    assert memory.approve_memory(db, item["id"])["ok"] is False

    listed = memory.list_memory(db, status="approved")
    assert [i["id"] for i in listed] == [item["id"]]
    assert memory.list_memory(db, status="proposed") == []

    assert memory.delete_memory(db, item["id"])["ok"] is True
    assert memory.get_memory(db, item["id"]) is None
    assert memory.delete_memory(db, item["id"])["ok"] is False


def test_memory_user_add_is_approved_directly(tmp_path):
    db, _ = _setup(tmp_path)
    r = memory.propose_memory(db, "timezone", "fact", "America/Toronto",
                              approved=True)
    assert r["ok"] is True
    assert r["item"]["status"] == "approved"
    assert "America/Toronto" in memory.approved_context(db)


def test_memory_rejects_bad_kind_and_duplicate_key(tmp_path):
    db, _ = _setup(tmp_path)
    assert memory.propose_memory(db, "k", "vibe", "x")["ok"] is False
    assert memory.propose_memory(db, "k", "fact", "")["ok"] is False
    assert memory.propose_memory(db, "  ", "fact", "x")["ok"] is False
    assert memory.propose_memory(db, "k", "fact", "one")["ok"] is True
    dup = memory.propose_memory(db, "k", "fact", "two")
    assert dup["ok"] is False
    assert "already exists" in dup["error"]


# --- documents ------------------------------------------------------------

def test_documents_create_search_get_delete(tmp_path):
    db, settings = _setup(tmp_path)
    r = documents.create_document(db, settings, "Shopping list", "milk, eggs, rice")
    assert r["ok"] is True
    doc = r["document"]
    assert doc["managed"] == 1
    assert Path(doc["path"]).read_text() == "milk, eggs, rice"
    assert (tmp_path / "documents" / f"{doc['id']}.md").is_file()

    # Title search and content search both find it.
    hits = documents.search_documents(db, "shopping")
    assert [h["id"] for h in hits] == [doc["id"]]
    hits = documents.search_documents(db, "eggs")
    assert [h["id"] for h in hits] == [doc["id"]]
    assert "eggs" in hits[0]["snippet"]
    assert documents.search_documents(db, "no-such-word") == []
    assert documents.search_documents(db, "") == []

    got = documents.get_document(db, doc["id"])
    assert got["content"] == "milk, eggs, rice"

    # Update a managed document.
    up = documents.update_document(db, settings, doc["id"], content="milk only")
    assert up["ok"] is True
    assert documents.get_document(db, doc["id"])["content"] == "milk only"

    # Delete removes the file too.
    assert documents.delete_document(db, settings, doc["id"])["ok"] is True
    assert not (tmp_path / "documents" / f"{doc['id']}.md").exists()
    assert documents.get_document(db, doc["id"]) is None
    assert documents.delete_document(db, settings, doc["id"])["ok"] is False


def test_documents_search_tokenizes_multiword_query(tmp_path):
    db, settings = _setup(tmp_path)
    blue = documents.create_document(
        db, settings, "Bluepeak proposal",
        "Bluepeak proposal. Price $52,500 per year. "
        "Training: 2 sessions included.")
    north = documents.create_document(
        db, settings, "Northline proposal",
        "Northline proposal. Price $48,000 per year. "
        "Training is not included.")
    # Matches by content only: no query word in its title or path.
    misc = documents.create_document(
        db, settings, "Misc notes",
        "Remember to check the training calendar before Friday.")
    assert blue["ok"] is True and north["ok"] is True and misc["ok"] is True
    blue_id = blue["document"]["id"]
    north_id = north["document"]["id"]
    misc_id = misc["document"]["id"]

    # The real failing query: no single phrase "Bluepeak Northline
    # training" exists anywhere, but each document holds some of the
    # words — bag-of-words search must return all three.
    hits = documents.search_documents(db, "Bluepeak Northline training")
    assert {h["id"] for h in hits} == {blue_id, north_id, misc_id}
    by_id = {h["id"]: h for h in hits}
    # Title matches keep the title as the snippet.
    assert by_id[blue_id]["snippet"] == "Bluepeak proposal"
    assert by_id[north_id]["snippet"] == "Northline proposal"
    # Content match: snippet is anchored at the first word hit.
    assert "training" in by_id[misc_id]["snippet"].lower()

    # Single word still returns only its document.
    hits = documents.search_documents(db, "Bluepeak")
    assert [h["id"] for h in hits] == [blue_id]
    # Exact title still ranks its document first (it matches both words).
    hits = documents.search_documents(db, "Northline proposal")
    assert hits[0]["id"] == north_id

    # A word no document has matches nothing on its own.
    assert documents.search_documents(db, "no-such-word") == []
    assert documents.search_documents(db, "   ") == []


def test_documents_register_keeps_the_file(tmp_path):
    db, settings = _setup(tmp_path)
    real = tmp_path / "outside.txt"
    real.write_text("do not delete me")
    r = documents.register_document(db, settings, "Outside", str(real))
    assert r["ok"] is True
    assert r["document"]["managed"] == 0
    # Registered documents cannot be updated through the store.
    assert documents.update_document(db, settings, r["document"]["id"],
                                     content="x")["ok"] is False
    # Delete removes the row, never the file.
    assert documents.delete_document(db, settings, r["document"]["id"])["ok"] is True
    assert real.read_text() == "do not delete me"
    # Registering a missing file fails.
    assert documents.register_document(db, settings, "Ghost", str(tmp_path / "nope.txt"))["ok"] is False
    assert documents.create_document(db, settings, "", "x")["ok"] is False


# --- notes ----------------------------------------------------------------

def test_notes_crud_and_search(tmp_path):
    db, _ = _setup(tmp_path)
    r = notes.create_note(db, "Groceries", "buy milk on Friday", tags="home, errands")
    assert r["ok"] is True
    note = r["note"]
    assert note["tags"] == "home, errands"

    up = notes.update_note(db, note["id"], body="buy milk and bread on Friday")
    assert up["ok"] is True
    assert "bread" in up["note"]["body"]

    hits = notes.search_notes(db, "bread")
    assert [h["id"] for h in hits] == [note["id"]]
    assert "bread" in hits[0]["snippet"]
    hits = notes.search_notes(db, "errands")
    assert [h["id"] for h in hits] == [note["id"]]
    assert notes.search_notes(db, "") == []

    assert notes.delete_note(db, note["id"])["ok"] is True
    assert notes.get_note(db, note["id"]) is None
    assert notes.create_note(db, "", "x")["ok"] is False
    assert notes.update_note(db, 999, title="x")["ok"] is False


# --- tools ----------------------------------------------------------------

def test_tools_remember_proposes_never_approves(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "remember",
                 {"key": "likes", "kind": "preference", "content": "short answers"})
    assert r["ok"] is True
    assert r["status"] == "proposed"
    # The model proposed it — it is NOT approved, NOT in context.
    assert memory.approved_context(db) == ""
    assert memory.list_memory(db, status="proposed")[0]["key"] == "likes"
    # Chunk 3 spec change (memory proposals go through the approval
    # engine): the tool call's audit row PLUS the approval request row.
    # Was `== 1`; now each row is named, which is stricter.
    assert audit.count_events(db) == 2
    kinds = sorted((e["kind"], e["action"]) for e in audit.list_events(db))
    assert kinds == [("approval", "request"), ("tool", "remember")]
    # Bad kind fails plainly through the tool too.
    bad = run_tool(db, settings, "remember",
                   {"key": "x", "kind": "vibe", "content": "y"})
    assert bad["ok"] is False


def test_tools_documents_and_notes(tmp_path):
    db, settings = _setup(tmp_path)
    saved = run_tool(db, settings, "save_document",
                     {"title": "Plan", "content": "step one, step two"})
    assert saved["ok"] is True
    found = run_tool(db, settings, "search_documents", {"query": "step two"})
    assert found["ok"] is True
    assert [m["id"] for m in found["matches"]] == [saved["id"]]
    # Update through the tool with id.
    up = run_tool(db, settings, "save_document",
                  {"id": saved["id"], "title": "Plan", "content": "step one only"})
    assert up["ok"] is True
    assert documents.get_document(db, saved["id"])["content"] == "step one only"

    n = run_tool(db, settings, "save_note",
                 {"title": "Idea", "body": "build a birdhouse", "tags": "diy"})
    assert n["ok"] is True
    found_n = run_tool(db, settings, "search_notes", {"query": "birdhouse"})
    assert [m["id"] for m in found_n["matches"]] == [n["id"]]
    up_n = run_tool(db, settings, "save_note",
                    {"id": n["id"], "title": "Idea", "body": "build two birdhouses"})
    assert up_n["ok"] is True
    assert "two birdhouses" in notes.get_note(db, n["id"])["body"]


# --- agent context injection ----------------------------------------------

class _CaptureAdapter:
    """Fake model: records the system prompt, then answers plainly."""

    def __init__(self):
        self.system_prompt = ""

    def chat(self, messages, tools=None, model=None):
        for m in messages:
            if m.get("role") == "system":
                self.system_prompt = m.get("content", "")
        return {"role": "assistant", "content": "noted"}


def test_agent_injects_only_approved_memory(tmp_path):
    db, settings = _setup(tmp_path)
    memory.propose_memory(db, "approved one", "preference", "tea, not coffee",
                          approved=True)
    memory.propose_memory(db, "secret one", "fact", "do not show this")
    adapter = _CaptureAdapter()
    result = agent.run_chat(db, settings, adapter, "hi")
    assert result["reply"] == "noted"
    assert "tea, not coffee" in adapter.system_prompt
    assert "do not show this" not in adapter.system_prompt


def test_agent_injects_document_list_for_document_skill(tmp_path):
    db, settings = _setup(tmp_path)
    documents.create_document(db, settings, "Meeting notes", "decisions inside")
    adapter = _CaptureAdapter()
    result = agent.run_chat(db, settings, adapter, "summarize this document",
                            skill_name="document-summarize")
    assert result["skill"] == "document-summarize"
    assert "Meeting notes" in adapter.system_prompt
    # P0 behaviour change: only document/RAG mode gets the document
    # list now. The old rule (EVERY skill got it) made casual and
    # code turns look like document turns. code-explain gets the
    # one-line hint instead, and no titles.
    adapter2 = _CaptureAdapter()
    agent.run_chat(db, settings, adapter2, "explain this code",
                   skill_name="code-explain")
    assert "Meeting notes" not in adapter2.system_prompt
    assert "Documents in the store" not in adapter2.system_prompt


def test_agent_offers_new_tools_to_matching_skills(tmp_path):
    db, settings = _setup(tmp_path)
    seen: set[str] = set()

    class ToolSpy:
        def chat(self, messages, tools=None, model=None):
            seen.update(t["function"]["name"] for t in (tools or []))
            return {"role": "assistant", "content": "ok"}

    agent.run_chat(db, settings, ToolSpy(), "draft a letter for me",
                   skill_name="document-draft")
    assert "save_document" in seen and "search_documents" in seen
    agent.run_chat(db, settings, ToolSpy(), "organize my notes",
                   skill_name="notes-organize")
    assert "save_note" in seen and "search_notes" in seen
    agent.run_chat(db, settings, ToolSpy(), "hello",
                   skill_name="general-assistant")
    assert "remember" in seen


# --- API ------------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def test_api_memory_flow(tmp_path):
    client = _client(tmp_path)
    # Propose (model path) then approve (user path).
    r = client.post("/api/memory", json={
        "key": "editor", "kind": "preference", "content": "VS Code"})
    assert r.status_code == 200
    item = r.json()["item"]
    assert item["status"] == "proposed"

    r = client.post(f"/api/memory/{item['id']}/approve")
    assert r.status_code == 200
    assert r.json()["item"]["status"] == "approved"

    r = client.get("/api/memory?status=approved")
    assert [m["key"] for m in r.json()["memory"]] == ["editor"]

    # Duplicate key fails; bad kind fails.
    assert client.post("/api/memory", json={
        "key": "editor", "kind": "fact", "content": "x"}).json()["ok"] is False
    assert client.post("/api/memory", json={
        "key": "x", "kind": "vibe", "content": "y"}).json()["ok"] is False

    # Writes are in the audit log.
    events = client.get("/api/audit?limit=10").json()["events"]
    kinds = [(e["kind"], e["action"]) for e in events]
    assert ("memory", "propose") in kinds
    assert ("memory", "approve") in kinds

    r = client.delete(f"/api/memory/{item['id']}")
    assert r.json()["ok"] is True
    assert client.get("/api/memory").json()["memory"] == []


def test_api_documents_and_notes_flow(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/documents", json={
        "title": "Spec", "content": "the spec text"})
    assert r.status_code == 200
    doc = r.json()["document"]
    assert doc["managed"] == 1

    r = client.get(f"/api/documents/{doc['id']}")
    assert r.json()["document"]["content"] == "the spec text"
    r = client.get("/api/documents?q=spec")
    assert [d["id"] for d in r.json()["documents"]] == [doc["id"]]

    r = client.put(f"/api/documents/{doc['id']}", json={"content": "new text"})
    assert r.json()["document"]["content"] == "new text"
    r = client.delete(f"/api/documents/{doc['id']}")
    assert r.json()["ok"] is True
    assert client.get(f"/api/documents/{doc['id']}").json()["error"]

    r = client.post("/api/notes", json={
        "title": "Todo", "body": "call mom", "tags": "home"})
    note = r.json()["note"]
    assert note["tags"] == "home"
    r = client.put(f"/api/notes/{note['id']}", json={"body": "call mom today"})
    assert "today" in r.json()["note"]["body"]
    r = client.get("/api/notes?q=mom")
    assert [n["id"] for n in r.json()["notes"]] == [note["id"]]
    r = client.delete(f"/api/notes/{note['id']}")
    assert r.json()["ok"] is True
    assert client.get("/api/notes").json()["notes"] == []
    assert client.get("/api/notes/999").json()["error"]

