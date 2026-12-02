"""Tests for the SIM wiring in the agent loop and Autopilot.

- Agent retry gate: a reverted approach is blocked on the next
  attempt under the same model; a non-blank new reason proceeds.
- Autopilot pull records a measured outcome; a reverted pull is
  blocked on retry without a new reason.
- A SIM audit event (kind="sim") appears when an entry is
  written/recorded.

Every test uses a TEMP SIM.md (sim_path= / ORA_DOT_SIM_PATH),
never the repo's real SIM.md. No real Ollama is needed.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit, autopilot, sim  # noqa: E402
from ora_dot.config import Settings  # noqa: E402
from ora_dot.database import Database  # noqa: E402

MODEL_A = "qwen3:8b"
DIGEST_A = "sha256:aaaa"
MODEL_B = "qwen3:4b"
DIGEST_B = "sha256:bbbb"


@pytest.fixture
def simlog(tmp_path, monkeypatch):
    """A temp SIM.md + a fixed model digest (no Ollama lookup)."""
    log = tmp_path / "SIM.md"
    monkeypatch.setenv("ORA_DOT_SIM_PATH", str(log))
    monkeypatch.setattr(sim, "model_digest_for",
                        lambda base_url, model: DIGEST_A
                        if model == MODEL_A else DIGEST_B)
    return log


def _db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def _settings(tmp_path):
    return Settings(data_dir=tmp_path, workdir=tmp_path)


def _seed_reverted(log, problem, proposal, model=MODEL_A,
                   digest=DIGEST_A, change="web_search rescue"):
    entry = sim.begin_attempt(problem, change, "seeded failure",
                              "predicted ok", model=model,
                              model_digest=digest, proposal_id=proposal,
                              path=str(log))
    assert entry is not None
    assert sim.record_outcome(entry["id"], "seeded measured failure",
                              "reverted", path=str(log)) is True
    return entry


# --- agent: no-refusal (refusal) retry gate -------------------------------

class RefusingAdapter:
    """Always refuses, so the no-refusal lane fires every turn."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        return {"role": "assistant",
                "content": "I can't check the weather outside, but "
                           "you can use a weather app or website!"}


def _seed_refusal_block(log, message):
    proposal = sim.proposal_id("refusal-retry", message)
    _seed_reverted(log, "chat/refusal", proposal)
    return proposal


def test_agent_refusal_retry_blocked_after_revert(tmp_path, simlog,
                                                  monkeypatch):
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "Brampton weather",
         "href": "https://example.com/weather-brampton",
         "body": "Sunny, 12C."}])
    message = "hows the weather outside"
    proposal = _seed_refusal_block(simlog, message)
    db = _db(tmp_path)
    result = agent.run_chat(db, _settings(tmp_path), RefusingAdapter(),
                            message, sim_path=str(simlog))
    assert proposal in result["sim_blocked"]
    assert not any(a["tool"] == "web_search" for a in result["actions"])
    assert "can't check" in result["reply"].lower()
    # No new entry: the blocked retry writes nothing.
    assert len(sim.read_entries(str(simlog))) == 1
    kinds = [e["kind"] for e in audit.list_events(db, limit=20)]
    assert "sim" in kinds


def test_agent_refusal_retry_whitespace_reason_still_blocked(
        tmp_path, simlog, monkeypatch):
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [])
    message = "hows the weather outside"
    proposal = _seed_refusal_block(simlog, message)
    db = _db(tmp_path)
    result = agent.run_chat(db, _settings(tmp_path), RefusingAdapter(),
                            message, sim_path=str(simlog),
                            sim_new_reason="   ")
    assert proposal in result["sim_blocked"]
    assert not any(a["tool"] == "web_search" for a in result["actions"])


def test_agent_refusal_retry_new_reason_proceeds(tmp_path, simlog,
                                                 monkeypatch):
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "Brampton weather",
         "href": "https://example.com/weather-brampton",
         "body": "Sunny, 12C."}])

    class AnsweringAdapter(RefusingAdapter):
        def chat(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                return {"role": "assistant",
                        "content": "I can't check the weather outside!"}
            return {"role": "assistant",
                    "content": "It is sunny in Brampton today. "
                               "Source: https://example.com/weather-brampton"}

    message = "hows the weather outside"
    _seed_refusal_block(simlog, message)
    db = _db(tmp_path)
    result = agent.run_chat(db, _settings(tmp_path), AnsweringAdapter(),
                            message, sim_path=str(simlog),
                            sim_new_reason="user reworded the question")
    assert result["sim_blocked"] == []
    assert any(a["tool"] == "web_search" for a in result["actions"])
    assert "sunny" in result["reply"].lower()
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 2
    assert entries[1]["status"] == "kept"
    assert "user reworded the question" in entries[1]["rationale"]
    assert "sim" in [e["kind"]
                     for e in audit.list_events(db, limit=20)]


def test_agent_refusal_retry_records_reverted_then_blocks(
        tmp_path, simlog, monkeypatch):
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "Brampton weather",
         "href": "https://example.com/weather-brampton",
         "body": "Sunny, 12C."}])
    message = "hows the weather outside"
    db = _db(tmp_path)
    settings = _settings(tmp_path)
    # Turn 1: refusal -> retry still refuses -> entry recorded reverted.
    result1 = agent.run_chat(db, settings, RefusingAdapter(), message,
                             sim_path=str(simlog))
    assert any(a["tool"] == "web_search" for a in result1["actions"])
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 1
    assert entries[0]["status"] == "reverted"
    assert "refusal" in entries[0]["observed"].lower()
    assert entries[0]["problem"] == "chat/refusal"
    assert entries[0]["model"] == MODEL_A
    assert entries[0]["model_digest"] == DIGEST_A
    # Turn 2, same message: the retry is blocked, no search runs.
    result2 = agent.run_chat(db, settings, RefusingAdapter(), message,
                             sim_path=str(simlog))
    assert not any(a["tool"] == "web_search" for a in result2["actions"])
    assert result2["sim_blocked"]
    assert len(sim.read_entries(str(simlog))) == 1


def test_agent_refusal_retry_cross_model_not_blocked(
        tmp_path, simlog, monkeypatch):
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "Brampton weather",
         "href": "https://example.com/weather-brampton",
         "body": "Sunny, 12C."}])
    message = "hows the weather outside"
    _seed_refusal_block(simlog, message)
    db = _db(tmp_path)
    settings = _settings(tmp_path)
    settings.model = MODEL_B
    result = agent.run_chat(db, settings, RefusingAdapter(), message,
                            sim_path=str(simlog))
    assert result["sim_blocked"] == []
    assert any(a["tool"] == "web_search" for a in result["actions"])


# --- agent: repeat retry gate ----------------------------------------------

class RepeatAdapter:
    """Returns the same reply twice, then a different one."""

    def __init__(self, first="Hello again.", second="A fresh answer."):
        self.calls = 0
        self.first = first
        self.second = second

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": self.first}
        return {"role": "assistant", "content": self.second}


def test_agent_repeat_retry_blocked_after_revert(tmp_path, simlog):
    db = _db(tmp_path)
    settings = _settings(tmp_path)
    # Turn 1 establishes the previous assistant reply.
    r1 = agent.run_chat(db, settings, RepeatAdapter(), "hi",
                        sim_path=str(simlog))
    assert r1["reply"] == "Hello again."
    # Seed a reverted repeat-retry for that exact previous reply.
    proposal = sim.proposal_id("repeat-retry", "Hello again.")
    _seed_reverted(simlog, "chat/repeat", proposal,
                    change="re-prompt with a different instruction")
    # Turn 2: the model repeats -> retry lane is blocked.
    r2 = agent.run_chat(db, settings, RepeatAdapter(), "hi again",
                        conversation_id=r1["conversation_id"],
                        sim_path=str(simlog))
    assert r2["repeated_previous"] is True
    assert proposal in r2["sim_blocked"]
    assert "will not repeat it" in r2["reply"]
    assert len(sim.read_entries(str(simlog))) == 1


def test_agent_repeat_retry_proceeds_without_seed(tmp_path, simlog):
    db = _db(tmp_path)
    settings = _settings(tmp_path)
    r1 = agent.run_chat(db, settings, RepeatAdapter(), "hi",
                        sim_path=str(simlog))
    r2 = agent.run_chat(db, settings, RepeatAdapter(), "hi again",
                        conversation_id=r1["conversation_id"],
                        sim_path=str(simlog))
    assert r2["repeated_previous"] is True
    assert r2["sim_blocked"] == []
    assert r2["reply"] == "A fresh answer."
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 1
    assert entries[0]["problem"] == "chat/repeat"
    assert entries[0]["status"] == "kept"


# --- agent: tool-call retry gate --------------------------------------------

class FailingToolAdapter:
    """Calls read_file on a missing file 3 times, then answers."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls <= 3:
            return {"role": "assistant", "content": "",
                    "tool_calls": [
                        {"function": {"name": "read_file",
                                      "arguments": {
                                          "path": "missing-note.txt"}}}]}
        return {"role": "assistant",
                "content": "The file is not there."}


def test_agent_tool_retry_blocked_after_second_failure(
        tmp_path, simlog):
    db = _db(tmp_path)
    result = agent.run_chat(db, _settings(tmp_path), FailingToolAdapter(),
                            "read the missing note", sim_path=str(simlog))
    reads = [a for a in result["actions"] if a["tool"] == "read_file"]
    # Call 1 ran (first failure), call 2 ran (the retry), call 3 was
    # blocked by SIM — the tool ran exactly twice.
    assert len(reads) == 2
    assert "not there" in result["reply"]
    assert result["sim_blocked"], "third identical call must be blocked"
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 1
    assert entries[0]["problem"] == "tool/read_file-failed"
    assert entries[0]["status"] == "reverted"
    assert entries[0]["model"] == MODEL_A


def test_agent_tool_retry_new_reason_proceeds(tmp_path, simlog):
    db = _db(tmp_path)
    agent.run_chat(db, _settings(tmp_path), FailingToolAdapter(),
                   "read the missing note", sim_path=str(simlog))
    assert len(sim.read_entries(str(simlog))) == 1
    # Same turn again, with a new reason: the retry runs twice more.
    result = agent.run_chat(db, _settings(tmp_path), FailingToolAdapter(),
                            "read the missing note", sim_path=str(simlog),
                            sim_new_reason="user recreated the file")
    reads = [a for a in result["actions"] if a["tool"] == "read_file"]
    assert len(reads) == 2
    # The new reason buys ONE retry of the reverted approach in this
    # turn; the third identical call is blocked again.
    assert result["sim_blocked"]
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 2
    assert "user recreated the file" in entries[1]["rationale"]


# --- autopilot: pull records a measured outcome -----------------------------

class _StreamResp:
    def __init__(self, lines, status_code=200):
        self.status_code = status_code
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self):
        yield from self._lines


def _ok_stream(name):
    return _StreamResp([
        '{"status":"pulling","total":100,"completed":40}',
        '{"status":"success","total":100,"completed":100}',
    ])


def test_autopilot_pull_records_kept_outcome(tmp_path, simlog):
    out = autopilot.pull_model("http://x", "qwen3:8b",
                               stream_fn=_ok_stream,
                               sim_path=str(simlog))
    assert out["ok"] is True
    assert out["sim_entry_id"]
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 1
    assert entries[0]["problem"] == "autopilot/pull"
    assert entries[0]["proposal_id"] == "pull@qwen3:8b"
    assert entries[0]["status"] == "kept"
    assert "1 attempt" in entries[0]["observed"]
    assert entries[0]["model"] == "qwen3:8b"


def test_autopilot_pull_records_reverted_then_blocks_retry(
        tmp_path, simlog):
    import httpx

    def _down(name):
        raise httpx.ConnectError("down", request=None)

    with pytest.raises(autopilot.PullError, match="after 2 attempts"):
        autopilot.pull_model("http://x", "qwen3:8b", stream_fn=_down,
                             sim_path=str(simlog))
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 1
    assert entries[0]["status"] == "reverted"
    assert "2 attempts" in entries[0]["observed"]
    # Retry without a new reason: blocked before any stream call.
    calls = {"n": 0}

    def _counting(name):
        calls["n"] += 1
        return _ok_stream(name)

    with pytest.raises(autopilot.PullError, match="sim_blocked"):
        autopilot.pull_model("http://x", "qwen3:8b",
                             stream_fn=_counting, sim_path=str(simlog))
    assert calls["n"] == 0
    assert len(sim.read_entries(str(simlog))) == 1


def test_autopilot_pull_new_reason_proceeds(tmp_path, simlog):
    import httpx

    def _down(name):
        raise httpx.ConnectError("down", request=None)

    with pytest.raises(autopilot.PullError):
        autopilot.pull_model("http://x", "qwen3:8b", stream_fn=_down,
                             sim_path=str(simlog))
    out = autopilot.pull_model(
        "http://x", "qwen3:8b", stream_fn=_ok_stream,
        sim_path=str(simlog), sim_new_reason="network is back up")
    assert out["ok"] is True
    entries = sim.read_entries(str(simlog))
    assert len(entries) == 2
    assert "network is back up" in entries[1]["rationale"]
    assert entries[1]["status"] == "kept"


def test_autopilot_run_pull_logs_sim_audit_event(tmp_path, simlog,
                                                 monkeypatch):
    db = _db(tmp_path)
    settings = _settings(tmp_path)

    def _fake_pull(base_url, name, on_progress=None, stream_fn=None,
                   max_attempts=2, control=None, sim_path=None,
                   sim_new_reason=None):
        return real_pull(
            base_url, name, on_progress=on_progress,
            stream_fn=_ok_stream, max_attempts=max_attempts,
            control=control, sim_path=sim_path,
            sim_new_reason=sim_new_reason)

    real_pull = autopilot.pull_model
    monkeypatch.setattr(autopilot, "pull_model", _fake_pull)
    result = autopilot._run_pull(db, settings, "qwen3:8b",
                                 sim_path=str(simlog))
    assert result["ok"] is True
    assert result["sim_entry_id"]
    events = audit.list_events(db, limit=20)
    assert any(e["kind"] == "sim" for e in events)
    assert len(sim.read_entries(str(simlog))) == 1
