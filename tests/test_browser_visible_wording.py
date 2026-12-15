"""Web-flow plan, Phase 1: the browser is VISIBLE, everywhere Dot talks.

A model that is told "the browser is hidden" says so to the user, who is
looking at the window. These tests keep that wording from coming back:
in the house rules, in every skill prompt, in the tool descriptions, and
in anything the model writes (the claim guard rewrites it).
"""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import claim_guard, skills, tools
from ora_dot.house_rules import HOUSE_RULES

BAD = re.compile(
    r"\b(hidden|invisible)\b|chhupa|chhup\s?kar|peeche|can'?t see it in this chat",
    re.IGNORECASE)
SKILL_DIR = Path(skills.__file__).parent / "skills"
SKILL_FILES = sorted(SKILL_DIR.glob("*.json"))


def test_house_rules_have_no_hidden_wording_and_say_visible():
    assert not BAD.search(HOUSE_RULES), BAD.search(HOUSE_RULES).group(0)
    assert "visible window" in HOUSE_RULES


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.stem)
def test_no_skill_prompt_says_the_browser_is_hidden(path):
    d = json.loads(path.read_text(encoding="utf-8"))
    for key in ("system_prompt", "description"):
        m = BAD.search(d.get(key, "") or "")
        assert not m, f"{path.name}:{key}: {m.group(0)!r}"


def test_skill_files_were_found():
    assert len(SKILL_FILES) >= 20


def test_no_browser_tool_description_says_hidden():
    for t in tools.TOOL_SCHEMAS:
        fn = t["function"]
        if fn["name"].startswith("browser_"):
            assert not BAD.search(fn["description"]), fn["name"]


@pytest.mark.parametrize("name", ["general-assistant", "browser-agent",
                                  "research-public-web"])
def test_browser_skills_tell_the_model_the_window_is_visible(name):
    d = json.loads((SKILL_DIR / f"{name}.json").read_text(encoding="utf-8"))
    assert "visible" in d["system_prompt"].lower()


def test_general_assistant_does_not_claim_a_hidden_worker():
    d = json.loads((SKILL_DIR / "general-assistant.json").read_text("utf-8"))
    assert "hidden worker" not in d["system_prompt"]


# -- claim guard: a hidden-browser sentence from the model is rewritten --

@pytest.mark.parametrize("sentence", [
    "The browser is hidden, so you will not see the page.",
    "I opened it in a hidden browser.",
    "The browser runs invisibly in the background.",
    "Browser chhupa hua hai, tumhe page nahi dikhega.",
    "The page is open in an invisible worker.",
    "I used a hidden worker to read the page.",
])
def test_claim_guard_rewrites_hidden_browser_sentences(sentence):
    out, claims = claim_guard.verify_reply(f"Done. {sentence} Thanks.", [])
    assert not BAD.search(out), out
    assert "visible" in out
    assert any(c.get("outcome") == "reframed" for c in claims)
    assert out.startswith("Done.") and out.rstrip().endswith("Thanks.")


@pytest.mark.parametrize("text", [
    "Your hidden files are in the Documents folder.",
    "The invisible-ink article is on example.com.",
    "Nothing to do here.",
    "",
])
def test_claim_guard_leaves_unrelated_hidden_words_alone(text):
    out, claims = claim_guard.verify_reply(text, [])
    assert out.strip() == text.strip()
    assert not any(c.get("outcome") == "reframed" for c in claims)


def test_claim_guard_is_idempotent_on_the_visible_sentence():
    once, _ = claim_guard.verify_reply("The browser is hidden.", [])
    twice, _ = claim_guard.verify_reply(once, [])
    assert once == twice
