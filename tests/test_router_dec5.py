"""Router regression tests (Dec 2026): real tasks must never land on a
zero-tool skill (casual-chat / human-talk) or on a skill matched only
inside a path or another word. Found live: "Create a file ... hello"
went to casual-chat, a path ending "-fix" went to code-fix."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import skills

REG = skills.load_skills()


def pick(msg):
    return skills.match_skill(msg, REG).name


@pytest.mark.parametrize("msg", [
    r"Create a file named claude-test.txt in C:\Users\tejis\Documents\work with the text: hello from test",
    "Save this as notes.txt on my desktop",
    "what is the size of this folder",
    "Write hello.txt in my documents",
    "which files are in my downloads",
    "they said to move this file with the new name",
    "Create a file named a.txt in Documents with the text: ok",
    "Delete the old logs in my downloads folder",
    "Run npm install in my project folder",
])
def test_real_tasks_never_route_to_zero_tool_skills(msg):
    s = skills.match_skill(msg, REG)
    assert s.tools, (msg, s.name)


@pytest.mark.parametrize("msg", [
    r"List the files in C:\Users\tejis\aurem-loop-fix\tests and tell me the size of each file.",
    "list files in /home/me/prefix-dir/tests",
    "open the file my-bug-tracker.txt",
])
def test_keyword_inside_a_path_or_compound_word_does_not_match(msg):
    assert pick(msg) not in ("code-fix", "casual-chat", "human-talk"), msg


@pytest.mark.parametrize("msg", [
    "hello", "hi", "Hi Dot", "hey dot", "hello there", "good morning",
    "thanks", "thank you!", "bye", "shukriya",
])
def test_real_greetings_still_casual_chat(msg):
    assert pick(msg) == "casual-chat"


@pytest.mark.parametrize("msg", [
    "how are you", "tell me a joke", "i feel tired today", "cheer me up",
])
def test_human_talk_still_works(msg):
    assert pick(msg) == "human-talk"


@pytest.mark.parametrize("msg,expected", [
    ("fix this bug", "code-fix"),
    ("this crashes with an error", "code-fix"),
    ("it fixed itself", "code-fix"),
    ("summarize this document", "document-summarize"),
    ("check my gmail inbox", "email-assistant"),
    ("explain this code", "code-explain"),
])
def test_real_keywords_still_route(msg, expected):
    assert pick(msg) == expected


def test_hi_inside_words_never_matches():
    for msg in ("think about this", "within this", "something"):
        assert pick(msg) not in ("casual-chat",), msg


def test_greeting_plus_task_goes_to_a_tool_skill():
    assert skills.match_skill("hello, please create a file x.txt", REG).tools


def test_unicode_empty_and_huge_do_not_crash():
    assert pick("") == "general-assistant"
    assert pick("नमस्ते शुक्रिया 🙂")
    assert pick("hello " * 5000) 
    assert pick("\x00\x01 fix") 


def test_explicit_skill_still_wins_over_router():
    assert skills.match_skill("hello", REG, explicit="code-write").name == "code-write"


def test_scheduler_style_explicit_general_unchanged():
    assert skills.match_skill("write hello.txt", REG,
                              explicit="general-assistant").name == "general-assistant"


# --- T4: router must be linear-time on hostile input (ReDoS) -------------
import time as _time


def test_router_is_not_quadratic_on_hyphen_heavy_input():
    reg = skills.load_skills()
    txt = "a-" * 40000          # 80k chars, no dot: worst case for [\w-]+\.
    t0 = _time.perf_counter()
    skills.match_skill(txt, reg)
    assert _time.perf_counter() - t0 < 1.0


def test_router_long_message_still_routes_by_head():
    reg = skills.load_skills()
    msg = "please read C:\\work\\notes.txt " + "x " * 50000
    assert skills.match_skill(msg, reg).tools
