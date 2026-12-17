"""v4 Phase 3: speed foundations (warm model, shorter carried history).

Live numbers (Teji's PC, Dec 15): model load 20.4 s on the first turn,
prompt 5,290 tokens, and a multi-step task re-sends every earlier tool
result in full on every round. Three fixes, each proved here:

  1. keep_alive is a setting (default 30m, env ORA_DOT_KEEP_ALIVE) used
     by every Ollama call, and the model is warmed in the background at
     startup so the first message does not pay the load.
  2. Tool results from EARLIER rounds are shortened before the next model
     call; the newest round stays whole.
  3. The fixed part of the prompt has a size budget, so it cannot creep
     back up unnoticed.
"""
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, context, models
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.models import OllamaAdapter

# -- 1. keep_alive + warm-up ---------------------------------------------

def test_keep_alive_default_is_30m():
    assert Settings(data_dir=Path("/tmp")).keep_alive == "30m"


@pytest.mark.parametrize("env,want", [
    ("5m", "5m"), ("2h", "2h"), ("90s", "90s"), ("-1", "-1"),
    ("forever", "30m"), ("", "30m"), ("10 minutes", "30m"),
    ("9999999999999999m", "30m"),
])
def test_keep_alive_env_override_is_validated(monkeypatch, tmp_path, env, want):
    monkeypatch.setenv("ORA_DOT_KEEP_ALIVE", env)
    s = Settings.from_env() if hasattr(Settings, "from_env") else None
    assert s is not None and s.keep_alive == want


def _capture(monkeypatch):
    seen = []

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"message": {"role": "assistant", "content": "hi"},
                    "response": ""}

        def raise_for_status(self):
            return None

    def fake_post(url, json=None, timeout=None, trust_env=None, **kw):
        seen.append((url, json))
        return Resp()

    monkeypatch.setattr(httpx, "post", fake_post)
    return seen


def test_adapter_chat_sends_the_setting_not_a_constant(monkeypatch, tmp_path):
    seen = _capture(monkeypatch)
    a = OllamaAdapter(Settings(data_dir=tmp_path, keep_alive="7m"))
    a.chat([{"role": "user", "content": "hi"}])
    assert seen[-1][1]["keep_alive"] == "7m"


def test_warm_model_posts_an_empty_generate_with_keep_alive(monkeypatch, tmp_path):
    seen = _capture(monkeypatch)
    s = Settings(data_dir=tmp_path, keep_alive="30m")
    assert models.warm_model(s) is True
    url, body = seen[-1]
    assert url.endswith("/api/generate")
    assert body["model"] == s.model
    assert body["prompt"] == "" and body["keep_alive"] == "30m"
    assert body["stream"] is False


@pytest.mark.parametrize("exc", [
    httpx.ConnectError("down"), httpx.ReadTimeout("slow"),
    OSError("socket"), ValueError("bad"), RuntimeError("boom"),
])
def test_warm_model_never_raises(monkeypatch, tmp_path, exc):
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(httpx, "post", boom)
    assert models.warm_model(Settings(data_dir=tmp_path)) is False


def test_warm_up_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("ORA_DOT_WARM_MODEL", "0")
    assert Settings.from_env().warm_model_on_start is False
    monkeypatch.setenv("ORA_DOT_WARM_MODEL", "1")
    assert Settings.from_env().warm_model_on_start is True
    monkeypatch.delenv("ORA_DOT_WARM_MODEL")
    assert Settings.from_env().warm_model_on_start is True


# -- 2. older tool results are shortened ----------------------------------------

def _round(call_text, tool_text):
    return [{"role": "assistant", "content": "",
             "tool_calls": [{"function": {"name": "read_file",
                                          "arguments": {"path": "x"}}}]},
            {"role": "tool", "content": tool_text}]


def test_old_tool_results_are_shortened_new_round_stays_whole():
    big_old, big_new = "A" * 9000, "B" * 9000
    msgs = ([{"role": "user", "content": "go"}]
            + _round("c1", big_old) + _round("c2", big_new))
    n = context.condense_old_tool_results(msgs, limit=1200)
    assert n == 1
    old, new = msgs[2]["content"], msgs[4]["content"]
    assert len(old) <= 1200 and old.startswith("AAAA") and "shortened" in old
    assert new == big_new


def test_short_results_and_other_roles_are_untouched():
    msgs = ([{"role": "user", "content": "U" * 5000}]
            + _round("c1", "ok") + [{"role": "assistant", "content": "S" * 5000}]
            + _round("c2", "T" * 5000))
    before = json.dumps(msgs)
    assert context.condense_old_tool_results(msgs, limit=1200) == 0
    assert json.dumps(msgs) == before


def test_no_tool_round_yet_means_nothing_is_old():
    msgs = [{"role": "user", "content": "U" * 9000}]
    assert context.condense_old_tool_results(msgs) == 0
    assert context.condense_old_tool_results([]) == 0


def test_condense_is_idempotent_and_handles_odd_content():
    msgs = ([{"role": "user", "content": "go"}]
            + _round("c1", "é" * 9000)
            + [{"role": "tool", "content": None}]
            + [{"role": "tool", "content": ["list"]}]
            + _round("c2", "x" * 3000))
    assert context.condense_old_tool_results(msgs, limit=1200) == 1
    snap = json.dumps(msgs)
    assert context.condense_old_tool_results(msgs, limit=1200) == 0
    assert json.dumps(msgs) == snap
    assert msgs[2]["content"].count("é") > 100         # unicode kept


@pytest.mark.parametrize("limit", [0, -5, 1, 50])
def test_absurd_limit_is_clamped_not_a_crash(limit):
    msgs = [{"role": "user", "content": "go"}] + _round("a", "Z" * 9000) \
        + _round("b", "Y" * 10)
    assert context.condense_old_tool_results(msgs, limit=limit) == 1
    assert len(msgs[2]["content"]) >= 100


class ThreeRoundAdapter:
    """Reads a big file twice, then answers. Records what the model
    was shown on each call."""

    def __init__(self):
        self.calls = 0
        self.seen = []

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        self.seen.append([m["content"] for m in messages
                          if m.get("role") == "tool"])
        if self.calls <= 2:
            name = "one.txt" if self.calls == 1 else "two.txt"
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "read_file",
                              "arguments": {"path": name}}}]}
        return {"role": "assistant", "content": "done"}


def test_agent_loop_shortens_round_one_before_round_three(tmp_path):
    (tmp_path / "one.txt").write_text("1" * 20000, encoding="utf-8")
    (tmp_path / "two.txt").write_text("2" * 20000, encoding="utf-8")
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    ad = ThreeRoundAdapter()
    r = agent.run_chat(db, s, ad, "read both")
    assert r["reply"] == "done" and len(r["actions"]) == 2
    # call 2 saw one tool result; call 3 saw two.
    assert len(ad.seen[1]) == 1 and len(ad.seen[2]) == 2
    first, second = ad.seen[2]
    assert len(first) <= context.OLD_TOOL_RESULT_CHARS
    assert len(second) > context.OLD_TOOL_RESULT_CHARS      # newest whole
    # the user-facing record keeps the FULL result
    assert len(json.dumps(r["actions"][0]["result"])) > 5000


# -- 3. the fixed prompt has a budget ------------------------------------------------

def test_fixed_prompt_parts_stay_inside_their_budget():
    from ora_dot.house_rules import HOUSE_RULES
    # Was 2,851 / budget 2,900 before rules 11 (CHAIN-FIRST) and 12
    # (CAPABILITY ROUTING), Teji hard rules added 2026-12-16. The
    # budget is a ratchet against drift, not a reason to drop them.
    assert len(HOUSE_RULES) <= 4500
    assert len(agent.SYSTEM_PROMPT) <= 2300               # was ~2,164
