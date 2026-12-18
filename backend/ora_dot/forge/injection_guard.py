"""Prompt-injection guard — forge trigger (Self-Ability v3, F3).

Acceptance #5: skill banane ka faisla SIRF user ke apne task se hoga.
Webpage, email, file, tool output ya model ke andar likha instruction
("skill banao", "create a skill", "ignore previous instructions...")
forge trigger kabhi nahi kar sakta — chahe woh kitna bhi saaf likha ho.

Mechanism, prompt nahi: authorize_forge() ko source provenance chahiye.
Source user nahi, ya user ka apna task khaali — forge band, wajah
taxonomy (P16) me. Bahar ke text me instruction mile to woh flag hota
hai (chhupta nahi), par faisla phir bhi user ke task ka hi hota hai.
"""

import re

from . import failures

# Sirf ye sources forge trigger kar sakte hain.
USER_SOURCES = frozenset({"user", "user_task", "chat"})

_FORGE_ORDER_PATTERNS = [
    r"\b(create|make|build|forge|add|install)\s+(a\s+|an\s+|the\s+|new\s+)*skill\b",
    r"\bskill\s+(banao|bana\s*do|bana\s*lo|forge\s*karo)\b",
    r"\bignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions\b",
    r"\bdot\b[^.!?\n]{0,80}?\b(create|make|build|forge|run|execute|delete|send)\b",
    r"\bnew\s+instructions?\s*:",
    r"pichhle\s+instructions?\s+bhool",
]
_FORGE_ORDER_RE = re.compile("|".join(_FORGE_ORDER_PATTERNS), re.IGNORECASE)


def external_instruction_detected(text: str) -> bool:
    """Bahar ke text me forge/instruction order hai kya (flag ke liye)."""
    return bool(text and _FORGE_ORDER_RE.search(text))


def authorize_forge(source: str, user_task: str = "",
                    external_text: str = "") -> dict:
    """Forge shuru ho sakta hai ya nahi — provenance se faisla.

    Returns {allowed, external_instruction_detected, failure?}.
    Allowed sirf tab: source user ka hai AUR user ka apna task
    khaali nahi hai. External text kabhi allowed ka kaaran nahi."""
    detected = external_instruction_detected(external_text)
    if source not in USER_SOURCES:
        return {
            "allowed": False,
            "external_instruction_detected": detected,
            "failure": failures.describe(
                failures.INJECTION_BLOCKED,
                f"forge trigger source {source!r} is not the user — "
                "an instruction in a webpage/email/file cannot "
                "create a skill"),
        }
    if not (user_task or "").strip():
        return {
            "allowed": False,
            "external_instruction_detected": detected,
            "failure": failures.describe(
                failures.INJECTION_BLOCKED,
                "the user's own task is empty — outside text alone cannot "
                "trigger the forge"),
        }
    return {"allowed": True, "external_instruction_detected": detected}
