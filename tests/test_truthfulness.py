"""Truthfulness fix — regression tests (Nov 2026).

Reproduces the 2026-11-26 incident (conversation 103c94113d44):
Dot told Teji "I've opened the GitHub login page" on three turns.
The PC audit proved `browser_open` DID run (status ok, title
returned, `result_chars=0` — the model never read the page), but the
page opened in a hidden worker: nothing was ever visible in chat,
the same URL was re-opened on turns 2-3, and turn 2's reply was
byte-identical to turn 1's. The tests below pin the corrected cause:
a true tool result framed misleadingly, a missing claim check, no
repeat detection, and routing that never reached the browser agent.

Also pins Teji's in-house house rules (22:09 + 22:19): temp lock,
cards in chat (via the existing secret/approval endpoints),
older chats never vanishing, human tone with truthfulness first,
context memory, and fast replies (streaming + caps).
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, browser_agent, claim_guard, memory, skills
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.house_rules import HOUSE_RULES
from ora_dot.models import SAMPLING_OPTIONS

GITHUB_LOGIN = "https://github.com/login"
INCIDENT_REPLY = (
    "I've opened the GitHub login page. Now you'll need to:\n"
    "1. Log in with your GitHub credentials\n"
    "2. Click the \"+\" icon in the top right to create a new repository\n"
    "3. Follow the prompts to set up your new project\n\n"
    "Would you like me to show you how to create a repository step-by-step?"
)


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _open_action(url=GITHUB_LOGIN, title="Sign in to GitHub · GitHub"):
    """A browser_open result exactly as the PC audit recorded it:
    ok, title returned, no page text read (result_chars=0)."""
    return {"tool": "browser_open", "args": {"url": url},
            "result": {"ok": True, "url": url, "title": title, "text": ""}}


class SilentAdapter:
    """One plain reply, records the tools offered and the messages."""

    def __init__(self, reply="Hello from the fake model."):
        self.reply = reply
        self.seen_tools = None
        self.messages = None

    def chat(self, messages, tools=None, model=None):
        self.seen_tools = {t["function"]["name"] for t in (tools or [])}
        self.messages = messages
        return {"role": "assistant", "content": self.reply}


class ScriptedAdapter:
    """Replies in order; every call returns the next scripted reply."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        idx = min(self.calls - 1, len(self.replies) - 1)
        return {"role": "assistant", "content": self.replies[idx]}


# --- (1) claim guardrail -------------------------------------------------

def test_claim_with_no_tool_is_rewritten():
    reply, claims = claim_guard.verify_reply(
        "I've opened the GitHub login page.", [])
    assert "I did not do that" in reply
    assert "I've opened" not in reply
    assert claims[0]["outcome"] == "rewritten"


def test_incident_claim_with_matching_open_is_reframed_not_kept():
    """The corrected root cause: browser_open DID run, so the claim
    is not 'rewritten' as false — it is REFRAMED to the hidden-worker
    truth, with the link for the user to open themselves."""
    reply, claims = claim_guard.verify_reply(
        INCIDENT_REPLY, [_open_action()])
    assert "I've opened the GitHub login page" not in reply
    assert "hidden browser worker" in reply
    assert "you can't see it in this chat" in reply
    assert GITHUB_LOGIN in reply
    assert "Sign in to GitHub" in reply
    assert claims[0]["outcome"] == "reframed"


def test_open_of_a_different_url_is_rewritten():
    reply, _ = claim_guard.verify_reply(
        "I've opened the GitHub login page.",
        [_open_action(url="https://example.com/other")])
    assert "I did not do that" in reply


def test_matching_write_keeps_the_claim():
    actions = [{"tool": "write_file",
                "args": {"path": "/tmp/notes/x.py", "content": "x"},
                "result": {"ok": True, "path": "/tmp/notes/x.py"}}]
    reply, claims = claim_guard.verify_reply(
        "I've created /tmp/notes/x.py for you.", actions)
    assert reply == "I've created /tmp/notes/x.py for you."
    assert claims[0]["outcome"] == "kept"


def test_login_claim_needs_a_credential_fill_not_just_an_open():
    # Opening the login page is not logging in.
    reply, _ = claim_guard.verify_reply(
        "I've logged in to GitHub for you.", [_open_action()])
    assert "I did not do that" in reply
    actions = [{"tool": "browser_fill",
                "args": {"selector": "#password", "value": "x",
                         "allow_credentials": True},
                "result": {"ok": True}}]
    reply, claims = claim_guard.verify_reply(
        "I've logged in to GitHub for you.", actions)
    assert "I did not do that" not in reply
    assert claims[0]["outcome"] == "kept"


def test_instruction_to_the_user_is_not_a_claim():
    reply, claims = claim_guard.verify_reply(
        "Open your browser and go to https://github.com. Click Sign in.",
        [])
    assert reply.startswith("Open your browser")
    assert claims == []


def test_done_fallback_all_failed_is_honest():
    text = claim_guard.summarize_actions([
        {"tool": "shell", "args": {"command": "false"},
         "result": {"ok": False, "error": "exit 1"}}])
    assert text.startswith("I did not finish")
    assert "Done" not in text.split("—")[0]


def test_done_fallback_with_a_success_names_it():
    text = claim_guard.summarize_actions([
        {"tool": "read_file", "args": {"path": "x"},
         "result": {"ok": True, "path": "x"}}])
    assert text.startswith("Done")
    assert "read_file" in text


def test_structured_files_written_verified_and_dropped():
    structured = {"summary": "ok", "files_written": ["x.py", "y.py"],
                  "moves": ["a -> b"], "notes": []}
    cleaned = claim_guard.verify_structured(structured, [])
    assert cleaned["files_written"] == []
    assert cleaned["moves"] == []
    assert cleaned["summary"] == "ok"  # prose is not an action claim
    actions = [{"tool": "write_file", "args": {"path": "/tmp/x.py"},
                "result": {"ok": True, "path": "/tmp/x.py"}}]
    cleaned = claim_guard.verify_structured(structured, actions)
    assert cleaned["files_written"] == ["x.py"]


def test_structured_confirmation_goes_to_model_said():
    cleaned = claim_guard.verify_structured(
        {"summary": "done", "confirmation": "PD-58213",
         "downloads": [], "outstanding": []}, [])
    assert cleaned["confirmation"] == ""
    assert cleaned["model_said"] == {"confirmation": "PD-58213"}


# --- (2) routing: the four incident utterances ---------------------------

def test_incident_utterances_route_to_browser_agent_or_offer():
    registry = skills.load_skills()
    assert skills.match_skill(
        "mujha project bnana hai new github pe", registry).name == "browser-agent"
    assert skills.match_skill(
        "you can do it for me", registry).name == "browser-agent"
    assert skills.match_skill(
        "show me card so i can login there", registry).name == "browser-agent"
    # Turn 4 is a complaint about the UI, not a task: it stays
    # general-assistant, but the chat loop must offer the Browser Agent.
    assert skills.match_skill(
        "i didnt saw any page here in chat window ?",
        registry).name == "general-assistant"
    assert claim_guard.wants_browser_offer(
        "i didnt saw any page here in chat window ?",
        INCIDENT_REPLY, skills.BROWSER_TASK_SIGNALS) is True


def test_research_tie_break_prefers_browser_agent_on_action_verbs():
    registry = skills.load_skills()
    # "look up / latest / news" scores research higher, but the
    # message also asks to download — a browser task, not research.
    assert skills.match_skill(
        "look up the latest news and download the report about github",
        registry).name == "browser-agent"
    # Pure research stays research.
    assert skills.match_skill(
        "look up the latest news about github",
        registry).name == "research-public-web"


def test_chat_turn_offers_browser_agent_after_page_complaint(tmp_path):
    db, settings = _setup(tmp_path)
    registry = skills.load_skills()
    # Seed the incident's turn 3: user task + the "I've opened"
    # reply, so turn 4 has a previous assistant message to react to.
    cid = agent.ensure_conversation(
        db, None, "mujha project bnana hai new github pe")
    agent.save_message(db, cid, "user",
                       "mujha project bnana hai new github pe")
    agent.save_message(db, cid, "assistant", INCIDENT_REPLY)
    result = agent.run_chat(
        db, settings, SilentAdapter("I see — let me help."),
        "i didnt saw any page here in chat window ?",
        conversation_id=cid, skill_registry=registry)
    assert result["browser_agent_offer"] == {
        "task": "i didnt saw any page here in chat window ?"}
    assert claim_guard.BROWSER_AGENT_OFFER_MARKER in result["reply"]


# --- (3) repeat detection -------------------------------------------------

def test_repeat_reply_is_not_saved_a_third_time(tmp_path):
    db, settings = _setup(tmp_path)
    registry = skills.load_skills()
    adapter = ScriptedAdapter([INCIDENT_REPLY, INCIDENT_REPLY,
                               INCIDENT_REPLY, INCIDENT_REPLY])
    first = agent.run_chat(
        db, settings, adapter, "mujha project bnana hai new github pe",
        skill_registry=registry)
    cid = first["conversation_id"]
    # Turn 1's reply was already guardrail-reframed; turn 2's
    # identical model answer must not become a third copy.
    second = agent.run_chat(
        db, settings, adapter, "you can do it for me",
        conversation_id=cid, skill_registry=registry)
    assert second["repeated_previous"] is True
    assert second["reply"] != first["reply"]
    assert "could not do that from chat" in second["reply"]
    history = agent.get_history(db, cid)
    assistant_replies = [m["content"] for m in history
                         if m["role"] == "assistant"]
    assert len(set(assistant_replies)) == len(assistant_replies)


def test_different_second_reply_is_not_a_repeat(tmp_path):
    db, settings = _setup(tmp_path)
    adapter = ScriptedAdapter(["First answer here.", "A different answer."])
    first = agent.run_chat(db, settings, adapter, "hi there")
    second = agent.run_chat(
        db, settings, adapter, "and what else?",
        conversation_id=first["conversation_id"])
    assert second["repeated_previous"] is False
    assert second["reply"] == "A different answer."


# --- (4) chat-only skills: greeting routes with 0 tools -------------------

def test_casual_chat_greeting_routes_with_zero_tools(tmp_path):
    db, settings = _setup(tmp_path)
    registry = skills.load_skills()
    adapter = SilentAdapter("Hello! How can I help?")
    result = agent.run_chat(db, settings, adapter, "Hi dot",
                            skill_registry=registry)
    assert result["skill"] == "casual-chat"
    assert adapter.seen_tools == set()
    assert result["actions"] == []


def test_human_talk_routes_with_zero_tools(tmp_path):
    db, settings = _setup(tmp_path)
    registry = skills.load_skills()
    adapter = SilentAdapter("I'm doing well — how are you?")
    result = agent.run_chat(db, settings, adapter, "how are you",
                            skill_registry=registry)
    assert result["skill"] == "human-talk"
    assert adapter.seen_tools == set()
    assert result["actions"] == []


# --- (5) handoff: confirmation starts a browser-agent run -----------------

def test_handoff_confirmation_starts_browser_agent_run(tmp_path):
    db, settings = _setup(tmp_path)
    registry = skills.load_skills()
    cid = agent.ensure_conversation(
        db, None, "mujha project bnana hai new github pe")
    agent.save_message(db, cid, "user",
                       "mujha project bnana hai new github pe")
    agent.save_message(
        db, cid, "assistant",
        "I cannot do that from here.\n\n"
        + claim_guard.BROWSER_AGENT_OFFER_MARKER)
    result = agent.run_chat(
        db, settings, SilentAdapter("unused"), "yes, start it",
        conversation_id=cid, skill_registry=registry)
    assert result["browser_agent_run_id"] is not None
    run = browser_agent.get_run(db, result["browser_agent_run_id"])
    assert run is not None
    assert run["task"] == "mujha project bnana hai new github pe"
    assert str(result["browser_agent_run_id"]) in result["reply"]


def test_bare_yes_without_an_offer_starts_nothing(tmp_path):
    db, settings = _setup(tmp_path)
    result = agent.run_chat(db, settings, SilentAdapter("ok"), "yes")
    assert result["browser_agent_run_id"] is None


# --- (6) build_summary: observed confirmation is kept ---------------------

def test_build_summary_keeps_observed_confirmation(tmp_path):
    db, settings = _setup(tmp_path)
    run = browser_agent.create_run(db, "do the demo", driver="browser-use")
    browser_agent._append_steps(db, run["id"], [
        {"tool": "browser_open", "args": {"url": "https://example.com"},
         "result": {"ok": True, "url": "https://example.com",
                    "title": "Done — confirmation PD-58213"}},
    ])
    summary = browser_agent.build_summary(
        db, run["id"],
        {"summary": "done", "confirmation": "PD-58213",
         "downloads": [], "outstanding": []},
        "done", run["created_at"])
    assert summary["confirmation"] == "PD-58213"
    assert "model_said" not in summary


# --- (7) house rules: temp lock -------------------------------------------

def test_temp_lock_is_pinned_in_the_payload(monkeypatch):
    import httpx
    from ora_dot.models import OllamaAdapter

    seen = {}

    class FakeResp:
        status_code = 200

        def json(self):
            return {"message": {"role": "assistant", "content": "hi"}}

    def fake_post(url, json=None, timeout=None, trust_env=None):
        seen["payload"] = json
        return FakeResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = OllamaAdapter(Settings(data_dir=Path("/tmp")))
    out = adapter.chat([{"role": "user", "content": "hi"}])
    assert out["content"] == "hi"
    # Lane A correction: Ollama reads num_ctx ONLY from `options` —
    # a top-level num_ctx is ignored by the server, so the old
    # assertion (top-level 8192) was asserting a dead value. The
    # temp lock itself is unchanged: temperature 0 / top_p 1.0.
    assert seen["payload"]["options"] == {
        "temperature": 0, "top_p": 1.0, "num_ctx": 8192}
    assert seen["payload"]["keep_alive"] == "10m"
    assert "num_ctx" not in seen["payload"]
    assert SAMPLING_OPTIONS == {"temperature": 0, "top_p": 1.0}


def test_house_rules_state_truthfulness_first():
    assert "Truthfulness comes first" in HOUSE_RULES
    assert "truth wins" in HOUSE_RULES
    assert "like a real human" in HOUSE_RULES
    assert "Never invent" in HOUSE_RULES
    assert "hidden worker" in HOUSE_RULES


def test_streaming_yields_first_chunk_promptly(monkeypatch):
    import httpx
    from ora_dot.models import OllamaAdapter

    seen = {}

    class FakeStreamResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def aiter_lines(self):
            yield json.dumps({"message": {"role": "assistant",
                                          "content": "Hel"},
                              "done": False})
            yield json.dumps({"message": {"role": "assistant",
                                          "content": "lo."},
                              "done": True})

        async def aread(self):
            return b""

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url, json=None):
            seen["payload"] = json
            return FakeStreamResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    adapter = OllamaAdapter(Settings(data_dir=Path("/tmp")))

    async def collect():
        chunks = []
        async for chunk in adapter.achat_stream(
                [{"role": "user", "content": "hi"}]):
            chunks.append(chunk)
        return chunks

    chunks = asyncio.run(collect())
    # The first chunk arrives with partial text — the UI does not
    # wait for the whole reply.
    assert chunks[0]["content"] == "Hel"
    assert chunks[0]["done"] is False
    assert chunks[-1]["content"] == "Hello."
    assert chunks[-1]["done"] is True
    # Lane A: num_ctx lives in options (see the temp-lock test above).
    assert seen["payload"]["options"] == {
        "temperature": 0, "top_p": 1.0, "num_ctx": 8192}


def test_streamed_turn_updates_partial_reply(tmp_path):
    from ora_dot.runs import Run

    db, settings = _setup(tmp_path)

    class StreamAdapter:
        async def achat_stream(self, messages, tools=None, model=None):
            yield {"role": "assistant", "content": "Hel",
                   "tool_calls": [], "done": False}
            yield {"role": "assistant", "content": "Hello.",
                   "tool_calls": [], "done": True}

    run = Run("hi", None, None, "ora-dot")
    result = asyncio.run(agent.run_chat_async(
        db, settings, StreamAdapter(), "hi", run=run))
    assert result["reply"] == "Hello."
    assert run.partial_reply == "Hello."


# --- (8) context memory ----------------------------------------------------

def test_approved_memory_reaches_the_next_turn(tmp_path):
    db, settings = _setup(tmp_path)
    memory.propose_memory(db, "project", "fact",
                          "Teji's project is a GitHub repo named aurem-loop.",
                          approved=True)
    adapter = SilentAdapter("noted")
    agent.run_chat(db, settings, adapter, "remember that for me")
    assert adapter.messages is not None
    system = adapter.messages[0]["content"]
    assert "aurem-loop" in system


def test_earlier_turn_fact_is_in_the_later_turn_context(tmp_path):
    db, settings = _setup(tmp_path)
    first = agent.run_chat(
        db, settings, SilentAdapter("ok"), "my dog is called Biscuit")
    adapter = SilentAdapter("woof")
    agent.run_chat(db, settings, adapter, "what is my dog called?",
                   conversation_id=first["conversation_id"])
    history = [m for m in (adapter.messages or [])
               if m.get("role") in ("user", "assistant")]
    assert any("Biscuit" in str(m.get("content", "")) for m in history)


def test_history_injected_into_prompt_is_capped(tmp_path):
    db, settings = _setup(tmp_path)
    cid = agent.ensure_conversation(db, None, "seed")
    for i in range(40):
        agent.save_message(db, cid, "user", f"question {i}")
        agent.save_message(db, cid, "assistant", f"answer {i}")
    adapter = SilentAdapter("capped")
    agent.run_chat(db, settings, adapter, "one more",
                   conversation_id=cid)
    # System prompt (+ the stored-summary second system message,
    # when the G26 guard summarised the dropped turns mid-turn) +
    # at most HISTORY_MAX_MESSAGES of history. The cap is on
    # history injection, not on system text.
    history_msgs = [m for m in adapter.messages if m["role"] != "system"]
    assert len(history_msgs) <= agent.HISTORY_MAX_MESSAGES
    assert len(adapter.messages) <= 2 + agent.HISTORY_MAX_MESSAGES
    # Storage is NOT capped: all 82 messages are still in the DB
    # (80 seeded + the new question + its answer).
    assert len(agent.get_history(db, cid)) == 82


# --- (9) older chats never vanish: the list endpoint -----------------------

def test_conversations_list_and_reopen(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app

    db, settings = _setup(tmp_path)
    first = agent.run_chat(db, settings, SilentAdapter("one"), "first chat")
    second = agent.run_chat(db, settings, SilentAdapter("two"), "second chat")
    assert first["conversation_id"] != second["conversation_id"]

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.adapter = SilentAdapter("ok")
    client = TestClient(app)
    client.get("/api/health", headers={"host": "127.0.0.1:8898"})
    token = (tmp_path / "desktop-token").read_text().strip()
    auth = {"host": "127.0.0.1:8898", "x-ora-dot-token": token}

    r = client.get("/api/conversations", headers=auth)
    assert r.status_code == 200
    rows = r.json()["conversations"]
    assert len(rows) == 2
    assert rows[0]["id"] == second["conversation_id"]  # newest first
    assert rows[0]["message_count"] == 2
    # The list endpoint needs the token too. (Clear the cookie jar
    # first: an earlier authed response sets the desktop cookie, and
    # the cookie IS a valid token. And send a real loopback host:
    # the test client's default host is treated as the desktop.)
    client.cookies.clear()
    assert client.get("/api/conversations",
                      headers={"host": "127.0.0.1:8898"}).status_code == 401

    r = client.get(
        f"/api/conversations/{first['conversation_id']}", headers=auth)
    assert r.status_code == 200
    assert [m["content"] for m in r.json()["messages"]] == [
        "first chat", "one"]


# --- (10) plain replies: no "No sources" text from the backend -------------

def test_backend_never_emits_no_sources_text():
    root = Path(__file__).resolve().parents[1] / "backend" / "ora_dot"
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "No sources — documents mein nahi mila" not in text, path.name


def test_current_events_question_gets_searched_answer(tmp_path, monkeypatch):
    """The old build refused a current-events question ("I can't
    check"); with web_search the same question gets a searched
    answer with a real source link."""
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "Game result",
         "href": "https://example.com/game-result",
         "body": "Toronto won 3-2."}])

    class RefusingAdapter:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                return {"role": "assistant",
                        "content": "I can't check who won — I don't "
                                   "have live scores."}
            url = ""
            for m in reversed(messages):
                if m.get("role") == "tool":
                    try:
                        data = json.loads(m.get("content", "") or "{}")
                    except Exception:
                        continue
                    if data.get("results"):
                        url = data["results"][0].get("url", "")
                    break
            return {"role": "assistant",
                    "content": f"Toronto won 3-2. Source: {url}"}

    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = agent.run_chat(db, settings, RefusingAdapter(),
                            "who won the game last night")
    assert "can't check" not in result["reply"].lower()
    assert "https://example.com/game-result" in result["reply"]
    assert result["web_sources"] == ["https://example.com/game-result"]
