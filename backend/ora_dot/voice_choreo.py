"""V6 — gaps choreography (Teji GO 2026-12-18 15:56, VOICE+VISION
pack v1.2, V6 lane).

Insaan jaisi baat-cheet ke GAP rules — woh chhoti timing cheezein jo
voice ko robot se insaan banati hain. Pure state machine hai: clock
bahar se aata hai (``t_ms`` har call par), koi I/O nahi, koi download
nahi, koi model nahi. ``LiveVoiceSession`` isko chalata hai aur iske
events (``type="voice_choreo"``) frontend tak jaate hain.

Rules (pack v1.2, ek-ek karke):

1. **Backchannel max-1** — user lambi baat kare to Dot ek baar
   "hmm / haan" bol sakta hai, ek utterance mein dusri baar kabhi
   nahi. Chhoti baat par bilkul nahi.
2. **Thinking filler >3s milestone** — soch 3 second se lambi ho to
   filler milestone ("ek second, dekh raha hu") jaata hai, aur phir
   har ~2.5s par, taaki dead-air kabhi 3s cross na kare.
3. **Adaptive endpointing** — user ke rukne ka wait uski baat par
   depend karta hai: chhota pura command = tez (500-800ms), adhura
   jumla ("...aur", "...toh") = lamba wait, lambi baat = zyada saans.
   Hamesha 500-2200ms ke andar bounded.
4. **Repair** — "nahi nahi, matlab..." self-correction pakdo (purani
   baat supersede), khali/garbled transcript par guess mat karo,
   dobara poochho.
5. **Follow-up ~5s window** — Dot bol chuke to 5 second tak user bina
   wake-word ke follow-up bol sakta hai; window band ho to normal.
6. **Presence pause/resume interface** — user chala gaya / wapas aaya:
   pause par mic events ruk jaate hain, resume par wahi state wapas.
   Dono idempotent hain.
7. **Barge: speech-stop != action-cancel** — beech mein tokne se sirf
   BOLNA rukta hai, chal raha KAAM nahi. Kaam sirf tab rukta hai jab
   user saaf bole "band karo / cancel".
8. **Turn-yield** — floor saaf taur par user ko diya jaata hai
   (barge par, aur sawaal poochhne ke baad).
9. **Human rhythm pauses 300-800ms** — jumlon ke beech insaan jaisi
   saans; **dead-air >3s banned** — filler hamesha breach se pehle.

Honest limit: ye timing rules hain, awaaz nahi. Backchannel/filler
ka asal audio TTS lane se aayega; yahan event + text tay hota hai,
taaki galat time par kabhi na bole.
"""

from __future__ import annotations

import re

__all__ = [
    "BACKCHANNEL_AFTER_MS",
    "DEAD_AIR_MAX_MS",
    "ENDPOINT_MAX_MS",
    "ENDPOINT_MIN_MS",
    "FILLER_DUE_MS",
    "FOLLOWUP_WINDOW_MS",
    "THINKING_FILLER_MS",
    "VoiceChoreographer",
    "classify_repair",
    "dead_air_breach",
    "endpoint_silence_ms",
    "filler_due",
    "is_explicit_cancel",
    "rhythm_plan",
]

# --- timing constants (pack v1.2 numbers, ek jagah) -------------------------
BACKCHANNEL_AFTER_MS = 1400.0     # itni lambi user-baat par ek "hmm"
THINKING_FILLER_MS = 3000.0       # >3s soch = filler milestone
FILLER_REPEAT_MS = 2500.0         # phir har 2.5s (dead-air < 3s rahe)
FILLER_DUE_MS = 2500.0            # filler breach se pehle due
DEAD_AIR_MAX_MS = 3000.0          # isse zyada khamoshi BANNED
FOLLOWUP_WINDOW_MS = 5000.0       # ~5s follow-up window
ENDPOINT_MIN_MS = 500
ENDPOINT_MAX_MS = 2200
RHYTHM_MIN_MS = 300
RHYTHM_MAX_MS = 800

_BACKCHANNELS = ("hmm", "haan")
_FILLERS = (
    "ek second, dekh raha hu",
    "bas ho raha hai",
    "thoda sa time aur",
    "lagbhag ho gaya",
)

# Adhura jumla: in shabdon par khatm ho to user abhi bol raha hai.
_INCOMPLETE_TAILS = frozenset({
    "aur", "toh", "to", "phir", "lekin", "kyunki", "kyuki", "matlab",
    "and", "but", "because", "so", "then", "or", "ya", "agar",
})
_REPAIR_CUES = (
    "nahi nahi", "nahin nahin", "matlab", "i mean", "sorry",
    "galat bol", "galat kaha", "mera matlab", "actually nahi",
)
_CANCEL_CUES = (
    "band karo", "band kar do", "cancel", "rok do kaam",
    "kaam roko", "stop the task", "stop karo kaam", "abort",
)


def _event(kind: str, t_ms: float, detail: str = "",
           milestone: bool = False) -> dict:
    return {"type": "voice_choreo", "kind": kind, "t_ms": float(t_ms),
            "detail": detail, "milestone": milestone}


# --- adaptive endpointing -----------------------------------------------------

def endpoint_silence_ms(*, speech_ms: float, partial: str = "") -> int:
    """User ruk gaya — kitni khamoshi ke baad baat khatm maanein?

    Chhota pura command tez turn leta hai; adhura jumla (trailing
    "aur/toh/and...") aur lambi baat ko zyada saans milti hai, warna
    Dot beech mein kaat deta hai — sabse buri robot-harkat. Sawaal par
    bhi tez, kyunki user jawab ka wait kar raha hai.
    """
    text = (partial or "").strip().lower()
    words = re.findall(r"[a-z\u0900-\u097f]+", text)
    if words and words[-1] in _INCOMPLETE_TAILS:
        return 1900
    if text.endswith(","):
        return 1600
    if speech_ms >= 8000:
        base = 1400          # lambi baat, saans lene do
    elif speech_ms >= 3000:
        base = 1100
    else:
        base = 700           # chhota command, tez jawab
    if text.endswith("?"):
        base = min(base, 650)
    if text.endswith((".", "!")):
        base = min(base, 800)
    return max(ENDPOINT_MIN_MS, min(ENDPOINT_MAX_MS, base))


# --- repair / cancel classification -------------------------------------------

def classify_repair(transcript: str) -> dict | None:
    """Repair hai ya nahi. Khali/garbled = guess mat karo, poochho.
    Self-correction = purani baat supersede, nayi wali chalegi."""
    text = (transcript or "").strip().lower()
    if len(re.sub(r"[^a-z\u0900-\u097f0-9]", "", text)) < 2:
        return {"kind": "garbled",
                "prompt": "Samajh nahi aaya — ek baar dobara bologe?"}
    if any(cue in text for cue in _REPAIR_CUES):
        return {"kind": "self_correction",
                "prompt": "Theek hai, nayi wali baat pakad li."}
    return None


def is_explicit_cancel(transcript: str) -> bool:
    """Kaam rokne ka saaf order. "Ruko" akela speech rokta hai,
    kaam nahi — yehi V6 ka barge rule hai."""
    text = (transcript or "").lower()
    return any(cue in text for cue in _CANCEL_CUES)


# --- human rhythm / dead-air ----------------------------------------------------

def rhythm_plan(text: str) -> list[dict]:
    """Reply ko jumlon mein todo, har jumle ke baad 300-800ms saans.
    Sawaal ke baad zyada rukna (user ko sochne do), comma par kam.
    Aakhri jumle ke baad pause 0 — wahan turn-yield hota hai."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", text or "")
             if p.strip()]
    plan = []
    for i, part in enumerate(parts):
        if i == len(parts) - 1:
            pause = 0
        elif part.endswith("?"):
            pause = 650
        elif part.endswith(("…", "...")):
            pause = 800
        elif part.endswith("!"):
            pause = 500
        else:
            pause = 450
        # Jumle ke andar comma = chhoti saans ka ishara, total bounded.
        if pause and "," in part:
            pause = max(RHYTHM_MIN_MS, pause - 100)
        if pause:
            pause = max(RHYTHM_MIN_MS, min(RHYTHM_MAX_MS, pause))
        plan.append({"text": part, "pause_after_ms": pause})
    return plan


def dead_air_breach(*, last_audio_ms: float, now_ms: float) -> bool:
    """3s se zyada khamoshi = banned. Ye check breach batata hai;
    filler isse pehle jaana chahiye (filler_due)."""
    return (now_ms - last_audio_ms) > DEAD_AIR_MAX_MS


def filler_due(*, last_audio_ms: float, now_ms: float) -> bool:
    return (now_ms - last_audio_ms) >= FILLER_DUE_MS


# --- the choreographer ------------------------------------------------------------

class VoiceChoreographer:
    """Ek live conversation ki timing state. Har method events ki
    list deta hai (khaali bhi ho sakti hai); caller unhe frontend /
    TTS tak bhejta hai. Presence pause par tick/speech events dab
    jaate hain — user hi nahi hai to choreography kis ke liye."""

    def __init__(self) -> None:
        self.floor = "dot"               # "user" | "dot"
        self.action_running = False
        self.presence_paused = False
        self._presence_reason = ""
        self._user_speech_start: float | None = None
        self._backchannel_done = False
        self._thinking_start: float | None = None
        self._last_filler_at: float | None = None
        self._filler_idx = 0
        self._followup_until: float | None = None
        self._dot_speaking = False

    def status(self) -> dict:
        return {
            "floor": self.floor,
            "action_running": self.action_running,
            "presence_paused": self.presence_paused,
            "followup_open": self._followup_until is not None,
            "backchannel_done": self._backchannel_done,
        }

    # -- user speech -----------------------------------------------------

    def user_speech_started(self, t_ms: float) -> list[dict]:
        if self.presence_paused:
            return []
        events = []
        if self._followup_until is not None:
            if t_ms <= self._followup_until:
                events.append(_event("followup_taken", t_ms,
                                     "follow-up window ke andar"))
            self._followup_until = None
        self.floor = "user"
        self._user_speech_start = float(t_ms)
        self._backchannel_done = False
        return events

    def user_utterance_end(self, t_ms: float) -> list[dict]:
        self._user_speech_start = None
        self._backchannel_done = False
        return []

    def user_utterance(self, t_ms: float, text: str) -> list[dict]:
        """Pura transcript aa gaya: repair + explicit-cancel check.
        Barge ke baad yahi decide karta hai kaam rukega ya chalega."""
        if self.presence_paused:
            return []
        events = []
        repair = classify_repair(text)
        if repair is not None:
            events.append(_event("repair", t_ms, repair["prompt"]))
            events[-1]["repair_kind"] = repair["kind"]
        if self.action_running and is_explicit_cancel(text):
            self.action_running = False
            events.append(_event("action_cancelled", t_ms,
                                 "user ne saaf cancel bola"))
        return events

    # -- thinking ----------------------------------------------------------

    def thinking_started(self, t_ms: float) -> list[dict]:
        self._thinking_start = float(t_ms)
        self._last_filler_at = None
        return []

    def thinking_done(self, t_ms: float) -> list[dict]:
        self._thinking_start = None
        self._last_filler_at = None
        return []

    # -- Dot speaking / barge / yield ---------------------------------------

    def dot_speaking_started(self, t_ms: float,
                             action_running: bool = False) -> list[dict]:
        self._dot_speaking = True
        self.floor = "dot"
        if action_running:
            self.action_running = True
        self._followup_until = None
        return []

    def dot_finished_speaking(self, t_ms: float,
                              asked_question: bool = False) -> list[dict]:
        self._dot_speaking = False
        events = []
        if asked_question:
            self.floor = "user"
            events.append(_event("turn_yield", t_ms,
                                 "sawaal poochha, floor user ka"))
        self._followup_until = float(t_ms) + FOLLOWUP_WINDOW_MS
        events.append(_event("followup_open", t_ms,
                             f"{int(FOLLOWUP_WINDOW_MS)}ms window"))
        return events

    def barge_in(self, t_ms: float) -> list[dict]:
        """User ne beech mein toka: BOLNA band, floor user ko.
        Chal raha kaam CHALTA rehta hai — cancel sirf explicit
        "band karo/cancel" par (user_utterance)."""
        self._dot_speaking = False
        self.floor = "user"
        return [
            _event("speech_stopped", t_ms,
                   "barge: speech ruki, action nahi"),
            _event("turn_yield", t_ms, "floor user ka"),
        ]

    def action_done(self, t_ms: float) -> list[dict]:
        self.action_running = False
        return []

    # -- presence -------------------------------------------------------------

    def presence_pause(self, t_ms: float, reason: str = "") -> list[dict]:
        if self.presence_paused:
            return []
        self.presence_paused = True
        self._presence_reason = reason
        return [_event("presence_paused", t_ms, reason or "user gaya")]

    def presence_resume(self, t_ms: float) -> list[dict]:
        if not self.presence_paused:
            return []
        self.presence_paused = False
        self._presence_reason = ""
        # Wapas aane par purani timing stale hai — saaf shuruaat,
        # warna resume hote hi filler/backchannel phat padega.
        self._user_speech_start = None
        self._thinking_start = None
        self._followup_until = None
        return [_event("presence_resumed", t_ms, "user wapas")]

    # -- clock ------------------------------------------------------------------

    def tick(self, t_ms: float) -> list[dict]:
        """Time-based rules. Caller har ~250ms par bulata hai (ya mic
        frame par). Presence pause par kuch nahi hota."""
        if self.presence_paused:
            return []
        events = []
        # Backchannel: lambi user-baat, max ek baar.
        if (self._user_speech_start is not None
                and not self._backchannel_done
                and t_ms - self._user_speech_start >= BACKCHANNEL_AFTER_MS):
            self._backchannel_done = True
            events.append(_event(
                "backchannel", t_ms,
                _BACKCHANNELS[0] if self.floor == "user" else "haan"))
        # Thinking filler: >3s par pehla, phir har 2.5s (dead-air ban).
        if self._thinking_start is not None:
            due_at = (self._thinking_start + THINKING_FILLER_MS
                      if self._last_filler_at is None
                      else self._last_filler_at + FILLER_REPEAT_MS)
            if t_ms >= due_at:
                self._last_filler_at = float(t_ms)
                text = _FILLERS[self._filler_idx % len(_FILLERS)]
                self._filler_idx += 1
                events.append(_event("thinking_filler", t_ms, text,
                                     milestone=True))
        # Follow-up window band.
        if (self._followup_until is not None
                and t_ms > self._followup_until):
            self._followup_until = None
            events.append(_event("followup_expired", t_ms,
                                 "window band, wake-word lagega"))
        return events
