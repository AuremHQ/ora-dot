"""Model Autopilot tests — detection, recommendation, consented download
(with progress + retry), and the real generation check.

No real Ollama is needed: a tiny fake Ollama HTTP server answers
/api/version, /api/tags, /api/pull, /api/show, and /api/chat. The PC is
never involved.
"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import autopilot  # noqa: E402

GB = 1024 ** 3


def _hw(ram_gb, vram_gb=None):
    return {
        "ram_gb": ram_gb,
        "gpu": ({"name": "Test GPU", "vram_bytes": vram_gb * GB}
                if vram_gb is not None else None),
    }


def _disk(free_gb):
    return {"free_bytes": int(free_gb * GB), "free_gb": free_gb}


# --- recommendation -------------------------------------------------------

def test_recommend_8b_when_it_fits():
    rec = autopilot.recommend(_hw(32, 8), _disk(100), [])
    assert rec["model"] == "qwen3:8b"
    assert rec["fallback"]["model"] == "qwen3:4b"
    assert rec["already_installed"] is False


def test_recommend_8b_on_ram_alone_no_gpu():
    rec = autopilot.recommend(_hw(16), _disk(100), ["qwen3:8b"])
    assert rec["model"] == "qwen3:8b"
    assert rec["already_installed"] is True


def test_recommend_4b_when_ram_too_small_for_8b():
    rec = autopilot.recommend(_hw(6), _disk(100), [])
    assert rec["model"] == "qwen3:4b"
    assert rec["fallback"]["model"] == "qwen3:1.7b"


def test_recommend_17b_when_only_it_fits():
    rec = autopilot.recommend(_hw(3), _disk(3), [])
    assert rec["model"] == "qwen3:1.7b"
    assert rec["fallback"] is None


def test_recommend_none_when_disk_too_small():
    rec = autopilot.recommend(_hw(32, 8), _disk(1), [])
    assert rec["model"] is None
    assert "free disk" in rec["reason"]


def test_recommend_gpu_vram_can_carry_8b():
    # 4 GB RAM is too little for 8b on CPU, but 8 GB VRAM carries it.
    rec = autopilot.recommend(_hw(4, 8), _disk(100), [])
    assert rec["model"] == "qwen3:8b"


# --- hardware / disk detection --------------------------------------------

def test_detect_hardware_keys():
    hw = autopilot.detect_hardware()
    assert hw["os"]
    assert hw["cpu_count"] and hw["cpu_count"] >= 1
    assert hw["ram_gb"] is None or hw["ram_gb"] > 0


def test_detect_disk_free_positive(tmp_path):
    disk = autopilot.detect_disk(tmp_path)
    assert disk["free_bytes"] > 0
    assert disk["free_gb"] > 0
    assert disk["path"] == str(tmp_path)


# --- existing-Ollama detection --------------------------------------------

class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def test_detect_ollama_real_server():
    def fake_get(url, **kw):
        if url.endswith("/api/version"):
            return _Resp(200, {"version": "0.34.2"})
        return _Resp(200, {"models": [{"name": "qwen3:8b"}]})
    out = autopilot.detect_ollama("http://localhost:11434", get=fake_get)
    assert out["reachable"] is True
    assert out["real"] is True
    assert out["models"] == ["qwen3:8b"]


def test_detect_ollama_fake_stub_is_not_real():
    def fake_get(url, **kw):
        return _Resp(200, {"version": "0.0.0-fake", "models": []})
    out = autopilot.detect_ollama("http://localhost:11434", get=fake_get)
    assert out["reachable"] is True
    assert out["real"] is False


def test_detect_ollama_down():
    def fake_get(url, **kw):
        raise ConnectionError("refused")
    out = autopilot.detect_ollama("http://localhost:11434", get=fake_get)
    assert out["reachable"] is False
    assert out["error"]


# --- download: progress + retry --------------------------------------------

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


def test_pull_retries_once_then_succeeds():
    import httpx

    calls = {"n": 0}

    def fake_stream(name):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("down", request=None)
        return _StreamResp([
            '{"status":"pulling","total":100,"completed":40}',
            '{"status":"success","total":100,"completed":100}',
        ])

    progress = []
    out = autopilot.pull_model("http://x", "qwen3:8b",
                               on_progress=progress.append,
                               stream_fn=fake_stream)
    assert out["ok"] is True
    assert out["attempts"] == 2
    assert out["bytes_completed"] == 100
    assert progress[-1]["status"] == "success"


def test_pull_fails_after_two_attempts():
    import httpx

    def fake_stream(name):
        raise httpx.ConnectError("down", request=None)

    with pytest.raises(autopilot.PullError, match="after 2 attempts"):
        autopilot.pull_model("http://x", "qwen3:8b", stream_fn=fake_stream)


# --- verification: real generation check -----------------------------------

def test_verify_passes_when_model_answers_from_passage():
    def chat(messages, model=None):
        if "exactly the word OK" in messages[0]["content"]:
            return {"content": "OK"}
        return {"content": "The price is $12,300."}
    out = autopilot.verify_model(chat, "qwen3:8b")
    assert out["ok"] is True
    assert [c["name"] for c in out["checks"]] == [
        "short_reply", "passage_question"]


def test_verify_fails_when_model_cannot_answer_from_passage():
    def chat(messages, model=None):
        return {"content": "I do not know."}
    out = autopilot.verify_model(chat, "qwen3:8b")
    assert out["ok"] is False
    assert out["checks"][1]["passed"] is False


# --- HTTP endpoints against a fake Ollama ---------------------------------

class FakeOllama:
    """Minimal Ollama: version/tags/pull/show/chat, all canned."""

    def __init__(self):
        self.pulls = []
        self._server = None
        self._thread = None

    def __enter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D102 - quiet
                pass

            def _send(self, body: bytes):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                if self.path == "/api/version":
                    body = json.dumps({"version": "9.9.9-test"}).encode()
                elif self.path == "/api/tags":
                    body = json.dumps({"models": []}).encode()
                else:
                    body = b"{}"
                self._send(body)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                if self.path == "/api/pull":
                    name = json.loads(raw or b"{}").get("name", "")
                    outer.pulls.append(name)
                    lines = (
                        '{"status":"pulling","total":100,"completed":50}\n'
                        '{"status":"success","total":100,"completed":100}\n'
                    ).encode()
                    self._send(lines)
                elif self.path == "/api/show":
                    self._send(json.dumps(
                        {"model_info": {"llama.context_length": 32768}}
                    ).encode())
                elif self.path == "/api/chat":
                    payload = json.loads(raw or b"{}")
                    text = payload["messages"][0]["content"]
                    if "exactly the word OK" in text:
                        reply = "OK"
                    elif "Alder Grove" in text:
                        reply = "The price is $12,300."
                    else:
                        reply = "hello"
                    self._send(json.dumps(
                        {"message": {"role": "assistant", "content": reply}}
                    ).encode())
                else:
                    self._send(b"{}")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *a):
        self._server.shutdown()
        self._server.server_close()
        return False

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from ora_dot.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    with FakeOllama() as fake:
        monkeypatch.setattr(settings, "ollama_url", fake.url)
        from ora_dot.main import create_app
        with TestClient(create_app()) as c:
            c.fake = fake
            yield c


def test_status_endpoint_recommends_8b_on_strong_machine(client, monkeypatch):
    monkeypatch.setattr(autopilot, "detect_hardware",
                        lambda: {"os": "Windows", "os_release": "11",
                                 "machine": "AMD64", "cpu_count": 16,
                                 "ram_bytes": 32 * GB, "ram_gb": 32.0,
                                 "gpu": {"name": "RTX 5060",
                                         "vram_bytes": 8 * GB}})
    r = client.get("/api/autopilot/status")
    assert r.status_code == 200
    body = r.json()
    assert body["recommendation"]["model"] == "qwen3:8b"
    assert body["recommendation"]["fallback"]["model"] == "qwen3:4b"
    assert body["ollama"]["reachable"] is True
    assert body["disk"]["free_gb"] > 0
    assert any(c["name"] == "context_window" for c in body["checks"])


def test_download_needs_consent(client):
    r = client.post("/api/autopilot/download",
                    json={"model": "qwen3:8b", "consent": False})
    assert r.status_code == 400
    assert "consent" in r.json()["error"]
    assert client.fake.pulls == []


def test_download_rejects_unknown_model(client):
    r = client.post("/api/autopilot/download",
                    json={"model": "llama3:70b", "consent": True})
    assert r.status_code == 400
    assert client.fake.pulls == []


def test_download_with_consent_pulls_and_reports(client, monkeypatch):
    monkeypatch.setattr(autopilot, "detect_disk",
                        lambda path=None: {"path": "C:/models",
                                           "total_bytes": 100 * GB,
                                           "free_bytes": 90 * GB,
                                           "free_gb": 90.0})
    r = client.post("/api/autopilot/download",
                    json={"model": "qwen3:8b", "consent": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "success"
    assert client.fake.pulls == ["qwen3:8b"]


def test_verify_endpoint_passes_with_real_generation(client):
    r = client.post("/api/autopilot/verify", json={"model": "qwen3:8b"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["checks"][0]["passed"] is True
    assert body["checks"][1]["passed"] is True
