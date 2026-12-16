"""Layer 5: the failure corpus. These turns were killed in live use
(a reply replaced by the canned 'I did not do that' line, or by a
Browser-Agent deferral). Every build replays them through the REAL
chat pipeline with a fake model and checks BEHAVIOUR, not exact text:
the reply is non-empty, carries no canned line, and is on the topic.
A new kill = a new fixture here (one failing fixture fails the PR)."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent
from ora_dot.config import Settings
from ora_dot.database import Database

CORPUS = json.loads(
    (Path(__file__).parent / "guard_corpus" / "turns.json").read_text("utf-8"))
CANNED = ("I did not do that", "no tool result in this turn",
          "Browser Agent section", "paste the task there",
          "I did not do anything")


class Adapter:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        return {"role": "assistant", "content": self.reply}


def _run(tmp_path, message, reply):
    db = Database(tmp_path / "c.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    ad = Adapter(reply)
    res = asyncio.run(agent.run_chat_async(
        db, settings, ad, message, skill_name="general-assistant"))
    return res, ad, db


@pytest.mark.parametrize("turn", CORPUS, ids=[t["id"] for t in CORPUS])
def test_corpus_turn_is_answered(tmp_path, turn):
    res, ad, _db = _run(tmp_path, turn["message"], turn["model_reply"])
    reply = res["reply"]
    assert reply and reply.strip(), "reply must never be empty"
    for canned in CANNED:
        assert canned not in reply, f"canned line leaked: {canned}"
    low = reply.lower()
    assert any(w in low for w in turn["topic"]), "reply must stay on the question"
    assert ad.calls == 1, "the guard must not cost an extra model call"


def test_corpus_has_the_required_kinds():
    ids = {t["id"] for t in CORPUS}
    assert {"no-reply-chat-1", "no-reply-chat-2"} <= ids
    assert sum(1 for t in CORPUS if len(t["message"]) > 1000) >= 3
