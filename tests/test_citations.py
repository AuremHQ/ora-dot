"""P2 acceptance tests — claim-level citations.

The model is shown ONLY the passage IDs the tools returned in this
run. The backend verifies every cited ID against that allowed set:
verified citations carry their real excerpt; invented IDs land in
citations_invalid and are never attached. Missing evidence is said
plainly ("Selected documents mein nahi mila") and cites nothing.

Fixtures reuse the P0 two proposals: Northline $48,000 / 6 weeks,
Bluepeak $52,500 / 4 weeks. Fake adapters only — no Ollama needed.
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, citations, documents, skills  # noqa: E402
from ora_dot.config import Settings  # noqa: E402
from ora_dot.database import Database  # noqa: E402
from ora_dot.tools import run_tool  # noqa: E402

COMPARE_QUESTION = (
    "Compare the Northline and Bluepeak proposals: price, timeline, "
    "and what each one excludes. Which one costs less and which one "
    "finishes sooner?"
)

NORTHLINE = (
    "Northline proposal: price $48,000, timeline 6 weeks. "
    "Excludes data migration and training."
)
BLUEPEAK = (
    "Bluepeak proposal: price $52,500, timeline 4 weeks. "
    "Excludes licences and support after 30 days."
)
NORTHLINE_REVISED = (
    "Northline proposal (revised): price $45,000, timeline 5 weeks. "
    "Excludes data migration and training."
)


# --- helpers ---------------------------------------------------------------

def _client(tmp_path, adapter):
    """The real app, with a tmp database and the given model adapter."""
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.adapter = adapter
    return TestClient(app)


def _seed_proposals(db, settings):
    documents.create_document(db, settings, "Northline proposal", NORTHLINE)
    documents.create_document(db, settings, "Bluepeak proposal", BLUEPEAK)


def _start_chat(client, message=COMPARE_QUESTION, skill="document-compare"):
    r = client.post("/api/chat", json={"message": message, "skill": skill})
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["run_id"].startswith("run-")
    return run


def _get_run(client, run_id):
    r = client.get(f"/api/chat/runs/{run_id}")
    assert r.status_code == 200, r.text
    return r.json()


def _wait_for_done(client, run_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _get_run(client, run_id)
        if last["status"] == "done":
            return last
        time.sleep(0.02)
    raise AssertionError(
        f"run {run_id} never finished; last state: {last}")


def _collect_passage_ids(messages):
    """Passage IDs the tools returned, as the model would see them."""
    ids = []
    for m in messages:
        if m.get("role") != "tool":
            continue
        try:
            data = json.loads(m.get("content") or "{}")
        except ValueError:
            continue
        for match in data.get("matches") or []:
            if match.get("passage_id"):
                ids.append(match["passage_id"])
        for p in data.get("passages") or []:
            if p.get("passage_id"):
                ids.append(p["passage_id"])
    return ids


# --- fake adapters ---------------------------------------------------------

class CiteFromToolResultsAdapter:
    """Searches by price, then cites exactly the passage IDs the tools
    returned — the honest model path."""

    def __init__(self):
        self.calls = 0

    def _tool_call(self, query):
        return {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "search_documents",
                          "arguments": {"query": query}}},
        ]}

    def _answer(self, messages):
        ids = _collect_passage_ids(messages)
        assert len(ids) == 2, f"expected 2 retrieved passages, got {ids}"
        return {"role": "assistant", "content": (
            f"Northline costs $48,000 [{ids[0]}]. "
            f"Bluepeak costs $52,500 [{ids[1]}]. "
            "Northline is cheaper; Bluepeak finishes sooner.")}

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return self._tool_call("$48,000")
        if self.calls == 2:
            return self._tool_call("$52,500")
        return self._answer(messages)

    async def achat(self, messages, tools=None, model=None):
        return self.chat(messages, tools, model)


class InventingAdapter:
    """No tool calls at all — cites an ID it never retrieved."""

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content":
                "Northline costs $48,000 [d99-p0]. Trust me."}

    async def achat(self, messages, tools=None, model=None):
        return self.chat(messages, tools, model)


class MissingPriceAdapter:
    """Searches for the training price, then says plainly it is not
    in the selected documents — and cites nothing."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "search_documents",
                              "arguments": {"query": "training"}}},
            ]}
        return {"role": "assistant", "content":
                citations.MISSING_EVIDENCE_TEXT + "."}

    async def achat(self, messages, tools=None, model=None):
        return self.chat(messages, tools, model)


class ConflictAdapter(CiteFromToolResultsAdapter):
    """Same as the honest adapter, but the two retrieved passages
    disagree on the Northline price (original vs revised)."""

    def _tool_call(self, query):
        return {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "search_documents",
                          "arguments": {"query": query}}},
        ]}

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return self._tool_call("$48,000")
        if self.calls == 2:
            return self._tool_call("$45,000")
        ids = _collect_passage_ids(messages)
        assert len(ids) == 2, f"expected 2 retrieved passages, got {ids}"
        return {"role": "assistant", "content": (
            f"The Northline price is $48,000 [{ids[0]}], but the revised "
            f"proposal says $45,000 [{ids[1]}] — the two revisions conflict.")}

    async def achat(self, messages, tools=None, model=None):
        return self.chat(messages, tools, model)


class UnreadableAdapter:
    """Cites the would-be passage ID of a document whose file is gone."""

    def __init__(self, doc_id):
        self.doc_id = doc_id

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content":
                f"The price is in the proposal [d{self.doc_id}-p0]."}

    async def achat(self, messages, tools=None, model=None):
        return self.chat(messages, tools, model)


class CapturingAdapter:
    """Records the system prompt, then answers plainly."""

    def __init__(self):
        self.system_prompt = ""

    def chat(self, messages, tools=None, model=None):
        self.system_prompt = messages[0]["content"]
        return {"role": "assistant", "content": "Hello."}

    async def achat(self, messages, tools=None, model=None):
        return self.chat(messages, tools, model)


# --- passage plumbing ------------------------------------------------------

def test_passage_ids_stable_and_resolvable(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    doc = documents.create_document(
        db, settings, "Two parts",
        "First paragraph about price.\n\nSecond paragraph about timeline.")["document"]
    first = documents.get_passages(db, doc["id"])
    second = documents.get_passages(db, doc["id"])
    assert [p["passage_id"] for p in first] == [p["passage_id"] for p in second]
    assert first[0]["passage_id"] == f"d{doc['id']}-p0"
    assert first[1]["passage_id"] == f"d{doc['id']}-p1"
    resolved = documents.resolve_passage(db, first[1]["passage_id"])
    assert resolved is not None
    assert "timeline" in resolved["excerpt"]
    assert resolved["doc_id"] == doc["id"]
    assert resolved["title"] == "Two parts"
    assert documents.parse_passage_id("d12-p3") == (12, 3)
    assert documents.parse_passage_id("nope") is None
    assert documents.parse_passage_id("") is None
    assert documents.resolve_passage(db, "d999-p0") is None
    assert documents.resolve_passage(db, f"d{doc['id']}-p99") is None


def test_search_returns_passage_id_for_content_match(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    hits = documents.search_documents(db, "$48,000")
    assert len(hits) == 1
    assert hits[0]["title"] == "Northline proposal"
    pid = hits[0]["passage_id"]
    assert pid is not None
    resolved = documents.resolve_passage(db, pid)
    assert resolved is not None
    assert "$48,000" in resolved["excerpt"]
    # A title-only match retrieves no passage: the snippet is the
    # title, not document text, so there is nothing to cite.
    hits = documents.search_documents(db, "Northline proposal")
    assert hits[0]["passage_id"] is None


def test_unreadable_file_has_no_passages(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    target = tmp_path / "gone.txt"
    target.write_text("price $48,000 in here", encoding="utf-8")
    doc = documents.register_document(
        db, settings, "Gone doc", str(target))["document"]
    assert documents.get_passages(db, doc["id"])
    target.unlink()
    assert documents.get_passages(db, doc["id"]) == []
    assert documents.resolve_passage(db, f"d{doc['id']}-p0") is None
    assert documents.search_documents(db, "$48,000") == []


# --- acceptance: happy path ------------------------------------------------

def test_happy_path_compare_both_cited(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    with _client(tmp_path, CiteFromToolResultsAdapter()) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(client)
        done = _wait_for_done(client, started["run_id"])
        result = done["result"]
        assert result["status"] == "ok"
        assert len(result["citations"]) == 2
        excerpts = " ".join(c["excerpt"] for c in result["citations"])
        assert "$48,000" in excerpts
        assert "$52,500" in excerpts
        assert result["citations_invalid"] == []
        assert result["missing_evidence"] is False
        # The citations were saved: the API serves them for this run.
        r = client.get(f"/api/chat/runs/{started['run_id']}/citations")
        assert r.status_code == 200
        assert len(r.json()["citations"]) == 2


def test_invented_citation_rejected(tmp_path):
    """The search-miss bug's shape: 0 tool calls, an invented answer.
    The reply text stands (it is the model's words), but NO citation
    is attached to it."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    with _client(tmp_path, InventingAdapter()) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(client)
        done = _wait_for_done(client, started["run_id"])
        result = done["result"]
        assert result["citations"] == []
        assert result["citations_invalid"] == ["d99-p0"]
        assert result["missing_evidence"] is False
        assert "[d99-p0]" in result["reply"]
        r = client.get(f"/api/chat/runs/{started['run_id']}/citations")
        assert r.json()["citations"] == []


def test_missing_price_no_citation(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    with _client(tmp_path, MissingPriceAdapter()) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(
            client,
            message="What is the price of the Northline training?")
        done = _wait_for_done(client, started["run_id"])
        result = done["result"]
        assert citations.MISSING_EVIDENCE_TEXT in result["reply"]
        assert result["citations"] == []
        assert result["citations_invalid"] == []
        assert result["missing_evidence"] is True


def test_conflicting_revisions_both_cited(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    documents.create_document(db, settings, "Northline proposal", NORTHLINE)
    documents.create_document(
        db, settings, "Northline proposal (revised)", NORTHLINE_REVISED)
    with _client(tmp_path, ConflictAdapter()) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(
            client, message="What is the Northline price?")
        done = _wait_for_done(client, started["run_id"])
        result = done["result"]
        assert len(result["citations"]) == 2
        excerpts = " ".join(c["excerpt"] for c in result["citations"])
        assert "$48,000" in excerpts
        assert "$45,000" in excerpts
        assert result["citations_invalid"] == []
        assert result["missing_evidence"] is False


def test_unreadable_file_citation_invalid(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    target = tmp_path / "gone.txt"
    target.write_text("Northline proposal: price $48,000.", encoding="utf-8")
    doc = documents.register_document(
        db, settings, "Gone proposal", str(target))["document"]
    target.unlink()
    with _client(tmp_path, UnreadableAdapter(doc["id"])) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(
            client, message="What is the price in the gone proposal?")
        done = _wait_for_done(client, started["run_id"])
        result = done["result"]
        assert result["citations"] == []
        assert result["citations_invalid"] == [f"d{doc['id']}-p0"]
        # It cited something invalid, so this is not "missing evidence"
        # — it is an unverifiable reference.
        assert result["missing_evidence"] is False


# --- acceptance: follow-up after restart -----------------------------------

def test_citations_survive_restart(tmp_path):
    """A cited follow-up after restart: the run registry is empty, but
    the citations live in the database file, and the excerpt still
    resolves from the document file."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    with _client(tmp_path, CiteFromToolResultsAdapter()) as client:
        client.app.state.db = db
        client.app.state.settings = settings
        started = _start_chat(client)
        done = _wait_for_done(client, started["run_id"])
        assert len(done["result"]["citations"]) == 2
        run_id = started["run_id"]
        first_pid = done["result"]["citations"][0]["passage_id"]
    # Simulate a restart: a fresh Database on the same file, and a
    # fresh app whose run registry knows nothing about run 1.
    db2 = Database(tmp_path / "test.sqlite3")
    saved = citations.get_run_citations(db2, run_id)
    assert len(saved) == 2
    assert saved[0]["passage_id"] == first_pid
    assert "$48,000" in saved[0]["excerpt"]
    assert citations.get_citation(db2, first_pid) is not None
    with _client(tmp_path, CiteFromToolResultsAdapter()) as client2:
        client2.app.state.db = db2
        client2.app.state.settings = settings
        r = client2.get(f"/api/chat/runs/{run_id}/citations")
        assert r.status_code == 200
        assert len(r.json()["citations"]) == 2
        r = client2.get(f"/api/citations/{first_pid}")
        assert r.status_code == 200
        assert "$48,000" in r.json()["citation"]["excerpt"]
        r = client2.get("/api/citations/d999-p0")
        assert r.status_code == 404
        r = client2.get("/api/chat/runs/run-nope/citations")
        assert r.status_code == 200
        assert r.json()["citations"] == []


# --- routing gap: docs list for every skill -------------------------------

def test_docs_list_injected_only_in_document_mode(tmp_path):
    """P0 behaviour change (reverses the old test of the same name):
    the document list goes ONLY to document/RAG mode now — a
    general turn must not see the store's titles, or every casual
    greeting looks like a document turn and can raise the
    "No sources" flag. A document skill still gets the list."""
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    _seed_proposals(db, settings)
    adapter = CapturingAdapter()
    result = agent.run_chat(
        db, settings, adapter, "hi there",
        skill_name="general-assistant")
    assert result["skill"] == "general-assistant"
    assert "Documents in the store" not in adapter.system_prompt
    assert "Northline proposal" not in adapter.system_prompt
    # The one-line general hint replaces the citation instruction.
    assert "Use search_documents only if the user asks about their " \
           "saved documents." in adapter.system_prompt
    adapter2 = CapturingAdapter()
    result2 = agent.run_chat(
        db, settings, adapter2, "summarize this document",
        skill_name="document-summarize")
    assert result2["skill"] == "document-summarize"
    assert "Documents in the store" in adapter2.system_prompt
    assert "Northline proposal" in adapter2.system_prompt
    assert "Bluepeak proposal" in adapter2.system_prompt


def test_read_file_yields_passage_ids(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    doc = documents.create_document(
        db, settings, "Northline proposal", NORTHLINE)["document"]
    result = run_tool(db, settings, "read_file", {"path": doc["path"]})
    assert result["ok"] is True
    assert result["passages"]
    pid = result["passages"][0]["passage_id"]
    resolved = documents.resolve_passage(db, pid)
    assert resolved is not None
    assert "$48,000" in resolved["excerpt"]
    # A file outside the store yields no citable passages.
    stray = tmp_path / "stray.txt"
    stray.write_text("nothing citable here", encoding="utf-8")
    result = run_tool(db, settings, "read_file", {"path": str(stray)})
    assert result["ok"] is True
    assert "passages" not in result


def test_verify_web_sources():
    # A link is a source only when this run retrieved it; an invented
    # link is invalid, never attached.
    allowed = {"https://example.com/weather", "https://example.com/news"}
    reply = ("Sunny in Brampton. See https://example.com/weather and "
             "https://example.com/made-up.")
    checked = citations.verify_web_sources(reply, allowed)
    assert checked["web_sources"] == ["https://example.com/weather"]
    assert checked["invalid"] == ["https://example.com/made-up"]
    # A URL at the end of a sentence keeps its full stop out.
    assert citations.extract_urls("See https://example.com/news.") == [
        "https://example.com/news"]
    assert citations.extract_urls("nothing here") == []
