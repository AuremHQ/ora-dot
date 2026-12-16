"""Broken mid-response: context cap cut the reply (Dec 15).

Live proof: prompt 12,058 tokens + generated 229 = 12,287 against a
12,288 context wall. Big local model got num_ctx 4096 tier, reserve
only 1024, and done_reason=length was ignored — reply stopped
mid-sentence with no continuation.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.config import Settings
from ora_dot import models


def test_big_local_model_gets_large_context():
    s = Settings()
    assert s.num_ctx_for(
        "orcarouter/Qwen4-35B-A3B-abliterated:mix-31g") >= 32768
    assert s.num_ctx_for("qwen3:8b") >= 16384


def test_reply_reserve_leaves_real_room():
    assert Settings().context_reserve_tokens >= 4096


def test_length_cut_needs_continuation():
    assert models.needs_continuation(
        {"content": "aadha jawab", "tool_calls": [],
         "done_reason": "length"})
    assert not models.needs_continuation(
        {"content": "pura jawab", "tool_calls": [],
         "done_reason": "stop"})
    assert not models.needs_continuation(
        {"content": "", "tool_calls": [{"function": {}}],
         "done_reason": "length"})
