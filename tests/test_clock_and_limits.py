"""Production-readiness Phase 3 (rest): the clock and the honest limit.

The model guessed today's date (its training-data date). The system
prompt now carries today's real local date, the time rounded DOWN to a
15-minute step (so the prompt, and the model's cache behind it, changes
only four times an hour), the timezone, and a plain statement of what
Dot is: a local model that can be wrong. Nothing is added to the message
list, so the chat structure other code relies on is unchanged.
"""
import re
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent
from ora_dot.config import Settings
from ora_dot.database import Database

TORONTO = timezone(timedelta(hours=-5), "EST")


def _at(h, m, tz=TORONTO, day=(2026, 12, 15)):
    return datetime(*day, h, m, tzinfo=tz)


def test_clock_line_has_exact_date_zone_and_a_rounded_time():
    line = agent.clock_line(_at(15, 52))
    assert "Tuesday 2026-12-15" in line
    assert "about 15:45" in line
    assert "UTC-05:00" in line and "EST" in line


@pytest.mark.parametrize("minute,want", [
    (0, "16:00"), (1, "16:00"), (14, "16:00"), (15, "16:15"),
    (29, "16:15"), (30, "16:30"), (44, "16:30"), (45, "16:45"), (59, "16:45"),
])
def test_time_is_rounded_down_to_a_15_minute_step(minute, want):
    assert f"about {want}" in agent.clock_line(_at(16, minute))


def test_line_is_identical_within_a_step_and_differs_across_steps():
    assert agent.clock_line(_at(16, 1)) == agent.clock_line(_at(16, 14))
    assert agent.clock_line(_at(16, 14)) != agent.clock_line(_at(16, 15))


def test_midnight_and_zones_without_a_name():
    assert "2026-12-15" in agent.clock_line(_at(0, 7))
    assert "about 00:00" in agent.clock_line(_at(0, 7))
    utc = agent.clock_line(datetime(2026, 1, 1, 9, 31, tzinfo=UTC))
    assert "2026-01-01" in utc and "UTC+00:00" in utc and "about 09:30" in utc
    india = agent.clock_line(_at(23, 59, timezone(timedelta(hours=5, minutes=30))))
    assert "UTC+05:30" in india and "about 23:45" in india


def test_default_uses_the_real_local_clock():
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    assert today in agent.clock_line()


def _ctx(tmp_path, model="qwen-test:35b", now=None):
    s = Settings(data_dir=tmp_path, workdir=tmp_path, model=model)
    return agent.machine_context_text(s, ["read_file"], now)


def test_machine_context_carries_the_clock_and_says_not_to_guess(tmp_path):
    text = _ctx(tmp_path, now=_at(15, 52))
    assert "Today is Tuesday 2026-12-15" in text
    assert "Never guess today's date" in text


def test_machine_context_states_what_dot_is_and_its_limit(tmp_path):
    text = _ctx(tmp_path, model="qwen-test:35b")
    assert "local" in text and "qwen-test:35b" in text
    assert "can be wrong" in text and "web_search" in text


def test_machine_context_is_stable_inside_a_step(tmp_path):
    assert _ctx(tmp_path, now=_at(10, 1)) == _ctx(tmp_path, now=_at(10, 14))


class Recorder:
    def __init__(self):
        self.seen = None

    def chat(self, messages, tools=None, model=None):
        if self.seen is None:
            self.seen = [dict(m) for m in messages]
        return {"role": "assistant", "content": "ok"}


def test_the_model_gets_todays_date_in_its_one_system_prompt(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    ad = Recorder()
    r = agent.run_chat(db, s, ad, "aaj kya date hai?")
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    systems = [m for m in ad.seen if m["role"] == "system"]
    assert len(systems) == 1 and today in systems[0]["content"]
    assert ad.seen[-1] == {"role": "user", "content": "aaj kya date hai?"}
    stored = [m["content"] for m in agent.get_history(db, r["conversation_id"])]
    assert stored == ["aaj kya date hai?", "ok"]


def test_clock_line_has_no_digits_that_change_every_minute(tmp_path):
    line = agent.clock_line(_at(16, 7))
    assert not re.search(r":0[1-9]\b|:1[1-4]\b", line)
