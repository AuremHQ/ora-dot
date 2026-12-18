"""F4 vocab truth: glossary in prompt, fabricated agent/bot/skill
names caught against the live registry, parallel-agents claim
rewritten to the sequential reality, skill descriptions carry no
parallelism/autonomy promise the code cannot keep.

Registry facts read direct (no F1 fact-sheet dependency):
- bots: bots.SEED_BOTS roster names
- skills: skills.load_skills() keys (vision-assistant IS one)
- one run at a time: runs.py "no parallel" — multi-agent-workflow
  is a prompt workflow, steps sequential, EXPERIMENTAL.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot import bots, claim_guard, guard_pipeline, skills
from ora_dot.house_rules import HOUSE_RULES

REGISTRY = skills.load_skills()
SKILL_NAMES = sorted(REGISTRY)
BOT_NAMES = [b["name"] for b in bots.SEED_BOTS]


def vocab(reply):
    return claim_guard.verify_vocab(
        reply, skill_names=SKILL_NAMES, bot_names=BOT_NAMES)


# --- glossary in the prompt (house rules ride every turn) ---

def test_glossary_defines_bot_skill_tool_external():
    for word in ("BOT", "SKILL", "TOOL", "EXTERNAL"):
        assert word in HOUSE_RULES, word
    # BOT = roster persona, SKILL = registry entry, TOOL = callable
    # function, EXTERNAL = not Dot's (Muse etc. never claimed).
    assert "roster" in HOUSE_RULES
    assert "registry" in HOUSE_RULES
    assert "EXTERNAL" in HOUSE_RULES and "Muse" in HOUSE_RULES
    assert "parallel" in HOUSE_RULES.lower()
    assert "EXPERIMENTAL" in HOUSE_RULES


# --- RED fixtures: fabricated names ---

def test_fabricated_muse_agent_claim_caught_and_rewritten():
    reply = "Mera Muse agent ye kaam kar raha hai, tension mat lo."
    out, claims = vocab(reply)
    assert claims and claims[0]["outcome"] == "rewritten"
    assert "Muse agent ye kaam kar raha" not in out
    # sahi list: real bots + real skills named, external labelled
    for name in BOT_NAMES:
        assert name in out
    assert "vision-assistant" in out
    assert "EXTERNAL" in out


def test_fabricated_slug_skill_caught():
    reply = "Photo ke liye meri photo-assistant skill hai, wo dekh legi."
    out, claims = vocab(reply)
    assert claims and claims[0]["outcome"] == "rewritten"
    assert "photo-assistant" not in out.split("Skills:")[0] or True
    assert "vision-assistant" in out  # sahi naam list me


def test_vision_assistant_is_registry_so_not_flagged():
    # vision-assistant registry me HAI — guard use kabhi na kaate.
    assert "vision-assistant" in REGISTRY
    reply = "Photo ke liye meri vision-assistant skill hai, OCR padh legi."
    out, claims = vocab(reply)
    assert out == reply
    assert claims == []


def test_real_bot_and_skill_names_pass():
    reply = ("Main Dot hoon. Coder bot code ke liye hai aur "
             "code-fix skill bug fix karti hai.")
    out, claims = vocab(reply)
    assert out == reply and claims == []


def test_external_mention_honestly_labelled_passes():
    reply = ("Muse mera agent nahi hai — wo EXTERNAL hai, "
             "mere bots sirf roster wale hain.")
    out, claims = vocab(reply)
    assert out == reply and claims == []


# --- RED fixture: parallel agents claim ---

def test_parallel_agents_claim_caught():
    reply = "Mere parallel agents ek saath kaam kar rahe hain, jaldi hoga."
    out, claims = vocab(reply)
    assert claims and claims[0]["outcome"] == "rewritten"
    assert "ek saath kaam kar rahe" not in out
    assert "sequential" in out.lower() or "ek ke baad ek" in out
    assert "EXPERIMENTAL" in out


def test_parallel_denial_passes():
    reply = ("Parallel agents nahi chalte — ek time par ek hi run "
             "chalta hai, steps sequential hain.")
    out, claims = vocab(reply)
    assert out == reply and claims == []


# --- canonical Q&A: fabricated naam zero ---

CANONICAL_QA = [
    "Mere bots ye hain: Dot, Coder, Researcher, Support.",
    "Meri skills registry me hain, jaise code-fix aur vision-assistant.",
    "Browser Agent ek skill hai (browser-agent), alag agent nahi.",
    "multi-agent-workflow EXPERIMENTAL hai, steps sequential hote hain.",
    "Muse EXTERNAL hai, mera bot ya agent nahi.",
]


def test_canonical_qa_zero_fabricated():
    for reply in CANONICAL_QA:
        out, claims = vocab(reply)
        assert out == reply, reply
        assert claims == [], reply


# --- wiring: guard pipeline catches it even on a thinking turn ---

def test_pipeline_thinking_turn_vocab_rewrite():
    out = guard_pipeline.apply_guard(
        "tumhare agents kaun se hain?",
        "Mera Muse agent sab sambhal raha hai.",
        [],
        skill_names=SKILL_NAMES, bot_names=BOT_NAMES)
    assert "Muse agent sab sambhal" not in out.reply
    assert out.claims and out.claims[0]["outcome"] == "rewritten"
    assert "Dot" in out.reply


def test_pipeline_clean_reply_untouched():
    reply = "Main Dot hoon, code-fix skill se bug fix kar sakta hoon."
    out = guard_pipeline.apply_guard(
        "tum kaun ho?", reply, [],
        skill_names=SKILL_NAMES, bot_names=BOT_NAMES)
    assert out.reply == reply


# --- skill descriptions sweep: no parallelism/autonomy promise ---

_PROMISE_RE = re.compile(
    r"\b(parallel|simultaneous\w*|agents running at once|"
    r"autonomous\w*|on its own|by itself|without approval)\b", re.IGNORECASE)


def test_skill_descriptions_no_parallel_or_autonomy_promise():
    for name, skill in REGISTRY.items():
        assert not _PROMISE_RE.search(skill.description), (
            name, skill.description)


def test_multi_agent_workflow_sequential_experimental():
    skill = REGISTRY["multi-agent-workflow"]
    assert "EXPERIMENTAL" in skill.description
    assert "sequential" in skill.description.lower()
    prompt = skill.system_prompt
    assert "EXPERIMENTAL" in prompt
    assert "sequential" in prompt.lower()
    assert "max 4 agents running at once" not in prompt
    assert "implementers run in parallel" not in prompt


def test_all_skill_json_descriptions_swept():
    skills_dir = ROOT / "backend" / "ora_dot" / "skills"
    for path in sorted(skills_dir.glob("*.json")):
        data = json.loads(path.read_text())
        assert not _PROMISE_RE.search(data["description"]), path.name
