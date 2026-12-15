"""Turn timing (Dec 15 2026): where do the 103 s go?

A content-free record per model call: history load, prompt build,
first token, total, plus Ollama's own load / prompt-eval / generation
numbers. Measure first; optimise the biggest part after.
"""
import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, models, turn_timing
from ora_dot.config import Settings
from ora_dot.database import Database

NS = 1_000_000_000


def test_ollama_stats_converts_ns_to_ms():
    out = turn_timing.ollama_stats_ms({
        "load_duration": 62 * NS, "prompt_eval_duration": 31 * NS,
        "prompt_eval_count": 4812, "eval_duration": 10 * NS,
        "eval_count": 120, "total_duration": 103 * NS})
    assert out["model_load_ms"] == 62000
    assert out["prompt_eval_ms"] == 31000
    assert out["prompt_tokens"] == 4812
    assert out["generation_ms"] == 10000
    assert out["generated_tokens"] == 120


@pytest.mark.parametrize("bad", [None, {}, "x", 5, {"load_duration": None},
                                 {"load_duration": "abc"},
                                 {"load_duration": -5}, {"eval_count": [1]}])
def test_ollama_stats_tolerates_garbage(bad):
    out = turn_timing.ollama_stats_ms(bad)
    assert isinstance(out, dict)
    assert all(isinstance(v, (int, float)) and v >= 0 for v in out.values())


def test_describe_names_the_biggest_part():
    line = turn_timing.describe({
        "first_token_ms": 94000, "total_ms": 103000, "history_ms": 300,
        "prompt_build_ms": 100, "model_load_ms": 62000,
        "prompt_eval_ms": 31000, "generation_ms": 9800,
        "prompt_tokens": 4812, "messages": 22})
    assert "model load 62.0s" in line
    assert "prompt eval 31.0s" in line
    assert line.index("biggest: model load") > 0
    assert "\n" not in line


def test_describe_without_ollama_numbers_still_works():
    line = turn_timing.describe({"first_token_ms": 3000, "total_ms": 4000,
                                 "history_ms": 5, "prompt_build_ms": 2})
    assert "first token 3.0s" in line and "biggest" not in line


def test_record_is_content_free_and_written_as_jsonl(tmp_path):
    rec = {"model": "qwen3:8b", "first_token_ms": 10, "total_ms": 20,
           "messages": 3, "prompt_chars": 999}
    turn_timing.write_record(tmp_path, rec)
    lines = (tmp_path / "turn-timing.jsonl").read_text().splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert data["model"] == "qwen3:8b" and "ts" in data
    # Only whitelisted numeric / model fields are stored: free text is dropped.
    turn_timing.write_record(tmp_path, {"model": "m", "content": "SECRET TEXT",
                                        "messages": 1, "error": "x" * 5000})
    assert "SECRET TEXT" not in (tmp_path / "turn-timing.jsonl").read_text()


def test_file_rotates_and_stays_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(turn_timing, "MAX_BYTES", 2000)
    for i in range(200):
        turn_timing.write_record(tmp_path, {"model": "m", "messages": i,
                                            "total_ms": i})
    size = (tmp_path / "turn-timing.jsonl").stat().st_size
    assert size <= 2000 + 400
    assert (tmp_path / "turn-timing.jsonl.1").exists()
    assert not (tmp_path / "turn-timing.jsonl.2").exists()


def test_write_never_raises(tmp_path):
    blocker = tmp_path / "afile"
    blocker.write_text("x")
    turn_timing.write_record(blocker / "sub", {"model": "m"})  # must not raise
    turn_timing.write_record(tmp_path, {"messages": object()})  # must not raise


def test_summarize_reads_back_the_biggest_part(tmp_path):
    for load in (60000, 64000):
        turn_timing.write_record(tmp_path, {
            "model": "m", "first_token_ms": load + 3000, "total_ms": load + 9000,
            "model_load_ms": load, "prompt_eval_ms": 2000,
            "generation_ms": 5000, "history_ms": 10, "prompt_build_ms": 5})
    s = turn_timing.summarize(tmp_path)
    assert s["count"] == 2
    assert s["biggest"] == "model load"
    assert s["avg_ms"]["model_load_ms"] == 62000


# -- _call_adapter: first token / total / stats, message untouched --------

class StreamAdapter:
    def __init__(self):
        self.last_stats = {"load_duration": 2 * NS,
                           "prompt_eval_duration": 1 * NS,
                           "prompt_eval_count": 50,
                           "eval_duration": NS // 2, "eval_count": 7}

    async def achat_stream(self, messages, tools=None, model=None):
        await asyncio.sleep(0.05)
        yield {"role": "assistant", "content": "He", "tool_calls": [], "done": False}
        await asyncio.sleep(0.05)
        yield {"role": "assistant", "content": "Hello.", "tool_calls": [], "done": True}


def test_call_adapter_records_first_token_and_total(tmp_path):
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    turn_timing.begin_turn()
    turn_timing.note("history_ms", 12.0)
    turn_timing.note("prompt_build_ms", 3.0)
    msg = asyncio.run(agent._call_adapter(
        StreamAdapter(), [{"role": "user", "content": "private words"}],
        [], None, model="qwen3:8b", settings=s))
    assert msg["content"] == "Hello."          # reply unchanged
    assert "stats" not in msg
    rec = json.loads((tmp_path / "turn-timing.jsonl").read_text().splitlines()[-1])
    assert 40 <= rec["first_token_ms"] <= rec["total_ms"]
    assert rec["model_load_ms"] == 2000 and rec["prompt_tokens"] == 50
    assert rec["history_ms"] == 12.0 and rec["prompt_build_ms"] == 3.0
    assert rec["messages"] == 1 and rec["model"] == "qwen3:8b"
    assert "private words" not in (tmp_path / "turn-timing.jsonl").read_text()


def test_call_adapter_without_settings_or_stats_is_unchanged(tmp_path):
    class Sync:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}
    msg = asyncio.run(agent._call_adapter(Sync(), [], [], None))
    assert msg["content"] == "ok"
    assert not list(tmp_path.iterdir())


def test_failed_model_call_still_records_and_reraises(tmp_path):
    class Boom:
        async def achat_stream(self, messages, tools=None, model=None):
            await asyncio.sleep(0.01)
            raise RuntimeError("model gone")
            yield  # pragma: no cover
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    turn_timing.begin_turn()
    with pytest.raises(RuntimeError):
        asyncio.run(agent._call_adapter(Boom(), [], [], None, settings=s))
    rec = json.loads((tmp_path / "turn-timing.jsonl").read_text().splitlines()[-1])
    assert rec["ok"] is False and rec["error_type"] == "RuntimeError"
    assert "model gone" not in json.dumps(rec)


# -- the real adapter captures Ollama's own stats ------------------------

def test_ollama_adapter_keeps_last_stats(tmp_path, monkeypatch):
    body = "\n".join([
        json.dumps({"message": {"content": "Hi"}, "done": False}),
        json.dumps({"message": {"content": "!"}, "done": True,
                    "load_duration": 3 * NS, "prompt_eval_count": 11,
                    "prompt_eval_duration": NS, "eval_count": 2,
                    "eval_duration": NS // 4, "total_duration": 5 * NS}),
    ]) + "\n"
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(
            lambda req: httpx.Response(200, content=body.encode()))
        return real(*a, **kw)

    monkeypatch.setattr(models.httpx, "AsyncClient", factory)
    adapter = models.OllamaAdapter(Settings(data_dir=tmp_path))

    async def run():
        out = None
        async for chunk in adapter.achat_stream([{"role": "user", "content": "hi"}]):
            out = chunk
        return out

    final = asyncio.run(run())
    assert final["content"] == "Hi!" and "stats" not in final
    assert adapter.last_stats["load_duration"] == 3 * NS
    assert adapter.last_stats["prompt_eval_count"] == 11


# -- end to end through the real turn ------------------------------------

def test_a_real_chat_turn_writes_a_timing_record(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)

    class A(StreamAdapter):
        model = "qwen3:8b"

        def is_available(self):
            return True
    result = agent.run_chat(db, s, A(), "hello there")
    assert result["reply"]
    rec = json.loads((tmp_path / "turn-timing.jsonl").read_text().splitlines()[-1])
    assert rec["history_ms"] >= 0 and rec["prompt_build_ms"] >= 0
    assert rec["messages"] >= 2
    assert "hello there" not in (tmp_path / "turn-timing.jsonl").read_text()


# -- readable from the app (so the numbers are not stuck in a file) ------

def test_timing_endpoint_needs_the_token_and_returns_the_breakdown(tmp_path):
    from tests import test_p0_security as p0
    client, auth = p0._authed_headers(tmp_path)
    client.cookies.clear()
    assert client.get("/api/diagnostics/turn-timing",
                      headers=dict(p0.LOCAL)).status_code == 401
    turn_timing.write_record(tmp_path, {
        "model": "qwen3:8b", "first_token_ms": 94000, "total_ms": 103000,
        "model_load_ms": 62000, "prompt_eval_ms": 31000,
        "generation_ms": 9800, "history_ms": 30, "prompt_build_ms": 9,
        "prompt_tokens": 4812, "messages": 22})
    r = client.get("/api/diagnostics/turn-timing", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["summary"]["biggest"] == "model load"
    assert body["summary"]["count"] == 1
    assert "model load 62.0s" in body["recent"][0]["line"]
    assert body["file"].endswith("turn-timing.jsonl")


def test_timing_endpoint_with_no_data_is_an_honest_empty(tmp_path):
    from tests import test_p0_security as p0
    client, auth = p0._authed_headers(tmp_path)
    body = client.get("/api/diagnostics/turn-timing", headers=auth).json()
    assert body["summary"]["count"] == 0 and body["recent"] == []
