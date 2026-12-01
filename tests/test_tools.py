"""Tests for tools: read/write file, list dir — each call audited.
Dot v2 (Permission Model v2): the shell is back behind the approval
gate. A shell call with no approval is refused and spawns nothing;
with an approval (direct API call = the user doing it directly) it
runs. The safety property is unchanged — nothing runs without the
user — only the mechanism changed (gate, not a ban)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def test_shell_without_approval_spawns_nothing(tmp_path):
    """Dot v2 gate: the model asking for a shell command with no
    approval gets a refusal, audited, and no process ever spawns — a
    command that would create a file must leave nothing behind."""
    from ora_dot.gates import Gate

    db, settings = _setup(tmp_path)
    canary = tmp_path / "shell-canary.txt"
    r = run_tool(db, settings, "shell",
                 {"command": f"echo pwned > {canary}"},
                 gate=Gate.chat())
    assert r["ok"] is False
    assert "approval" in r["error"]
    assert r.get("approval_id")
    assert not canary.exists()
    ev = audit.list_events(db)[0]
    assert ev["action"] == "shell"
    assert ev["status"] == "pending"
    assert "pwned" not in ev["target"]


def test_shell_runs_with_direct_user_call(tmp_path):
    """A direct call is the user doing it directly (the /api/tools/run
    endpoint with the desktop token), so it runs — the gate is about
    Dot acting on its own, not about the user running their command."""
    db, settings = _setup(tmp_path)
    canary = tmp_path / "shell-ran.txt"
    r = run_tool(db, settings, "shell",
                 {"command": f"echo hello-ora-dot > {canary}"})
    assert r["ok"] is True
    assert r["returncode"] == 0
    assert canary.read_text().strip() == "hello-ora-dot"
    assert audit.count_events(db) == 1


def test_write_then_read_file(tmp_path):
    db, settings = _setup(tmp_path)
    w = run_tool(db, settings, "write_file",
                 {"path": "sub/note.txt", "content": "ora dot was here"})
    assert w["ok"] is True
    r = run_tool(db, settings, "read_file", {"path": "sub/note.txt"})
    assert r["ok"] is True
    # Trust & honesty (lane L): file content reaches the model wrapped
    # in UNTRUSTED markers — the text is still there, marked as data.
    assert "ora dot was here" in r["content"]
    assert r["content"].startswith("[UNTRUSTED CONTENT")
    assert r["untrusted"] is True
    assert audit.count_events(db) == 2


def test_list_dir(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "a.txt").write_text("a")
    r = run_tool(db, settings, "list_dir", {"path": "."})
    assert r["ok"] is True
    assert "a.txt" in r["entries"]


def test_unknown_tool(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "teleport", {})
    assert r["ok"] is False
    assert audit.count_events(db) == 1


def test_tool_schemas_cover_all_tools():
    # Every handler has a schema, and every schema has a handler —
    # the model must never be offered a tool that does not exist.
    from ora_dot.tools import _HANDLERS

    names = {t["function"]["name"] for t in TOOL_SCHEMAS}
    assert names == set(_HANDLERS)
    assert len(TOOL_SCHEMAS) == len(_HANDLERS)


def _stub_ddgs(monkeypatch, results=None, error=None):
    import ora_dot.tools as tools_mod

    def fake(query, max_results):
        if error is not None:
            raise error
        return results if results is not None else []

    monkeypatch.setattr(tools_mod, "_ddgs_text", fake)


def test_web_search_returns_top_results(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    _stub_ddgs(monkeypatch, results=[
        {"title": "Brampton weather", "href": "https://example.com/weather",
         "body": "Sunny, 12C. " * 100},
        {"title": "Bad link", "href": "ftp://example.com/x",
         "body": "skip me"},
        {"title": "Second", "href": "https://example.com/second",
         "body": "Cloudy."},
    ])
    r = run_tool(db, settings, "web_search",
                 {"query": "weather Brampton", "max_results": 5})
    assert r["ok"] is True
    assert len(r["results"]) == 2  # the ftp:// link is dropped
    assert r["results"][0]["url"] == "https://example.com/weather"
    assert len(r["results"][0]["snippet"]) <= 300
    assert r["results"][1]["url"] == "https://example.com/second"
    # Web snippets are outside content — marked untrusted, like
    # document snippets.
    assert r["untrusted"] is True
    assert r["untrusted_source"] == "web search"


def test_web_search_empty_query(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search", {"query": "   "})
    assert r["ok"] is False
    assert "query" in r["error"]


def test_web_search_backend_failure_is_plain(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    _stub_ddgs(monkeypatch, error=RuntimeError("all backends down"))
    r = run_tool(db, settings, "web_search", {"query": "weather"})
    assert r["ok"] is False
    assert "failed" in r["error"]


def test_web_search_runs_at_once_under_chat_gate(tmp_path, monkeypatch):
    """A read, not a change: under a chat gate it runs at once — no
    approval card, no refusal."""
    from ora_dot.gates import Gate

    db, settings = _setup(tmp_path)
    _stub_ddgs(monkeypatch, results=[
        {"title": "T", "href": "https://example.com/t", "body": "b"}])
    r = run_tool(db, settings, "web_search", {"query": "weather"},
                 gate=Gate.chat())
    assert r["ok"] is True
    assert "approval" not in r


# --- T4: web_search resilience + honest failure (gap 5b) --------------
# A failed search used to come back as a bare "web search failed"
# with no record of which backend failed with what, and no fallback
# at all. The model was handed the bare error dict to paraphrase.

_FOUR_REPOS = [
    {"title": "aurem-loop",
     "href": "https://github.com/AuremHQ/aurem-loop",
     "body": "Aurem Loop local coding harness"},
    {"title": "weight-space-programming",
     "href": "https://github.com/AuremHQ/weight-space-programming",
     "body": "wsp-kit by Aurem"},
    {"title": "ora-grounding",
     "href": "https://github.com/AuremHQ/ora-grounding",
     "body": "grounding check for chat agents"},
    {"title": "ora-dot",
     "href": "https://github.com/AuremHQ/ora-dot",
     "body": "local assistant"},
]

_ALL_BACKEND_ERRORS = {
    "duckduckgo": "DNS failure",
    "brave": "returned no results",
    "grokipedia": "timeout",
    "mojeek": "returned no results",
    "startpage": "blocked",
    "yahoo": "returned no results",
}


def _stub_all_backends_failed(monkeypatch):
    """_ddgs_text raises with the per-backend errors of a total
    failure, as the real _ddgs_text does when every backend fails."""
    from ora_dot.tools import _AllBackendsFailed

    def _fail(query, max_results):
        raise _AllBackendsFailed(dict(_ALL_BACKEND_ERRORS))

    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", _fail)


def _stub_browser(monkeypatch, open_result):
    """Stub the browser worker's open_page (the fallback's only
    browser call) and report the fallback as available."""
    import ora_dot.tools as tools_mod

    calls = {}

    def _fake_open(db, settings, url):
        calls["url"] = url
        return dict(open_result)

    monkeypatch.setattr(tools_mod.browser, "open_page", _fake_open)
    monkeypatch.setattr(tools_mod, "_browser_fallback_available",
                        lambda settings: True)
    return calls


_BRAVE_PAGE_TEXT = (
    "Aurem Loop — local coding harness: a small local model does one "
    "verified step at a time.\n"
    "https://github.com › AuremHQ › aurem-loop\n"
    "Aurem Loop — local coding harness: a small local model does one "
    "verified step at a time, with a gated weight-improvement loop.\n"
    "wsp-kit by Aurem — an engineering tool for small models.\n"
    "https://github.com › AuremHQ › weight-space-programming\n"
    "wsp-kit by Aurem — an engineering tool for small models. Try to "
    "fix small open-weight models by editing weights directly.\n"
)


def test_web_search_all_backends_fail_returns_per_backend_errors(
        tmp_path, monkeypatch):
    """T4.1: when every ddgs backend fails, the result names each
    backend with its own error — not one swallowed 'web search
    failed' — and records the browser fallback's outcome too."""
    _stub_all_backends_failed(monkeypatch)
    _stub_browser(monkeypatch, {"ok": False,
                                "error": "browser worker is not running"})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search",
                 {"query": "AuremHQ GitHub repositories"})
    assert r["ok"] is False
    assert "failed" in r["error"]
    assert r["backends_tried"] == ["duckduckgo", "brave", "grokipedia",
                                   "mojeek", "startpage", "yahoo"]
    assert r["backend_errors"] == _ALL_BACKEND_ERRORS
    assert "browser worker is not running" in r["fallback_error"]


def _fake_ddgs_module(monkeypatch, behavior):
    """Install a fake `ddgs` module so the REAL _ddgs_text runs with
    no network. behavior maps backend -> ("raise", msg) | ("empty",)
    | ("results", [...])."""
    import sys
    import types

    mod = types.ModuleType("ddgs")

    class FakeDDGS:
        def text(self, query, max_results=None, backend=None):
            kind, val = behavior.get(backend, ("empty", None))
            if kind == "raise":
                raise RuntimeError(val)
            if kind == "results":
                return list(val)
            return []

    mod.DDGS = FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", mod)


def test_web_search_ddgs_backend_raising_falls_through_to_next(
        tmp_path, monkeypatch):
    """T4.1: one backend raising does not stop the search — the next
    backend is tried, and its results come back."""
    import ora_dot.tools as tools_mod

    _fake_ddgs_module(monkeypatch, {
        "duckduckgo": ("raise", "DNS failure"),
        "brave": ("empty", None),
        "grokipedia": ("results", _FOUR_REPOS),
    })
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search",
                 {"query": "AuremHQ GitHub repositories"})
    assert r["ok"] is True
    assert len(r["results"]) == 4
    assert r["results"][0]["url"] == "https://github.com/AuremHQ/aurem-loop"


def test_web_search_ddgs_all_backends_fail_reports_each_error(
        tmp_path, monkeypatch):
    """T4.1: the real _ddgs_text raises _AllBackendsFailed carrying
    every backend's error — an exception per backend, and 'returned
    no results' for a backend that answered empty."""
    from ora_dot.tools import _AllBackendsFailed, _ddgs_text

    _fake_ddgs_module(monkeypatch, {
        "duckduckgo": ("raise", "DNS failure"),
        "brave": ("empty", None),
        "grokipedia": ("raise", "timeout"),
        "mojeek": ("empty", None),
        "startpage": ("raise", "blocked"),
        "yahoo": ("empty", None),
    })
    try:
        _ddgs_text("AuremHQ GitHub repositories", 5)
    except _AllBackendsFailed as e:
        assert e.errors == {
            "duckduckgo": "DNS failure",
            "brave": "returned no results",
            "grokipedia": "timeout",
            "mojeek": "returned no results",
            "startpage": "blocked",
            "yahoo": "returned no results",
        }
    else:
        raise AssertionError("_ddgs_text did not raise")


def test_web_search_browser_fallback_returns_results(
        tmp_path, monkeypatch):
    """T4.2: when ddgs fails outright, the fallback opens a search
    engine results page in the browser worker and reads result links
    out of its text — through browser.open_page, so the worker's
    public-URLs-only rule still applies (the URL is a public https
    search page, never a bypass)."""
    _stub_all_backends_failed(monkeypatch)
    calls = _stub_browser(monkeypatch, {
        "ok": True, "title": "AuremHQ GitHub repositories - Brave Search",
        "url": "https://search.brave.com/search?q=AuremHQ+GitHub+repositories",
        "text": _BRAVE_PAGE_TEXT})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search",
                 {"query": "AuremHQ GitHub repositories"})
    assert r["ok"] is True
    assert r["fallback"] == "browser"
    assert calls["url"].startswith(
        "https://search.brave.com/search?q=AuremHQ")
    assert len(r["results"]) == 2
    assert r["results"][0]["url"] == \
        "https://github.com/AuremHQ/aurem-loop"
    assert r["results"][1]["url"] == \
        "https://github.com/AuremHQ/weight-space-programming"
    assert r["results"][0]["snippet"]
    # Fallback results are web content too: marked untrusted, like
    # ddgs results.
    assert r["untrusted"] is True
    assert r["untrusted_source"] == "web search"


def test_web_search_browser_fallback_wall_fails_honestly(
        tmp_path, monkeypatch):
    """T4.2: when the search page shows a CAPTCHA/login wall instead
    of results, the fallback fails honestly — the wall is reported,
    not papered over with invented results."""
    _stub_all_backends_failed(monkeypatch)
    _stub_browser(monkeypatch, {
        "ok": True, "title": "DuckDuckGo",
        "url": "https://search.brave.com/search?q=x",
        "text": "Please complete the following challenge to confirm "
                "this search was made by a human.",
        "wall": {"kind": "captcha"}})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search", {"query": "weather"})
    assert r["ok"] is False
    assert r["backend_errors"] == _ALL_BACKEND_ERRORS
    assert "wall" in r["fallback_error"]


def test_web_search_browser_fallback_no_links_fails_honestly(
        tmp_path, monkeypatch):
    """T4.2: when the search page opens but carries no result links,
    the fallback says so — an empty page is a failed search, not an
    empty success."""
    _stub_all_backends_failed(monkeypatch)
    _stub_browser(monkeypatch, {
        "ok": True, "title": "Brave Search",
        "url": "https://search.brave.com/search?q=x",
        "text": "No results found for your search."})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search", {"query": "weather"})
    assert r["ok"] is False
    assert "no result links" in r["fallback_error"]


def test_web_search_empty_ddgs_results_trigger_browser_fallback(
        tmp_path, monkeypatch):
    """T4.2: ddgs answering empty from every backend is a failed
    search too (the Dec 1 'No results found') — it falls back to the
    browser instead of returning an empty success."""
    _stub_ddgs(monkeypatch, results=[])
    _stub_browser(monkeypatch, {
        "ok": True, "title": "AuremHQ GitHub repositories - Brave Search",
        "url": "https://search.brave.com/search?q=AuremHQ+GitHub+repositories",
        "text": _BRAVE_PAGE_TEXT})
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search",
                 {"query": "AuremHQ GitHub repositories"})
    assert r["ok"] is True
    assert r["fallback"] == "browser"
    assert len(r["results"]) == 2


def test_web_search_failure_keeps_backend_errors_out_of_audit(
        tmp_path, monkeypatch):
    """T4.1: the per-backend errors live in the TOOL RESULT (returned
    to the model/turn), never in the audit log — the audit detail
    stays content-free by design."""
    import ora_dot.tools as tools_mod

    _stub_all_backends_failed(monkeypatch)
    monkeypatch.setattr(tools_mod, "_browser_fallback_available",
                        lambda settings: False)
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search", {"query": "weather"})
    assert r["ok"] is False
    assert r["backend_errors"]["duckduckgo"] == "DNS failure"
    ev = audit.list_events(db)[0]
    assert ev["action"] == "web_search"
    assert ev["status"] == "failed"
    assert "duckduckgo" not in ev["detail"]
    assert "DNS failure" not in ev["detail"]


def test_browser_fallback_available_needs_worker_or_playwright(
        tmp_path, monkeypatch):
    """T4.2: the fallback is skipped, fast and honestly, when the
    browser cannot run here — worker down AND Playwright missing
    would otherwise block up to the 90s worker-start timeout and
    then fail anyway. Worker already running, or Playwright
    importable, makes it available."""
    import sys
    import types

    import ora_dot.tools as tools_mod

    db, settings = _setup(tmp_path)
    # This VM: no worker running, no playwright package.
    monkeypatch.delitem(sys.modules, "playwright", raising=False)
    assert tools_mod._browser_fallback_available(settings) is False
    # Playwright importable: available (the worker can start).
    monkeypatch.setitem(sys.modules, "playwright",
                        types.ModuleType("playwright"))
    assert tools_mod._browser_fallback_available(settings) is True
    # Worker already running: available even without the package.
    monkeypatch.delitem(sys.modules, "playwright", raising=False)
    monkeypatch.setattr(tools_mod.browser, "browser_status",
                        lambda settings: {"running": True})
    assert tools_mod._browser_fallback_available(settings) is True


# --- T4.3: the agent loop tells the model plainly ----------------------
# (agent.py: what the model is told when a search fails)

def test_failed_search_tells_model_which_backends_were_tried(
        tmp_path, monkeypatch):
    """T4.3: a failed web_search reaches the model with the plain
    list of backends tried and their errors plus the fallback
    outcome — never a bare error dict to paraphrase."""
    import ora_dot.tools as tools_mod
    from ora_dot import agent

    _stub_all_backends_failed(monkeypatch)
    _stub_browser(monkeypatch, {"ok": False,
                                "error": "browser worker is not running"})
    db, settings = _setup(tmp_path)
    seen = {}

    class CapturingAdapter:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "web_search",
                                  "arguments": {"query": "weather Brampton"}}}]}
            seen["messages"] = list(messages)
            return {"role": "assistant",
                    "content": "I tried to search but it did not work."}

    result = agent.run_chat(db, settings, CapturingAdapter(),
                            "weather Brampton", skill_name="general-assistant")
    tool_msgs = [m for m in seen["messages"] if m.get("role") == "tool"]
    assert tool_msgs
    content = tool_msgs[-1]["content"]
    assert "duckduckgo" in content
    assert "brave" in content
    assert "DNS failure" in content
    assert "browser fallback" in content
    assert "do not invent" in content
    assert result["reply"] == "I tried to search but it did not work."


# --- T3-review F5: every return dict carries facts_mismatched --------

class _SilentAdapter:
    def __init__(self, reply="Hello from the fake model."):
        self.reply = reply

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": self.reply}


def test_return_dicts_carry_facts_mismatched_message_too_long(tmp_path):
    """F5: the message-too-long early return carries
    facts_mismatched (0), like the other returns."""
    from ora_dot import agent

    db, settings = _setup(tmp_path)
    result = agent.run_chat(db, settings, _SilentAdapter(), "x" * 60000)
    assert result["status"] == "failed"
    assert result["facts_mismatched"] == 0


def test_return_dicts_carry_facts_mismatched_model_down(tmp_path):
    """F5: the Ollama-down early return carries facts_mismatched."""
    from ora_dot import agent
    from ora_dot.models import OllamaError

    class DownAdapter:
        def chat(self, messages, tools=None, model=None):
            raise OllamaError("cannot reach Ollama")

    db, settings = _setup(tmp_path)
    result = agent.run_chat(db, settings, DownAdapter(), "hi")
    assert result["status"] == "failed"
    assert result["facts_mismatched"] == 0


def test_return_dicts_carry_facts_mismatched_cancelled(tmp_path):
    """F5: the cancelled early return carries facts_mismatched."""
    import asyncio

    from ora_dot import agent
    from ora_dot.runs import Run

    db, settings = _setup(tmp_path)
    run = Run("hi", None, None, "ora-dot")
    run.cancel_requested = True
    result = asyncio.run(agent.run_chat_async(
        db, settings, _SilentAdapter(), "hi", run=run))
    assert result["status"] == "cancelled"
    assert result["facts_mismatched"] == 0


def test_return_dicts_carry_facts_mismatched_repeat_retry_cancelled(
        tmp_path, monkeypatch):
    """F5: the repeat-retry cancelled return carries
    facts_mismatched."""
    import asyncio

    import ora_dot.tools as tools_mod
    from ora_dot import agent
    from ora_dot.runs import Run

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "T", "href": "https://example.com/t", "body": "b"}])
    db, settings = _setup(tmp_path)
    first = agent.run_chat(db, settings,
                           _SilentAdapter("Hello from the fake model."),
                           "hi")
    cid = first["conversation_id"]
    run = Run("hi again", cid, None, "ora-dot")
    calls = {"n": 0}

    class CancellingAdapter:
        def chat(self, messages, tools=None, model=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"role": "assistant",
                        "content": "Hello from the fake model."}
            run.cancel_requested = True
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "web_search",
                              "arguments": {"query": "weather"}}}]}

    result = asyncio.run(agent.run_chat_async(
        db, settings, CancellingAdapter(), "hi again",
        conversation_id=cid, run=run))
    assert result["status"] == "cancelled"
    assert result["facts_mismatched"] == 0


def test_return_dicts_carry_facts_mismatched_ok_turn(tmp_path):
    """F5: the normal ok return carries facts_mismatched."""
    from ora_dot import agent

    db, settings = _setup(tmp_path)
    result = agent.run_chat(db, settings, _SilentAdapter(), "hi")
    assert result["status"] == "ok"
    assert result["facts_mismatched"] == 0


# --- T3-review F6: a discarded retry reply is not counted -------------

def test_discarded_repeat_retry_reply_not_counted_as_facts_mismatched(
        tmp_path, monkeypatch):
    """F6: the repeat-retry reply is rewritten for an ungrounded
    fact ('5' repos, search listed 4) — but the rewritten reply is
    itself a repeat of the previous answer, so it is discarded for
    REPEAT_FAILURE and its rewrite must NOT count."""
    import ora_dot.tools as tools_mod
    from ora_dot import agent, claim_guard
    from ora_dot.citations import COULD_NOT_VERIFY_TEXT

    _stub_ddgs(monkeypatch, results=_FOUR_REPOS)
    db, settings = _setup(tmp_path)
    first = agent.run_chat(
        db, settings, _SilentAdapter(COULD_NOT_VERIFY_TEXT),
        "how many public repositories does AuremHQ have",
        skill_name="general-assistant")
    assert first["reply"] == COULD_NOT_VERIFY_TEXT
    cid = first["conversation_id"]
    calls = {"n": 0}

    class RepeatingAdapter:
        def chat(self, messages, tools=None, model=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "web_search",
                                  "arguments": {"query": "AuremHQ public "
                                                         "repositories"}}}]}
            if calls["n"] == 2:
                return {"role": "assistant",
                        "content": COULD_NOT_VERIFY_TEXT}
            return {"role": "assistant",
                    "content": "The org has 5 public repositories."}

    result = agent.run_chat(
        db, settings, RepeatingAdapter(),
        "how many public repositories does AuremHQ have",
        conversation_id=cid, skill_name="general-assistant")
    assert result["reply"] == claim_guard.REPEAT_FAILURE
    assert result["repeated_previous"] is True
    assert result["facts_mismatched"] == 0


def test_discarded_repeat_retry_reply_not_counted_as_claims_rewritten(
        tmp_path, monkeypatch):
    """F6 extension (controller amendment): the identical discard-
    counting shape as facts, for first-person action claims. The
    retry reply claims 'I opened the repository page' with no
    browser_open in this run's actions, so verify_reply rewrites it
    — but the rewritten reply repeats the previous answer, so it is
    discarded for REPEAT_FAILURE and its rewrite must NOT count."""
    import ora_dot.tools as tools_mod
    from ora_dot import agent, claim_guard

    _stub_ddgs(monkeypatch, results=_FOUR_REPOS)
    db, settings = _setup(tmp_path)
    first = agent.run_chat(
        db, settings, _SilentAdapter("I opened the repository page."),
        "open the repository page", skill_name="general-assistant")
    # Setup pin: run 1 rewrote the unverified claim, so the previous
    # answer IS the rewrite text.
    assert first["reply"] == ("I did not do that — no tool result in "
                              "this turn shows it happened.")
    cid = first["conversation_id"]
    calls = {"n": 0}

    class RepeatingAdapter:
        def chat(self, messages, tools=None, model=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "web_search",
                                  "arguments": {"query": "AuremHQ public "
                                                         "repositories"}}}]}
            if calls["n"] == 2:
                return {"role": "assistant", "content": (
                    "I did not do that — no tool result in this turn "
                    "shows it happened.")}
            return {"role": "assistant",
                    "content": "I opened the repository page."}

    result = agent.run_chat(
        db, settings, RepeatingAdapter(),
        "open the repository page again",
        conversation_id=cid, skill_name="general-assistant")
    assert result["reply"] == claim_guard.REPEAT_FAILURE
    assert result["repeated_previous"] is True
    assert result["claims_rewritten"] == 0
    assert result["claims_reframed"] == 0
