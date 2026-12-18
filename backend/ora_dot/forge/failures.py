"""Failure taxonomy (Self-Ability Plan v3, F3, P16).

Har forge/skill failure exactly ek category me girti hai, aur har
category ke saath teen cheezein bandhi hain: retry banta hai ya nahi,
user ko kya karna hai (saaf shabdon me), aur cooldown kitna hai.
Bina category ke failure = bug: classify() har exception/result ko
taxonomy me badalta hai, UNKNOWN aakhri rasta hai, chhupa nahi.
"""

MANIFEST_VIOLATION = "MANIFEST_VIOLATION"
INJECTION_BLOCKED = "INJECTION_BLOCKED"
SCAN_FAILED = "SCAN_FAILED"
PROBE_FAILED = "PROBE_FAILED"
TEST_FAILED = "TEST_FAILED"
TIMEOUT = "TIMEOUT"
BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
TRIGGER_COLLISION = "TRIGGER_COLLISION"
DEPENDENCY_BLOCKED = "DEPENDENCY_BLOCKED"
RUNTIME_ESCAPE = "RUNTIME_ESCAPE"
UNKNOWN = "UNKNOWN"

CATEGORIES = (
    MANIFEST_VIOLATION, INJECTION_BLOCKED, SCAN_FAILED, PROBE_FAILED,
    TEST_FAILED, TIMEOUT, BUDGET_EXHAUSTED, MODEL_UNAVAILABLE,
    TRIGGER_COLLISION, DEPENDENCY_BLOCKED, RUNTIME_ESCAPE, UNKNOWN,
)

_INFO = {
    MANIFEST_VIOLATION: {
        "retryable": False, "cooldown_hours": 0,
        "user_action": "the skill manifest must be fixed; "
                       "Dot will rewrite it itself or stop",
    },
    INJECTION_BLOCKED: {
        "retryable": False, "cooldown_hours": 0,
        "user_action": "nothing — an instruction in outside content was "
                       "blocked; state your task in your own words",
    },
    SCAN_FAILED: {
        "retryable": True, "cooldown_hours": 0,
        "user_action": "nothing — the skill code was stopped by the safety scan and "
                       "was not registered",
    },
    PROBE_FAILED: {
        "retryable": True, "cooldown_hours": 0,
        "user_action": "nothing — while running, the skill went outside its manifest and "
                       "was not registered",
    },
    TEST_FAILED: {
        "retryable": True, "cooldown_hours": 0,
        "user_action": "nothing — the skill tests failed; "
                       "the forge will try again",
    },
    TIMEOUT: {
        "retryable": True, "cooldown_hours": 0,
        "user_action": "try again; if it keeps happening the skill is "
                       "heavy — report it",
    },
    BUDGET_EXHAUSTED: {
        "retryable": False, "cooldown_hours": 24,
        "user_action": "forge budget (25 calls / 15 min / 500 MB) "
                       "exhausted; 3 failures in a row means a 24h cooldown",
    },
    MODEL_UNAVAILABLE: {
        "retryable": True, "cooldown_hours": 0,
        "user_action": "Ollama/model is off — start it and ask again; "
                       "the forge will resume from there",
    },
    TRIGGER_COLLISION: {
        "retryable": False, "cooldown_hours": 0,
        "user_action": "the new skill was stealing an existing skill's trigger; "
                       "a different name/trigger is needed",
    },
    DEPENDENCY_BLOCKED: {
        "retryable": False, "cooldown_hours": 0,
        "user_action": "the dependency is outside the whitelist; approval on the download "
                       "card will be needed",
    },
    RUNTIME_ESCAPE: {
        "retryable": False, "cooldown_hours": 0,
        "user_action": "the skill tried to go outside its manifest — "
                       "it was disabled; see the report",
    },
    UNKNOWN: {
        "retryable": True, "cooldown_hours": 0,
        "user_action": "the reason is not clear — see the ledger/report; "
                       "a retry is reasonable",
    },
}


def describe(category: str, detail: str = "") -> dict:
    """Ek failure ka poora record: category + retry + user action."""
    if category not in _INFO:
        category = UNKNOWN
    info = _INFO[category]
    return {
        "category": category,
        "retryable": info["retryable"],
        "cooldown_hours": info["cooldown_hours"],
        "user_action": info["user_action"],
        "detail": detail,
    }


def classify(exc_or_result, detail: str = "") -> dict:
    """Exception ya result-dict ko taxonomy me badlo (P16).

    Order sakht hai: injection/scan/probe jaise safety fail kabhi
    generic retry me nahi ghulenge."""
    if isinstance(exc_or_result, dict):
        category = exc_or_result.get("category") or \
            exc_or_result.get("error") or ""
        mapping = {
            "manifest_blocked": RUNTIME_ESCAPE,
            "rate_limited": BUDGET_EXHAUSTED,
            "timeout": TIMEOUT,
            "cancelled": TIMEOUT,
            "skill_exited": PROBE_FAILED,
            "broker_error": UNKNOWN,
        }
        if category in _INFO:
            return describe(category, detail or
                            str(exc_or_result.get("detail", "")))
        return describe(mapping.get(category, UNKNOWN),
                        detail or str(exc_or_result.get("detail", "")))

    exc = exc_or_result
    text = f"{type(exc).__name__}: {exc}".lower()
    if "injection" in text:
        return describe(INJECTION_BLOCKED, detail or str(exc))
    if "whitelist" in text or "dependency" in text:
        return describe(DEPENDENCY_BLOCKED, detail or str(exc))
    if "collision" in text or "trigger" in text and "chura" in text:
        return describe(TRIGGER_COLLISION, detail or str(exc))
    if isinstance(exc, (ConnectionError, ConnectionRefusedError,
                        ConnectionResetError, BrokenPipeError)):
        return describe(MODEL_UNAVAILABLE, detail or str(exc))
    if isinstance(exc, TimeoutError) or "timed out" in text:
        return describe(TIMEOUT, detail or str(exc))
    if "budget" in text:
        return describe(BUDGET_EXHAUSTED, detail or str(exc))
    # ManifestError/RegistryError bina khaas shabd ke = manifest galti.
    if type(exc).__name__ in ("ManifestError", "RegistryError",
                              "ValueError"):
        return describe(MANIFEST_VIOLATION, detail or str(exc))
    return describe(UNKNOWN, detail or str(exc))
