"""Production-readiness Phase 3 (rest): the clock and the honest limit.

The model guessed today's date (training-data date). Now: the system
prompt names the timezone (stable all day, so the prompt cache stays
valid) and the NEWEST user message carries the exact local date/time.
The prompt also says plainly what Dot is: a local model, good for
everyday tasks, not an oracle.
"""
import re
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, context
from ora_dot.config import Settings
from ora_dot.database import Database

TORONTO = timezone(timedelta(hours=-5), "EST")
NOW = datetime(2026, 12, 15, 15, 52, tzinfo=TORONTO)


def test_stamp_adds_date_time_and_zone_to_the_last_user_message_only():
    msgs = [{"role": "user", "content": "old"},
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "what is today's date?"}]
    context.stamp_now(msgs, NOW)
    assert msgs[0]["content"] == "old" and msgs[1]["content"] == "hi"
    last = msgs[2]["content"]
    assert last.startswith("[Current date and time on this PC:")
    assert "Tuesday 2026-12-15 15:52" in last
    assert "UTC-05:00" in last and "EST" in last
    assert last.endswith("what is today's date?")


def test_stamp_is_idempotent_and_does_not_mutate_the_original_dict():
    original = {"role": "user", "content": "hi"}
    msgs = [original]
    context.stamp_now(msgs, NOW)
    assert original["content"] == "hi"             # copy, not in place
    once = msgs[0]["content"]
    context.stamp_now(msgs, NOW + timedelta(minutes=5))
    assert msgs[0]["content"] == once


@pytest.mark.parametrize("msgs", [
    [], [{"role": "assistant", "content": "x"}],
    [{"role": "user", "content": None}],
    [{"role": "user", "content": ["a", "b"]}],
])
def test_stamp_skips_what_it_cannot_stamp(msgs):
    import copy
    before = copy.deepcopy(msgs)
    context.stamp_now(msgs, NOW)
    assert msgs == before


def test_stamp_handles_unicode_and_empty_text():
    msgs = [{"role": "user", "content": "आज की तारीख क्या है?"}]
    context.stamp_now(msgs, NOW)
    assert msgs[0]["content"].endswith("आज की तारीख क्या है?")
    msgs = [{"role": "user", "content": ""}]
    context.stamp_now(msgs, NOW)
    assert "2026-12-15" in msgs[0]["content"]


def test_stamp_default_uses_the_real_local_clock():
    msgs = [{"role": "user", "content": "x"}]
    context.stamp_now(msgs)
    assert datetime.now().astimezone().strftime("%Y-%m-%d") in msgs[0]["content"]


# -- system prompt: stable zone line + honest limit ---------------------------------

def _ctx(tmp_path, model="qwen-test:35b"):
    s = Settings(data_dir=tmp_path, workdir=tmp_path, model=model)
    return agent.machine_context_text(s, ["read_file"])


def test_machine_context_names_the_zone_but_has_no_clock_minute(tmp_path):
    text = _ctx(tmp_path)
    assert "time zone" in text.lower()
    assert "start of the user's latest message" in text
    assert not re.search(r"\b\d{2}:\d{2}\b", text)       # prompt-cache safe
    assert not re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text)


def test_machine_context_states_what_dot_is_and_its_limit(tmp_path):
    text = _ctx(tmp_path, model="qwen-test:35b")
    assert "local" in text and "qwen-test:35b" in text
    assert "can be wrong" in text and "web_search" in text


def test_machine_context_text_is_the_same_on_two_calls(tmp_path):
    assert _ctx(tmp_path) == _ctx(tmp_path)


# -- through the real agent loop ---------------------------------------------------------

class Recorder:
    def __init__(self):
        self.first_user = None

    def chat(self, messages, tools=None, model=None):
        if self.first_user is None:
            self.first_user = [m for m in messages if m["role"] == "user"][-1]["content"]
        return {"role": "assistant", "content": "ok"}


def test_agent_gives_the_model_todays_date_but_never_stores_the_stamp(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    ad = Recorder()
    r = agent.run_chat(db, s, ad, "aaj kya date hai?")
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    assert today in ad.first_user and ad.first_user.endswith("aaj kya date hai?")
    stored = [m["content"] for m in agent.get_history(db, r["conversation_id"])]
    assert all("Current date and time" not in c for c in stored)
    assert stored[0] == "aaj kya date hai?"


def test_stamp_uses_utc_aware_now_without_crashing():
    msgs = [{"role": "user", "content": "x"}]
    context.stamp_now(msgs, datetime(2026, 1, 1, tzinfo=UTC))
    assert "2026-01-01" in msgs[0]["content"] and "UTC+00:00" in msgs[0]["content"]
