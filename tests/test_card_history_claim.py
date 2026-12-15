"""Teji's 3 live bugs (2026-12-15): a file request opened the browser
card; the next turn forgot the file; reply and footer disagreed."""

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, claim_guard, intent_rules, skills
from ora_dot.config import Settings
from ora_dot.database import Database

ROOT = Path(__file__).resolve().parents[1]
REG = skills.load_skills()

FILE_ASKS = ["show me that file?", "show me that file", "dikhao wo file",
             "wo file kholo", "padho main.py", "show me the file",
             "file dikhao", "kholo report.txt", "read that file"]


class Seq:
    """Scripted model: returns replies in order, records every prompt."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def chat(self, messages, tools=None, model=None, **kw):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0)


def call(name, args):
    return {"content": "", "tool_calls": [
        {"function": {"name": name, "arguments": args}}]}


def say(text):
    return {"content": text, "tool_calls": []}


def env(tmp_path):
    (tmp_path / "hello.txt").write_text("hi there")
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir()
    return db, s


def turn(db, s, ad, msg, cid=None):
    return asyncio.run(agent.run_chat_async(
        db, s, ad, msg, conversation_id=cid))


# ---- Bug 1: a file ask is never a browser job -----------------------------

@pytest.mark.parametrize("msg", FILE_ASKS)
def test_file_ask_never_routes_to_browser_agent(msg):
    assert skills.match_skill(msg, REG).name != "browser-agent", msg


@pytest.mark.parametrize("msg", FILE_ASKS)
def test_file_ask_never_offers_the_browser(msg):
    assert not claim_guard.wants_browser_offer(
        msg, "", skills.BROWSER_TASK_SIGNALS), msg


@pytest.mark.parametrize("msg", FILE_ASKS)
def test_file_ask_is_not_a_list_request(msg, tmp_path):
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    assert intent_rules.required_tool(msg, s) is None, msg


def test_web_asks_still_offer_the_browser():
    sig = skills.BROWSER_TASK_SIGNALS
    assert claim_guard.wants_browser_offer("do it for me", "", sig)
    assert claim_guard.wants_browser_offer(
        "show me https://example.com", "", sig)
    assert claim_guard.wants_browser_offer("log in to github", "", sig)


def test_show_me_that_file_reads_the_file_with_no_browser_card(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([call("read_file", {"path": "hello.txt"}),
              say("Here is hello.txt: hi there")])
    out = turn(db, s, ad, "show me that file?")
    assert [a["tool"] for a in out["actions"]] == ["read_file"]
    assert out["browser_agent_offer"] is None
    assert "browser agent" not in out["reply"].lower()
    assert "hi there" in out["reply"]


def test_no_browser_agent_bolo_wording_in_prompts():
    pat = re.compile(r"Browser Agent bolo|Browser Agent offer|hidden|invisible",
                     re.IGNORECASE)
    files = [ROOT / "backend/ora_dot/house_rules.py"] + [
        ROOT / f"backend/ora_dot/skills/{n}.json"
        for n in ("general-assistant", "browser-agent", "research-public-web")]
    for f in files:
        assert not pat.search(f.read_text()), f.name


def test_prompts_say_file_asks_use_file_tools_not_the_browser():
    rules = (ROOT / "backend/ora_dot/house_rules.py").read_text().lower()
    assert "never the browser" in rules or "not the browser" in rules


# ---- Bug 2: history carries across turns --------------------------------------

def test_the_file_is_still_known_on_turn_three(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([
        say("hello.txt is ready — approve the card and I will make it."),
        call("read_file", {"path": "hello.txt"}),
        say("Here is hello.txt: hi there"),
        call("read_file", {"path": "hello.txt"}),
        say("Here is hello.txt again: hi there"),
    ])
    o1 = turn(db, s, ad, "ek chhoti file banao")
    cid = o1["conversation_id"]
    turn(db, s, ad, "show me that file", cid)
    n_before = len(ad.seen)
    turn(db, s, ad, "show me that file", cid)
    prompt = json.dumps(ad.seen[n_before])
    assert "ek chhoti file banao" in prompt
    assert "hello.txt" in prompt
    assert "Here is hello.txt: hi there" in prompt


def test_five_turn_cross_references_survive(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([say("The file holds one greeting line."),
              say("Yes, same file: it is tiny, only a few characters."),
              say("Nothing else is in the folder besides notes."),
              say("I would keep the name as it is, simple is good."),
              say("Anything more you want from that text file?")])
    cid = None
    for i in range(5):
        o = turn(db, s, ad, f"us file me kya hai? turn {i}", cid)
        cid = o["conversation_id"]
    last = json.dumps(ad.seen[-1])
    for i in range(4):
        assert f"turn {i}" in last
    assert "one greeting line" in last and "keep the name" in last


def test_tool_results_of_an_earlier_turn_reach_the_next_prompt(tmp_path):
    """The model must see WHAT the earlier turn read, not just prose."""
    db, s = env(tmp_path)
    ad = Seq([call("read_file", {"path": "hello.txt"}),
              say("Done."), say("ok")])
    o = turn(db, s, ad, "read hello.txt")
    n = len(ad.seen)
    turn(db, s, ad, "us file me kya likha tha?", o["conversation_id"])
    prompt = json.dumps(ad.seen[n])
    # the earlier turn's tool (name + target) is in the prompt; its
    # content is not (names only, never file content)
    assert "read_file" in prompt and "hello.txt (ok)" in prompt
    assert "hi there" not in prompt


def test_turn_memory_is_masked_and_per_conversation(tmp_path):
    from ora_dot import turn_memory
    db, s = env(tmp_path)
    cid = turn(db, s, Seq([say("ok")]), "hello")["conversation_id"]
    turn_memory.record(db, s, cid, "ora-dot", [{
        "tool": "read_file",
        "args": {"path": "C:/x/.env password=hunter2hunter2"},
        "result": {"ok": True}}])
    note = turn_memory.recall(db, cid)
    assert "read_file" in note and "hunter2hunter2" not in note
    assert turn_memory.recall(db, "other-conversation") == ""
    turn_memory.record(db, s, cid, "ora-dot", [])
    assert turn_memory.recall(db, cid) == note


def test_same_request_twice_is_not_called_a_failed_repeat(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([call("read_file", {"path": "hello.txt"}),
              say("Here is hello.txt: hi there"),
              call("read_file", {"path": "hello.txt"}),
              say("Here is hello.txt: hi there")])
    o1 = turn(db, s, ad, "show me that file")
    o2 = turn(db, s, ad, "show me that file", o1["conversation_id"])
    assert "hi there" in o2["reply"]
    assert "could not do that" not in o2["reply"]
    assert "browser" not in o2["reply"].lower()
    assert [a["tool"] for a in o2["actions"]] == ["read_file"]


def test_repeat_without_a_tool_never_mentions_the_browser_for_a_file(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([say("I have nothing to add about the file."),
              say("I have nothing to add about the file."),
              say("I have nothing to add about the file.")])
    o1 = turn(db, s, ad, "wo file ka kya hua")
    o2 = turn(db, s, ad, "wo file ka kya hua", o1["conversation_id"])
    assert "browser" not in o2["reply"].lower()


# ---- Bug 3: one turn, one truth ---------------------------------------------------

def test_tool_ran_then_claim_is_allowed_and_footer_matches(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([call("read_file", {"path": "hello.txt"}),
              say("I read the file hello.txt. It says: hi there")])
    out = turn(db, s, ad, "read_file chala ke batao hello.txt")
    assert "I did not do that" not in out["reply"]
    assert [a["tool"] for a in out["actions"]] == ["read_file"]


def test_chat_only_turn_has_no_actions_and_no_ran_claim(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([say("Sab theek hai, tum batao.")])
    out = turn(db, s, ad, "kya haal hai")
    assert out["actions"] == []
    assert "I did not do that" not in out["reply"]


def test_claim_without_a_tool_is_rewritten_and_actions_empty(tmp_path):
    db, s = env(tmp_path)
    ad = Seq([say("I read the file hello.txt. It says: hi there")])
    out = turn(db, s, ad, "kya haal hai")
    assert out["actions"] == []
    assert "hi there" not in out["reply"] or "I did not do that" in out["reply"]


def test_claim_guard_and_footer_share_one_results_object(tmp_path):
    """The reply and the footer are built from the same list; a claim
    is checked against exactly the actions the footer will show."""
    actions = [{"tool": "read_file", "args": {"path": "hello.txt"},
                "result": {"ok": True, "path": str(tmp_path / "hello.txt"),
                           "text": "hi there"}}]
    out = claim_guard.verify_reply(
        "I read the file hello.txt for you.", actions)
    text = out[0] if isinstance(out, tuple) else out
    assert "I did not do that" not in text
    assert "read_file" in claim_guard.summarize_actions(actions)
    assert "I did not do that" in (
        claim_guard.verify_reply("I read the file hello.txt.", [])[0]
        if isinstance(claim_guard.verify_reply("x", []), tuple)
        else claim_guard.verify_reply("I read the file hello.txt.", []))


def test_opened_a_file_claim_is_backed_by_read_file():
    actions = [{"tool": "read_file", "args": {"path": "hello.txt"},
                "result": {"ok": True, "path": "/w/hello.txt"}}]
    out, _ = claim_guard.verify_reply("I opened hello.txt for you.", actions)
    assert "I did not do that" not in out
    out, _ = claim_guard.verify_reply("I opened hello.txt for you.", [])
    assert "I did not do that" in out


def test_opening_a_url_still_needs_a_browser_result():
    actions = [{"tool": "read_file", "args": {"path": "hello.txt"},
                "result": {"ok": True, "path": "/w/hello.txt"}}]
    out, _ = claim_guard.verify_reply(
        "I opened https://example.com for you.", actions)
    assert "I did not do that" in out


def test_forced_contradiction_in_one_turn_is_impossible(tmp_path):
    """read_file ran; the model says it 'opened' the file. The reply
    must not say 'I did not do that' while the footer lists read_file."""
    db, s = env(tmp_path)
    ad = Seq([call("read_file", {"path": "hello.txt"}),
              say("I opened hello.txt. It says: hi there")])
    out = turn(db, s, ad, "show me that file")
    ran = [a["tool"] for a in out["actions"]]
    said_not_done = "I did not do that" in (out["reply"] or "")
    assert not (said_not_done and ran), (out["reply"], ran)
    assert "hi there" in out["reply"]
