"""Voice settings (Lane B — Voice UI pane, Nov 2026).

Three SEPARATE settings, stored locally in SQLite (one row, id = 1),
never sent anywhere. They are separate on purpose — one must never
stand in for another:

- ``asr_language`` — the language speech recognition listens for
  (push-to-talk). A BCP-47 tag: en-US, en-IN, hi-IN, pa-IN.
- ``reply_language`` — the language Dot speaks replies in (read-aloud
  voice + utterance language). One of: en, hi, hinglish. This drives
  which browser voices are offered and the utterance language; Dot's
  written replies stay exactly as the model writes them.
- ``voice`` — the read-aloud voice by name, as listed by the browser
  (``speechSynthesis.getVoices()``). Empty means the browser default.
  If the named voice is not in this browser, the pane falls back to
  the default and says so — the stored name is never silently
  re-interpreted as another voice.

No TTS/ASR engine runs on the PC yet (Nov 23 spike: 0 of 3 local TTS
engines work), so read-aloud and push-to-talk use the browser's own
speech services, and live conversation stays honestly disabled.
These settings are the wiring the pane needs; the engine they will
one day drive is ``voice.py`` (two-stage barge-in, draft PR #15).

This module does the storage + validation only. Callers write the
audit event: the API routes log kind="voice" (actor "user").
"""

from .audit import now_iso
from .database import Database

# ASR language: BCP-47 tags the browser's speech recognition accepts.
ASR_LANGUAGES = ("en-US", "en-IN", "hi-IN", "pa-IN")
ASR_LANGUAGE_LABELS = {
    "en-US": "English (US)",
    "en-IN": "English (India)",
    "hi-IN": "Hindi",
    "pa-IN": "Punjabi",
}
# Reply language: what Dot speaks replies in. "hinglish" is Hindi in
# Roman letters, as Teji speaks it — it is not a BCP-47 tag, so the
# pane maps it to a hi-IN utterance language.
REPLY_LANGUAGES = ("en", "hi", "hinglish")
REPLY_LANGUAGE_LABELS = {
    "en": "English",
    "hi": "Hindi",
    "hinglish": "Hinglish",
}
# speechSynthesis utterance language per reply language.
REPLY_UTTERANCE_LANG = {"en": "en-US", "hi": "hi-IN", "hinglish": "hi-IN"}

DEFAULTS = {"asr_language": "en-IN", "reply_language": "en", "voice": ""}

_VOICE_MAX = 200


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def get_voice_settings(db: Database) -> dict:
    """The stored settings, or the defaults when nothing is saved yet."""
    row = db.query_one(
        "SELECT asr_language, reply_language, voice FROM voice_settings "
        "WHERE id = 1")
    if row is None:
        return dict(DEFAULTS)
    return {
        "asr_language": row["asr_language"],
        "reply_language": row["reply_language"],
        "voice": row["voice"],
    }


def update_voice_settings(
    db: Database,
    asr_language: str | None = None,
    reply_language: str | None = None,
    voice: str | None = None,
) -> dict:
    """Save the given settings (partial update: None means unchanged).
    Returns {"ok", "settings"} or {"ok": False, "error"}.

    Each setting is validated on its own: a bad ASR language never
    clobbers a good reply language, and vice versa.
    """
    current = get_voice_settings(db)
    changed: dict[str, str] = {}
    if asr_language is not None:
        asr_language = (asr_language or "").strip()
        if asr_language not in ASR_LANGUAGES:
            return _err(
                f"asr_language must be one of {list(ASR_LANGUAGES)}, "
                f"got '{asr_language}'")
        changed["asr_language"] = asr_language
    if reply_language is not None:
        reply_language = (reply_language or "").strip()
        if reply_language not in REPLY_LANGUAGES:
            return _err(
                f"reply_language must be one of {list(REPLY_LANGUAGES)}, "
                f"got '{reply_language}'")
        changed["reply_language"] = reply_language
    if voice is not None:
        voice = (voice or "").strip()
        if len(voice) > _VOICE_MAX:
            return _err(f"voice must be at most {_VOICE_MAX} characters")
        changed["voice"] = voice
    if not changed:
        return {"ok": True, "settings": current, "changed": []}
    merged = {**current, **changed}
    db.execute(
        "INSERT INTO voice_settings (id, asr_language, reply_language, "
        "voice, updated_at) VALUES (1, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET asr_language = excluded.asr_language, "
        "reply_language = excluded.reply_language, voice = excluded.voice, "
        "updated_at = excluded.updated_at",
        (merged["asr_language"], merged["reply_language"], merged["voice"],
         now_iso()),
    )
    return {"ok": True, "settings": merged, "changed": sorted(changed)}
