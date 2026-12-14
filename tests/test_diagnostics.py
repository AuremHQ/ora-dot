"""Self-diagnostics: Dot says why it won't start / is stuck, in
plain words, with a fix hint per problem."""

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import diagnostics
from ora_dot.config import Settings


def _settings(tmp_path, **kw):
    return Settings(data_dir=tmp_path, **kw)


def _by_id(report):
    return {c["id"]: c for c in report["checks"]}


def test_report_shape_and_plain_summary(tmp_path):
    report = diagnostics.run_diagnostics(
        _settings(tmp_path),
        ollama_probe=lambda url: (True, ["qwen3:8b"]),
        port_probe=lambda host, port: False)
    assert report["ok"] is True
    assert report["summary"]
    ids = _by_id(report)
    for expected in ("port", "ollama", "model", "data_dir",
                     "database", "disk", "frontend"):
        assert expected in ids, expected
        assert ids[expected]["status"] in ("ok", "warn", "fail")
        assert ids[expected]["message"]


def test_port_in_use_is_fail_with_fix_hint(tmp_path):
    report = diagnostics.run_diagnostics(
        _settings(tmp_path),
        ollama_probe=lambda url: (True, ["qwen3:8b"]),
        port_probe=lambda host, port: True)
    check = _by_id(report)["port"]
    assert check["status"] == "fail"
    assert "8898" in check["message"]
    assert check["fix"]
    assert report["ok"] is False


def test_ollama_down_and_model_missing(tmp_path):
    report = diagnostics.run_diagnostics(
        _settings(tmp_path),
        ollama_probe=lambda url: (False, []),
        port_probe=lambda host, port: False)
    ids = _by_id(report)
    assert ids["ollama"]["status"] == "fail"
    assert "Ollama" in ids["ollama"]["fix"]
    assert ids["model"]["status"] == "fail"
    assert "qwen3:8b" in ids["model"]["message"]


def test_model_missing_but_ollama_up(tmp_path):
    report = diagnostics.run_diagnostics(
        _settings(tmp_path),
        ollama_probe=lambda url: (True, ["llama3:8b"]),
        port_probe=lambda host, port: False)
    ids = _by_id(report)
    assert ids["ollama"]["status"] == "ok"
    assert ids["model"]["status"] == "fail"
    assert "ollama pull qwen3:8b" in ids["model"]["fix"]


def test_real_port_probe_sees_listener():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    try:
        port = sock.getsockname()[1]
        assert diagnostics.port_in_use("127.0.0.1", port) is True
    finally:
        sock.close()
    assert diagnostics.port_in_use("127.0.0.1", port) is False


def test_port_check_ok_when_dot_itself_running(tmp_path):
    report = diagnostics.run_diagnostics(
        _settings(tmp_path),
        ollama_probe=lambda url: (True, ["qwen3:8b"]),
        port_probe=lambda host, port: True,
        self_running=True)
    check = _by_id(report)["port"]
    assert check["status"] == "ok"
    assert "running" in check["message"]
