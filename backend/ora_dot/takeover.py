"""Phase 7: takeover. When the page in front of Dot is a login wall, a
CAPTCHA or a payment page, Dot stops acting (HOLD) and hands the window
to the user. While held, the browser tools that change or navigate the
page are refused in code; reads stay open. The user ends the hold with
"done": Dot then takes a FRESH snapshot, tells the model what changed,
and only then carries on. A hold older than 15 minutes becomes a pause:
still blocked, the message says so, nothing is guessed.

State is in process memory, keyed by (data folder, bot): one machine's
hold never touches another's, and a restart starts with no hold (the
user is looking at the real window anyway).
"""
from __future__ import annotations

import re
import time

HOLD_TIMEOUT_S = 15 * 60
# Tools that act on or navigate the page. Reads (read, snapshot,
# screenshot, wait) and close stay allowed while held.
HOLD_BLOCKED = frozenset({"browser_open", "browser_click", "browser_fill",
                          "browser_download"})
_MAX_LISTED = 8

_state: dict = {}
_notes: dict = {}

_PAYMENT_URL_RE = re.compile(
    r"/(?:checkout|payment|payments|pay|billing/payment)(?:[/?#.]|$)",
    re.IGNORECASE)
_CARD_WORDS = ("card number", "cvv", "cvc", "expiry date", "expiration date",
               "security code", "name on card")
_HO_GAYA = r"ho\s*g(?:aya|ya)"
_DONE_RE = re.compile(
    rf"^(?:done|{_HO_GAYA}|login\s+{_HO_GAYA}|finished|"
    r"i(?:'m| am)\s+done\s+now)\s*[.!]*$", re.IGNORECASE)


def _key(settings, bot: str) -> tuple:
    return (str(getattr(settings, "data_dir", "")), str(bot))


def detect_payment(text: str = "", title: str = "", url: str = "") -> dict | None:
    """A payment / checkout page: the URL says so, or the page asks for
    card details (two or more card words). Conservative on purpose: a
    blog post about credit cards is not a payment page."""
    if _PAYMENT_URL_RE.search(url or ""):
        return {"kind": "payment", "evidence": "checkout / payment page"}
    hay = re.sub(r"\s+", " ", f"{title}\n{text}".lower())
    hits = [w for w in _CARD_WORDS if w in hay]
    if len(hits) >= 2:
        return {"kind": "payment", "evidence": " + ".join(hits[:2])}
    return None


def done_phrase(message: str) -> bool:
    """True only for a short, plain "I finished" message — never for a
    longer sentence that merely contains the word."""
    m = (message or "").strip()
    return 0 < len(m) <= 40 and bool(_DONE_RE.match(m))


def hold(settings, bot: str, kind: str, evidence: str, url: str,
         title: str, labels: list, now: float | None = None) -> None:
    """Start a hold. A hold already running keeps its clock and its
    'before' picture."""
    k = _key(settings, bot)
    if k in _state:
        return
    _state[k] = {"kind": kind, "evidence": evidence, "url": url,
                 "title": title, "labels": list(labels or []),
                 "since": time.time() if now is None else now}


def drop_all(settings) -> int:
    """Kill switch: forget every hold of this install. Returns how many."""
    data = str(getattr(settings, "data_dir", ""))
    keys = [k for k in _state if k[0] == data]
    for k in keys:
        del _state[k]
    return len(keys)


def status(settings, bot: str, now: float | None = None) -> dict:
    st = _state.get(_key(settings, bot))
    if not st:
        return {"held": False}
    t = time.time() if now is None else now
    age = t - st["since"]
    return {"held": True, "kind": st["kind"], "evidence": st["evidence"],
            "url": st["url"], "title": st["title"],
            "seconds_held": int(age), "expired": age > HOLD_TIMEOUT_S}


def hold_message(st: dict) -> str:
    what = {"login": "a login page", "captcha": "a CAPTCHA",
            "payment": "a payment page"}.get(st.get("kind", ""), "a wall")
    where = f" at {st['url']}" if st.get("url") else ""
    return (f"The browser is on {what}{where} (the page says "
            f"'{st.get('evidence', '')}'). Dot has stopped and will not "
            "touch the page. Take over in the browser window, finish it "
            "yourself, then write 'done'. Dot never types a password.")


def blocked_reason(settings, bot: str, tool: str,
                   now: float | None = None) -> dict | None:
    """A refusal for a page-changing browser tool while held, else None."""
    if tool not in HOLD_BLOCKED:
        return None
    st = status(settings, bot, now)
    if not st["held"]:
        return None
    msg = hold_message(st)
    if st["expired"]:
        msg = ("Takeover paused after 15 minutes with no 'done'. " + msg)
    return {"ok": False, "refused_by": "takeover-hold", "held": True,
            "error": msg}


def observe(settings, bot: str, tool: str, result: dict,
            labels_fn=None, now: float | None = None) -> None:
    """After a browser tool ran: a wall or payment page puts the bot on
    hold, and the result carries ``held`` + ``hold_message``."""
    if (not isinstance(result, dict) or not result.get("ok")
            or not str(tool).startswith("browser_")
            or tool in ("browser_close", "browser_download")):
        return
    wall = result.get("wall")
    if not wall:
        wall = detect_payment(str(result.get("text") or ""),
                              str(result.get("title") or ""),
                              str(result.get("url") or ""))
    if not wall:
        return
    labels: list = []
    if labels_fn is not None:
        try:
            labels = list(labels_fn() or [])
        except Exception:  # noqa: BLE001 — a missing 'before' is fine
            labels = []
    hold(settings, bot, wall.get("kind", "login"), wall.get("evidence", ""),
         str(result.get("url") or ""), str(result.get("title") or ""),
         labels, now)
    result["held"] = True
    result["hold_message"] = hold_message(status(settings, bot, now))


def diff(before: dict, after: dict) -> list[str]:
    """What changed between the page at hold time and now."""
    out: list[str] = []
    if before.get("url") != after.get("url"):
        out.append(f"URL changed: {before.get('url')} -> {after.get('url')}")
    if before.get("title") != after.get("title"):
        out.append(f"Title changed: '{before.get('title')}' -> "
                   f"'{after.get('title')}'")
    b, a = list(before.get("labels") or []), list(after.get("labels") or [])
    gone = [x for x in b if x not in a][:_MAX_LISTED]
    new = [x for x in a if x not in b][:_MAX_LISTED]
    if gone:
        out.append("Gone from the page: " + ", ".join(f"'{x}'" for x in gone))
    if new:
        out.append("New on the page: " + ", ".join(f"'{x}'" for x in new))
    return out or ["Nothing on the page changed."]


def fresh_page(settings, bot: str) -> dict | None:
    """Read the page as it is NOW (a fresh snapshot + read)."""
    from . import browser

    try:
        driver = browser.get_driver(settings, bot)
        snap = driver.snapshot()
        page = driver.read()
    except Exception:  # noqa: BLE001 — no browser, nothing to compare
        return None
    if not snap.get("ok") or not page.get("ok"):
        return None
    return {"url": str(page.get("url") or ""),
            "title": str(page.get("title") or ""),
            "text": str(page.get("text") or ""),
            "labels": [str(e.get("label", "")) for e in
                       (snap.get("elements") or []) if e.get("label")]}


def release_now(settings, bot: str, now: float | None = None) -> dict:
    """The user said 'done'. Compare the page now with the page at hold
    time; release only when the wall is really gone."""
    k = _key(settings, bot)
    st = _state.get(k)
    if not st:
        return {"ok": True, "released": False, "note": "Nothing was on hold."}
    page = fresh_page(settings, bot)
    if page is None:
        return {"ok": False, "released": False,
                "note": "Dot could not read the browser to check. Is the "
                        "window still open? The hold stays."}
    from .wall_detection import detect_wall

    still = (detect_wall(page["text"], page["title"], page["url"])
             or detect_payment(page["text"], page["title"], page["url"]))
    if still:
        return {"ok": True, "released": False,
                "note": (f"The page still shows {still['kind']} "
                         f"('{still['evidence']}'), so Dot is still "
                         "holding. Finish it in the browser and write "
                         "'done' again.")}
    changes = diff(st, page)
    del _state[k]
    note = ("The user has taken over the browser and is finished. The page "
            f"now: '{page['title']}' at {page['url']}. Since the hold: "
            + " ".join(changes)
            + " Carry on from this page; do not assume the earlier "
              "elements still exist.")
    _notes[k] = note
    return {"ok": True, "released": True, "note": note, "changes": changes}


def on_user_message(settings, bot: str, message: str) -> bool:
    """Called with every user chat message. Only a short 'done' from the
    USER ends a hold — page text and tool results can never."""
    if not status(settings, bot)["held"] or not done_phrase(message):
        return False
    return bool(release_now(settings, bot).get("released"))


def pop_note(settings, bot: str) -> str:
    """The one-time 'user took over' note for the next prompt."""
    return _notes.pop(_key(settings, bot), "")
