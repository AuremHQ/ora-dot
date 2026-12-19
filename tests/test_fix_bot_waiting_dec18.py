"""Fix bot popup 0% latka (Teji 2026-12-18 19:22): generic tool
failure sirf "caught" record hota tha, use aage badhane wala koi
nahi tha (sirf shell-mangling retry update karta hai), isliye
popup 15 minute tak "fixing it · Stage 1 · 0%" jhooth dikhata
tha. Sach: pakda gaya, par auto-fix chal hi nahi raha (Sentinel
fix job same error repeat hone par banta hai, auto-fix switch
bhi ON hona chahiye). Event ab "waiting" hai, wajah ke saath,
aur purana latka "caught" bhi recent() me waiting ban jata hai.
"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import fix_bot


@pytest.fixture(autouse=True)
def _clean():
    fix_bot.clear_for_tests()
    yield
    fix_bot.clear_for_tests()


def test_generic_failure_is_waiting_not_fixing():
    ev = fix_bot.observe_tool_result(
        "read_file", {"ok": False, "error": "no such file"})
    assert ev is not None
    assert ev["status"] == "waiting"
    assert ev["stage_label"] == "caught — waiting"
    assert "no auto-fix" in ev["reason"].lower()
    assert "sentinel" in ev["reason"].lower()


def test_stale_caught_becomes_waiting_in_recent():
    old = fix_bot.record({
        "tool": "shell", "title": "Tool failed: shell",
        "step": "caught", "status": "caught",
        "ts": time.time() - 600})
    rows = fix_bot.recent()
    assert rows[0]["id"] == old["id"]
    assert rows[0]["status"] == "waiting"
    assert rows[0]["reason"]


def test_fresh_caught_stays_caught():
    # Shell retry seed jaisa fresh caught: abhi kaam shuru ho
    # raha hai, use waiting mat banao.
    fix_bot.record({
        "tool": "shell", "title": "Shell command mangled — fixing",
        "step": "caught", "status": "caught"})
    assert fix_bot.recent()[0]["status"] == "caught"


def test_waiting_reason_survives_update_and_scrub():
    ev = fix_bot.observe_tool_result(
        "shell", {"ok": False, "error": "boom"})
    updated = fix_bot.update(ev["id"], status="fixing",
                             step="fixing")
    assert updated["status"] == "fixing"
    assert updated["stage_index"] == 2
    assert updated["progress_percent"] == 33
