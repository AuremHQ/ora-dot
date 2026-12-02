"""Model selection: every downloaded chat-capable model is pickable,
the dispatcher really runs the picked model, embedding models are
refused as the brain, and a missing model falls back to qwen3:8b.

Teji's order Dec 2 17:20 (D-01): all downloaded chat-capable models
are usable; the default brain stays qwen3:8b. nomic-embed-text is an
embedding model — it can never be the chat model.

Every test runs against the real HTTP API (TestClient) and the real
agent loop. The model is a real OllamaAdapter pointed at a FakeOllama
HTTP server — never a real Ollama.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot.config import Settings
from ora_dot.models import OllamaAdapter

try:  # tests/ is a package (has __init__.py) under pytest
    from tests.test_streaming_context import FakeOllama, _client, _wait_for
except ImportError:  # direct file run
    from test_streaming_context import FakeOllama, _client, _wait_for

EMBEDDING = {"name": "nomic-embed-text:latest", "size": 274000000}
ALPIE = {"name": "169pi/alpie-seed:latest", "size": 5600000000}


def _real_client(tmp_path, fake):
    """The real app with a real OllamaAdapter pointed at the fake."""
    adapter = OllamaAdapter(Settings(
        data_dir=tmp_path, ollama_url=fake.url))
    return _client(tmp_path, adapter), adapter


def test_select_refuses_embedding_model(tmp_path):
    """nomic-embed-text cannot chat, so it can never be the brain:
    400 with a clear message, and the model is unchanged."""
    with FakeOllama(
            extra_models=[EMBEDDING],
            show_caps={"nomic-embed-text:latest": ["embedding"]}) as fake:
        client, adapter = _real_client(tmp_path, fake)
        before = client.app.state.settings.model
        r = client.post("/api/models/select",
                        json={"model": "nomic-embed-text:latest"})
        assert r.status_code == 400
        assert "embedding" in r.json()["error"].lower()
        assert client.app.state.settings.model == before
        assert adapter.model == before


def test_select_bare_family_embedding_refused(tmp_path):
    """The bare-family path ("nomic-embed-text" matching exactly one
    tag) goes through the same capabilities check — an embedding
    model cannot sneak in as the brain without its full tag."""
    with FakeOllama(
            extra_models=[EMBEDDING],
            show_caps={"nomic-embed-text:latest": ["embedding"]}) as fake:
        client, adapter = _real_client(tmp_path, fake)
        r = client.post("/api/models/select",
                        json={"model": "nomic-embed-text"})
        assert r.status_code == 400
        assert "embedding" in r.json()["error"].lower()
        assert adapter.model == "qwen3:8b"


def test_select_accepts_chat_model_with_tools(tmp_path):
    """alpie-seed (Qwen3.5 9B, tools/thinking/completion) is a chat
    model: 200, and both the setting and the live adapter switch."""
    with FakeOllama(
            extra_models=[ALPIE],
            show_caps={"169pi/alpie-seed:latest":
                       ["completion", "tools", "thinking"]}) as fake:
        client, adapter = _real_client(tmp_path, fake)
        r = client.post("/api/models/select",
                        json={"model": "169pi/alpie-seed:latest"})
        assert r.status_code == 200
        assert r.json()["model"] == "169pi/alpie-seed:latest"
        assert client.app.state.settings.model == "169pi/alpie-seed:latest"
        assert adapter.model == "169pi/alpie-seed:latest"


def test_select_rejects_weird_names(tmp_path):
    """Empty, blank, traversal, shell-metachar and unicode names are
    all refused with 400 — never treated as a model, never run."""
    with FakeOllama() as fake:
        client, adapter = _real_client(tmp_path, fake)
        for weird in ("", "   ", "../x", "qwen3:8b; rm -rf /",
                      "qwen3:8b\u202e", "qwen3:8b\nqwen3:4b"):
            r = client.post("/api/models/select", json={"model": weird})
            assert r.status_code == 400, weird
        assert client.app.state.settings.model == "qwen3:8b"
        assert adapter.model == "qwen3:8b"


def test_models_list_includes_capabilities(tmp_path):
    """GET /api/models reports each model's capabilities, so the UI
    can tell a chat model from an embedding model."""
    with FakeOllama(
            extra_models=[EMBEDDING],
            show_caps={"nomic-embed-text:latest": ["embedding"]}) as fake:
        client, _ = _real_client(tmp_path, fake)
        models = client.get("/api/models").json()["models"]
        by_name = {m["name"]: m for m in models}
        assert by_name["qwen3:8b"]["capabilities"] == ["completion"]
        assert by_name["nomic-embed-text:latest"]["capabilities"] == \
            ["embedding"]
        assert "qwen3:4b" in by_name


def test_select_show_failure_proceeds(tmp_path):
    """Only a POSITIVE embedding-only signal refuses a model. A model
    whose /api/show reports no capabilities at all is still
    selectable — the chat call itself fails loudly if it can't chat."""
    with FakeOllama(show_caps={"qwen3:4b": []}) as fake:
        client, adapter = _real_client(tmp_path, fake)
        r = client.post("/api/models/select", json={"model": "qwen3:4b"})
        assert r.status_code == 200
        assert adapter.model == "qwen3:4b"


def test_dispatcher_uses_selected_model(tmp_path):
    """The harness bug (per-run model stored but ignored) does NOT
    exist in Dot: after selecting qwen3:4b, the chat request the
    agent actually sends carries model qwen3:4b."""
    with FakeOllama() as fake:
        client, _ = _real_client(tmp_path, fake)
        r = client.post("/api/models/select", json={"model": "qwen3:4b"})
        assert r.status_code == 200
        run = client.post("/api/chat", json={"message": "hi"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        assert final["result"]["status"] == "ok"
        chat_reqs = [p for p in fake.requests if "messages" in p]
        assert chat_reqs, "no chat request reached Ollama"
        assert all(p["model"] == "qwen3:4b" for p in chat_reqs)


def test_missing_model_falls_back_to_qwen3_8b(tmp_path):
    """The configured model was deleted from Ollama: the turn still
    runs, on qwen3:8b, for this run only — settings and adapter are
    NOT silently rewritten — and the result says so."""
    tags = [{"name": "qwen3:8b", "size": 5000000000}]
    with FakeOllama(tags=tags, strict_models=True) as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url,
            model="gone-model:latest"))
        client = _client(tmp_path, adapter)
        client.app.state.settings.model = "gone-model:latest"
        run = client.post("/api/chat", json={"message": "hi"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        assert final["result"]["status"] == "ok"
        chat_reqs = [p for p in fake.requests if "messages" in p]
        assert chat_reqs, "no chat request reached Ollama"
        assert all(p["model"] == "qwen3:8b" for p in chat_reqs)
        assert final["result"]["model_fallback"] == {
            "requested": "gone-model:latest", "used": "qwen3:8b"}
        # The configured model was NOT silently rewritten.
        assert client.app.state.settings.model == "gone-model:latest"
        assert adapter.model == "gone-model:latest"


def test_missing_model_and_missing_fallback_fails_plainly(tmp_path):
    """Neither the configured model nor qwen3:8b is installed: the
    run fails with a plain message naming both — never a crash, never
    a bare traceback."""
    tags = [{"name": "qwen3:4b", "size": 2500000000}]
    with FakeOllama(tags=tags, strict_models=True) as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url,
            model="gone-model:latest"))
        client = _client(tmp_path, adapter)
        client.app.state.settings.model = "gone-model:latest"
        run = client.post("/api/chat", json={"message": "hi"}).json()
        final = _wait_for(client, run["run_id"], "done", timeout=10)
        result = final["result"]
        assert result["status"] == "failed"
        assert result["failure"]["kind"] == "model_missing"
        assert "gone-model:latest" in result["reply"]
        assert "qwen3:8b" in result["reply"]
        chat_reqs = [p for p in fake.requests if "messages" in p]
        assert chat_reqs == [], "no model call should have been attempted"


def test_has_model_exact_match(tmp_path):
    """has_model is an exact match: 'qwen3:4b' must NOT match an
    installed 'qwen3:4b-instruct' (the old startswith did)."""
    tags = [{"name": "qwen3:4b-instruct", "size": 2500000000},
            {"name": "qwen3:8b", "size": 5000000000}]
    with FakeOllama(tags=tags) as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        assert adapter.has_model("qwen3:4b") is False
        assert adapter.has_model("qwen3:4b-instruct") is True
        assert adapter.has_model("qwen3:8b") is True
        assert adapter.has_model("no-such-model") is False


def test_model_capabilities(tmp_path):
    """POST /api/show capabilities: completion for a chat model,
    embedding for nomic, None for an unknown model (never raises)."""
    with FakeOllama(
            extra_models=[EMBEDDING],
            show_caps={"nomic-embed-text:latest": ["embedding"]}) as fake:
        adapter = OllamaAdapter(Settings(
            data_dir=tmp_path, ollama_url=fake.url))
        assert adapter.model_capabilities("qwen3:8b") == ["completion"]
        assert adapter.model_capabilities(
            "nomic-embed-text:latest") == ["embedding"]
        assert adapter.model_capabilities("no-such-model") is None
