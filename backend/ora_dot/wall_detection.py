"""CAPTCHA / login-wall detection — the honest hand-off (lane K, 5.4).

When the browser agent hits a CAPTCHA or a login wall, Dot must STOP
and hand control to the user — it must NEVER pretend it got through
(a fake "I passed the CAPTCHA" is exactly the false-claim bug the
truthfulness work is fixing).

``detect_wall`` is a pure function over page text / title / URL, so
the unit tests can check it without launching a browser. It is
deliberately conservative:

- CAPTCHA phrases are strong ("verify you are human", "recaptcha",
  "checking your browser") — a page that merely mentions the word
  "captcha" in an article does not match unless it also reads like a
  challenge.
- Login-wall phrases require "to continue" / "to view" / "to access"
  — a normal page with a "Sign in" link in its header does NOT match.
  A wall is only reported when the page is asking the visitor to sign
  in *before* showing the content.
"""

import re

_CAPTCHA_PHRASES = (
    "verify you are human",
    "verify you're human",
    "verify your humanity",
    "i'm not a robot",
    "i am not a robot",
    "are you a robot",
    "confirm you're not a robot",
    "confirm you are not a robot",
    "checking your browser",
    "checking if the site connection is secure",
    "unusual traffic",
    "automated access",
    "complete the captcha",
    "solve the captcha",
    "select all images",
    "press and hold",
)

_CAPTCHA_TOKENS = ("recaptcha", "hcaptcha", "turnstile", "captcha challenge")

_LOGIN_WALL_PHRASES = (
    "sign in to continue",
    "log in to continue",
    "login to continue",
    "sign in to view",
    "log in to view",
    "sign in to access",
    "log in to access",
    "sign up to continue",
    "create an account to continue",
    "sign in to read",
    "log in to read",
    "subscribe to continue",
    "subscribe to read",
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def detect_wall(text: str = "", title: str = "", url: str = "") -> dict | None:
    """Detect a CAPTCHA or login wall from page text.

    Returns {"kind": "captcha"|"login", "evidence": "<matched phrase>"}
    or None when the page looks like a normal page. The evidence is the
    exact phrase that matched, so the hand-off message can quote what
    the page actually said — never an invented reason.
    """
    hay = _norm(f"{title}\n{text}")
    for phrase in _CAPTCHA_PHRASES:
        if phrase in hay:
            return {"kind": "captcha", "evidence": phrase}
    for token in _CAPTCHA_TOKENS:
        if token in hay:
            return {"kind": "captcha", "evidence": token}
    for phrase in _LOGIN_WALL_PHRASES:
        if phrase in hay:
            return {"kind": "login", "evidence": phrase}
    return None


def wall_message(wall: dict, url: str = "") -> str:
    """The honest hand-off line for a detected wall. States what was
    seen, where, and what the user can do — never a claim of success."""
    kind = (wall or {}).get("kind", "")
    evidence = (wall or {}).get("evidence", "")
    where = f" at {url}" if url else ""
    if kind == "captcha":
        return (
            f"Stopped at a CAPTCHA{where} — the page says "
            f"'{evidence}'. Dot cannot solve CAPTCHAs, and it will not "
            "pretend it did. Take control in the browser and solve it "
            "yourself, then tell Dot to continue."
        )
    if kind == "login":
        return (
            f"Stopped at a login wall{where} — the page says "
            f"'{evidence}'. Dot cannot sign in for you here. Take "
            "control in the browser and sign in yourself, then tell "
            "Dot to continue."
        )
    return f"Stopped at a wall{where} — Dot cannot get through it."
