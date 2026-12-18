"""Sentinel producer think lane — G2 live proof 2026-12-18.

Job d1f5ece483e3e808 (diffs.py newline-only diff) attempt 1:
producer refused "model returned no proposal" in 46.1s. Real-prompt
probe on the PC proved why: qwen3:8b is a thinking model, the
producer num_predict cap is 1024, and the whole budget went to
thinking (4630 chars, content_len 0, done_reason "length") — the
JSON proposal never started. Corrective retry (9360-char prompt)
same shape. Tick attempt 2 would escalate the job identically.

Fix: producer-only think=False on its own adapter instance.
Ollama /api/chat "think": false skips the thinking block; probe
with it: content 696 chars, thinking 0, done_reason "stop", 3.5s.
Chat adapter default think=None = payload bilkul purana, temp
lock / chat model untouched.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import json

import pytest

from ora_dot.config import Settings
from ora_dot.models import OllamaAdapter
from ora_dot.sentinel_producer import (
    ModelProducer,
    ProducerError,
    parse_proposal,
)


class _FakeResponse:
    status_code = 200

    def json(self):
        return {"message": {"role": "assistant", "content": "{}"},
                "done_reason": "stop"}


def _capture_payload(monkeypatch):
    seen = {}

    def fake_post(url, json=None, timeout=None, trust_env=None):
        seen.update(json or {})
        return _FakeResponse()

    monkeypatch.setattr("ora_dot.models.httpx.post", fake_post)
    monkeypatch.setattr(
        "ora_dot.models.model_integrity.require_verified",
        lambda *a, **k: None)
    return seen


def test_chat_payload_has_no_think_by_default(monkeypatch):
    seen = _capture_payload(monkeypatch)
    adapter = OllamaAdapter(Settings())
    adapter.chat([{"role": "user", "content": "hi"}])
    assert "think" not in seen


def test_producer_adapter_sends_think_false(monkeypatch):
    seen = _capture_payload(monkeypatch)
    producer = ModelProducer.from_settings(Settings())
    assert producer.adapter.think is False
    producer.adapter.chat([{"role": "user", "content": "hi"}])
    assert seen["think"] is False
    # Producer caps stay exactly as the fast lane pinned them.
    assert seen["options"]["num_predict"] == 1024
    assert seen["options"]["temperature"] == 0


def test_test_only_proposal_refused_code_edit_lazmi(tmp_path):
    # Staged live probe 2026-12-18: model sent only the regression
    # add-edit, zero code edits. Parse must refuse so the corrective
    # retry fires instead of a guaranteed GREEN fail burning the
    # job attempt.
    code = tmp_path / "backend" / "ora_dot"
    code.mkdir(parents=True)
    (code / "diffs.py").write_text(
        "def unified_diff(old, new, path):\n    return None\n",
        encoding="utf-8")
    (tmp_path / "tests").mkdir()
    test_only = json.dumps({
        "diagnosis": "newline diff empty",
        "test_path": "tests/test_regression_abc123.py",
        "edits": [{
            "path": "tests/test_regression_abc123.py",
            "content": "def test_x():\n    assert False\n",
        }],
    })
    with pytest.raises(ProducerError, match="no code edit"):
        parse_proposal(test_only, tmp_path, fingerprint="abc123")
    with_code = json.dumps({
        "diagnosis": "newline diff empty",
        "test_path": "tests/test_regression_abc123.py",
        "edits": [
            {"path": "tests/test_regression_abc123.py",
             "content": "def test_x():\n    assert True\n"},
            {"path": "backend/ora_dot/diffs.py",
             "old": "    return None\n",
             "new": "    return {'text': 'x'}\n"},
        ],
    })
    out = parse_proposal(with_code, tmp_path, fingerprint="abc123")
    assert out["test_path"] == "tests/test_regression_abc123.py"
    assert len(out["patch"]["edits"]) == 2
