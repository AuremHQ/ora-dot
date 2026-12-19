"""Vision false-gap (Teji 2026-12-18 19:07): Dot bola vision nahi
hai, forge shuru — jabki OCR vision PC par chalta hai aur
vision-assistant skill registry me hai. Root cause: har bot ka
skill subset vision-assistant ko bahar rakhta hai, aur gap gate
filtered registry padhta tha, isliye ability missing dikhi aur
duplicate skill ka forge chala (jo cooldown me turant fail hua,
par reply 'queued 5%' bolta raha).

Chain test: bot subset -> gap classify -> forge sentence.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import gap_detection as g
from ora_dot import skills

MSG = "ye screenshot dekho, isme kya hai"
MANA = "I cannot see images, mere paas vision nahi hai"


def _full_registry():
    return skills.load_skills()


def test_full_registry_has_vision_assistant():
    assert "vision-assistant" in _full_registry()


def test_vision_exists_no_forge_no_missing():
    # Vision registered hai + mana reply, koi image route fail nahi:
    # missing/forge nahi — sach ye hai ki image attach karo (OCR
    # chalega) ya scene model download ka GO do.
    result = g.classify_gap(MSG, reply=MANA, registry=_full_registry())
    assert result.category == g.DATA_CREDENTIAL_MISSING
    assert result.forge_allowed is False
    assert "vision" in result.reason.lower()
    assert "attach" in result.reason.lower()


def test_vision_route_failed_is_broken_not_missing():
    actions = [{"tool": "vision_route",
                "result": {"ok": False, "error": "ocr crashed"}}]
    result = g.classify_gap(MSG, reply=MANA,
                            registry=_full_registry(), actions=actions)
    assert result.category == g.ABILITY_BROKEN
    assert result.forge_allowed is False


def test_no_vision_registry_still_missing():
    # Sach me vision na ho to purana forge rasta bacha rahe.
    result = g.classify_gap(MSG, reply=MANA, registry={})
    assert result.category == g.ABILITY_MISSING
    assert result.forge_allowed is True


def test_agent_bot_subset_keeps_vision_and_gate_sees_full():
    # Agent wiring: bot subset me vision-assistant core skill ki
    # tarah rahe, aur gap gate ko full registry mile (bot subset
    # Dot ki ability nahi hai).
    src = (Path(__file__).resolve().parents[1]
           / "backend/ora_dot/agent.py").read_text(encoding="utf-8")
    assert "vision-assistant" in src.split("subset = {")[1].split("}")[0] \
        or "_CORE_SKILLS" in src
    gate_call = src.split("apply_gap_gate(")[1].split(")")[0]
    assert "skill_registry or registry" in gate_call


def test_forge_cooldown_sentence_is_honest():
    # Forge job turant fail (cooldown) ho to reply 'queued' jhooth
    # na bole.
    def starter(result, message):
        return {"id": "forge-abc123", "status": "failed",
                "stage": "failed", "progress_percent": 5,
                "failure_kind": "cooldown",
                "message": "3 forge failures in a row — a 24h "
                           "cooldown is running"}

    reply, result = g.apply_gap_gate(
        MANA, message=MSG, registry={}, persist=False,
        forge_starter=starter)
    assert result.category == g.ABILITY_MISSING
    assert "queued" not in reply
    assert "cooldown" in reply.lower()
