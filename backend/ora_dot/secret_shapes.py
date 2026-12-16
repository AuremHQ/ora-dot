"""Session cookies and key=value secrets in text (AR-3).

One place for the patterns, used by the tool-result masker (guard.py)
and the audit log (audit.py). Masked forms: [REDACTED:cookie] for a
Set-Cookie / Cookie header, [REDACTED:secret] for password=, token=,
session=... pairs and JSON fields. Ordinary words (session, cookie
policy, tokens) are left alone: only a header line, a name=value pair or
a quoted JSON field is matched."""

import re

COOKIE_MASK = "[REDACTED:cookie]"
SECRET_MASK = "[REDACTED:secret]"

# A header line. Stops at a real newline, a CR, or an escaped \r / \n (the
# same text after json.dumps).
_COOKIE_HEADER = re.compile(
    r"(?i)(\b(?:set-)?cookie[ \t]*:[ \t]*)"
    r"([\w.-]+=[^\s;\\\"']*(?:;[ \t]*[^\s;\\\"']+)*)")
_BASIC_AUTH = re.compile(
    r"(?i)(\bauthorization[ \t]*:[ \t]*(?:basic|digest)[ \t]+)"
    r"[^\s\\\"']+")
_NAMES = (r"password|passwd|pwd|secret|session(?:[_-]?id)?|sid|jsessionid"
          r"|phpsessid|(?:access|refresh|auth|api|csrf|id)?[_-]?token"
          r"|api[_-]?key")
_KEY_VALUE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])((?:" + _NAMES + r")=)([^\s&;\"',\\]{4,})")
_JSON_FIELD = re.compile(
    r"(?i)(\\?\"(?:" + _NAMES + r"|cookie)\\?\"\s*:\s*\\?\")"
    r"([^\"\\]+)(\\?\")")


def mask(text: str, pairs: bool = True) -> str:
    """``text`` with cookie headers and key=value secrets masked.

    ``pairs=False`` keeps name=value pairs and JSON fields as they are
    (header-shaped secrets are still masked): used for the text of a
    file the user asked to read, which is the content they asked for."""
    if not text:
        return text
    text = _COOKIE_HEADER.sub(lambda m: m.group(1) + COOKIE_MASK, text)
    text = _BASIC_AUTH.sub(lambda m: m.group(1) + SECRET_MASK, text)
    if not pairs:
        return text
    text = _JSON_FIELD.sub(
        lambda m: m.group(1) + SECRET_MASK + m.group(3), text)
    return _KEY_VALUE.sub(lambda m: m.group(1) + SECRET_MASK, text)
