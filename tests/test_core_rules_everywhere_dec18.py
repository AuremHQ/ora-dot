"""Core rules har Dot tak khud pahunchen (Teji 2026-12-18 19:18).

Shikayat: AUTO mode ON hai, fir bhi Dot "approve karo" bolta raha aur
har nayi chat/bot ko humein haath se batana padta tha. Root cause:
prompt me autonomy ki LIVE state jaati hi nahi thi, aur purane static
rules abhi bhi "change = approval card" kehte the.

Chain jo ye test walk karta hai:
  DB me AUTO set -> nayi chat (main bot) ka system prompt
  -> naya banaya bot ka system prompt -> mode badlo to prompt badle
  (hardcode nahi) -> kill switch par AUTO sach band.
"""

from pathlib import Path

from ora_dot import agent, bots, profile
from ora_dot.config import Settings
from ora_dot.database import Database


class FakeAdapter:
    model = "fake"

    def __init__(self):
        self.messages = []

    def chat(self, messages, tools=None, model=None):
        self.messages = messages
        return {"role": "assistant", "content": "ok", "tool_calls": []}

    def system_prompt(self):
        return "\n".join(
            m["content"] for m in self.messages if m["role"] == "system")


def _setup(tmp_path, pack="AUTO", kill="false", gate_mode=None):
    db = Database(tmp_path / "t.sqlite3")
    if pack is not None:
        profile.set_preference(db, "autonomy.mode", pack)
    profile.set_preference(db, "autonomy.kill_switch", kill)
    if gate_mode is not None:
        profile.set_preference(db, "autonomy_mode", gate_mode)
    settings = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    return db, settings


def _run(db, settings, bot=None):
    fake = FakeAdapter()
    agent.run_chat(db, settings, fake, "hello", bot=bot)
    return fake.system_prompt()


CORE_MARKERS = (
    "CORE RULES",            # ek jagah wala lazmi block
    "approve mat mango",     # AUTO me prose approval banned
    "task poora karo",       # ek baar me complete, beech me rukna nahi
    "disk par verify",       # file claim proof ke baad
    "gap ho to khud banao",  # missing ability = forge, refusal nahi
)

STALE_LIES = (
    "Changing does not: a change opens an approval card",
    "approval card ke baad hi chalte hain",
    "a change opens an approval card.\")",
    "Never ask prose permission; a change opens an approval card",
)


def test_new_chat_gets_live_auto_state_and_core_rules(tmp_path):
    db, settings = _setup(tmp_path)
    prompt = _run(db, settings)
    for marker in CORE_MARKERS:
        assert marker in prompt, marker
    # Live state, hardcode nahi: pack AUTO + gate run-everything.
    assert "autonomy.mode=AUTO" in prompt
    assert "gate=run-everything. Matlab" in prompt
    # Hard gates phir bhi sach ke saath maujood.
    assert "delete" in prompt.lower()
    for lie in STALE_LIES:
        assert lie not in prompt, lie


def test_new_bot_gets_same_core_rules_without_being_told(tmp_path):
    db, settings = _setup(tmp_path)
    made = bots.create_bot(db, "NayaBot", job="test kaam")
    assert made["ok"], made
    prompt = _run(db, settings, bot=made["bot"])
    for marker in CORE_MARKERS:
        assert marker in prompt, marker
    assert "autonomy.mode=AUTO" in prompt
    assert "gate=run-everything. Matlab" in prompt


def test_prompt_follows_live_mode_not_hardcoded(tmp_path):
    # Pack AUTO nahi, gate ask: prompt ko wahi sach bolna hai.
    db, settings = _setup(tmp_path, pack="SEMI", gate_mode="ask")
    prompt = _run(db, settings)
    assert "autonomy.mode=SEMI" in prompt
    assert "gate=ask" in prompt
    assert "gate=run-everything. Matlab" not in prompt
    for marker in CORE_MARKERS:
        assert marker in prompt, marker


def test_kill_switch_turns_auto_truth_off(tmp_path):
    db, settings = _setup(tmp_path, kill="true")
    prompt = _run(db, settings)
    assert "kill_switch=true" in prompt
    assert "gate=run-everything. Matlab" not in prompt


def test_forge_generator_also_carries_core_rules(tmp_path):
    from ora_dot.forge.generator import make_ollama_generator

    fake = FakeAdapter()
    fake.chat = lambda messages, tools=None, model=None: (
        setattr(fake, "messages", messages)
        or {"content": '{"skill.json": "{}", "skill.py": "",'
                        ' "test_skill.py": "", "README.md": ""}'})
    make_ollama_generator(fake)({"description": "x"})
    assert "CORE RULES" in fake.system_prompt()
