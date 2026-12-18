"""STT quality layer (VOICE V3, Teji 2026-12-18 15:56, pack v1.2).

On top of 1.3b auto-detect (local_voice): richer vocab bias
(names / projects / Hinglish command words, caller extra vocab),
a confidence verdict where a low-confidence guess is BANNED
(repair = "say it again", never feed the guess to the agent),
weak-voice level measure + bounded normalize for the backend
PTT path, and the 50-line Hinglish WER/intent fixture harness
with an NC-on/NC-off interface for the G7 real-voice run.

Honesty rules: no model download here (upgrade list only, Teji
GO required), no audio is recorded or stored, and every harness
number without real recorded audio is labelled ``synthetic``.
Real-voice WER is G7, later, by Teji's decision.
"""

from __future__ import annotations

import math
import re
import struct

__all__ = [
    "HINGLISH_VOCAB",
    "MAX_BIAS_TERMS",
    "MODEL_UPGRADES",
    "NAME_VOCAB",
    "PROJECT_VOCAB",
    "REPAIR_PROMPT",
    "build_bias",
    "confidence_verdict",
    "intent_of",
    "is_weak_voice",
    "measure_level_dbfs",
    "normalize_text",
    "normalize_weak_pcm",
    "run_fixture",
    "score_hypotheses",
    "word_error_rate",
]

REPAIR_PROMPT = ("I could not tell which language that was "
                 "clearly — please say it again.")

# --- vocab bias -----------------------------------------------------
# Names/projects first: these are the words STT guesses wrong from
# sound alone. Hinglish command words follow, per detected
# language where that helps.
NAME_VOCAB = ("Tejinder", "Teji", "Gurnaman", "Brampton")
PROJECT_VOCAB = ("Aurem", "ORA", "Dot", "Ora Dot", "Aurem Loop",
                 "Aurem Deploy", "Sentinel", "Jarvis", "Proofchain",
                 "wsp-kit", "SPG")
HINGLISH_VOCAB = ("karo", "batao", "bhejo", "kholo", "band karo",
                  "chalu karo", "ruko", "theek hai", "kaam", "kal",
                  "aaj", "abhi", "phir", "wala", "wali", "please")
_LANG_WORDS = {
    "hi": HINGLISH_VOCAB,
    "pa": ("karo", "dasso", "bhejo", "kholo", "band karo",
           "chalu karo", "ruko", "theek hai", "kam", "kal",
           "ajj", "hun", "phir", "wala", "wali"),
    "en": ("open", "close", "report", "meeting", "timer",
           "reminder", "message", "search", "status"),
}
MAX_BIAS_TERMS = 64


def build_bias(language: str | None = None,
               extra_vocab=()) -> dict:
    """Bias terms for one utterance: caller extra vocab (project /
    user names the caller knows) first, then names, projects and
    Hinglish/command words. Deduped case-insensitively, capped so
    the prompt stays a bias, not a script. Returns the
    initial_prompt text plus a hotwords string (faster-whisper
    supports both; whisper.cpp takes the prompt)."""
    ordered = (list(extra_vocab or ()) + list(NAME_VOCAB)
               + list(PROJECT_VOCAB)
               + list(_LANG_WORDS.get(language or "", HINGLISH_VOCAB)))
    terms, seen = [], set()
    for raw in ordered:
        term = " ".join(str(raw).split())
        key = term.lower()
        if not term or key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= MAX_BIAS_TERMS:
            break
    joined = ", ".join(terms)
    return {"terms": terms,
            "prompt": f"Names and words that may be spoken: {joined}.",
            "hotwords": joined}


# --- confidence repair: guess banned --------------------------------
# Thresholds: avg_logprob below -1.0 is a weak transcript whatever
# the language detector said (the #365 gap); no_speech_prob above
# 0.6 means the segment is probably not speech; compression_ratio
# above 2.4 is whisper's own hallucination-loop signal. A shaky
# detect (<0.35) with a mediocre transcript (<-0.7) also repairs.
REPAIR_LOGPROB = -1.0
REPAIR_NO_SPEECH = 0.6
REPAIR_COMPRESSION = 2.4
REPAIR_DETECT = 0.35
REPAIR_DETECT_LOGPROB = -0.7


def confidence_verdict(detect_prob, avg_logprob, *,
                       no_speech_prob=None, compression_ratio=None,
                       text="") -> dict:
    """Accept or repair one segment. Repair always carries the
    plain "say it again" prompt and a machine reason; the caller
    must drop the text, never feed a guess to the agent."""
    reason = ""
    if not (text or "").strip():
        reason = "empty_transcript"
    elif avg_logprob is not None and avg_logprob < REPAIR_LOGPROB:
        reason = "low_logprob"
    elif (no_speech_prob is not None
          and no_speech_prob > REPAIR_NO_SPEECH):
        reason = "no_speech"
    elif (compression_ratio is not None
          and compression_ratio > REPAIR_COMPRESSION):
        reason = "compression_loop"
    elif (detect_prob is not None and detect_prob < REPAIR_DETECT
          and avg_logprob is not None
          and avg_logprob < REPAIR_DETECT_LOGPROB):
        reason = "low_detect_and_logprob"
    repair = bool(reason)
    return {"accept": not repair, "repair_needed": repair,
            "reason": reason,
            "repair_prompt": REPAIR_PROMPT if repair else ""}


# --- weak voice -------------------------------------------------------
# V0 fixed the browser capture chain; the backend PTT path still
# handed whisper whatever level arrived. Weak speech (RMS below
# -35 dBFS) is lifted toward -20 dBFS, gain capped at +24 dB and
# peak ceiling -1 dBFS. Silence is never amplified (it would
# become a false VAD/STT trigger) and loud audio is untouched.
WEAK_RMS_DBFS = -35.0
SILENCE_RMS_DBFS = -50.0
TARGET_RMS_DBFS = -20.0
MAX_GAIN_DB = 24.0
PEAK_CEILING_DBFS = -1.0


def _samples(pcm: bytes):
    usable = pcm[:len(pcm) - (len(pcm) % 2)]
    if not usable:
        return []
    return struct.unpack(f"<{len(usable) // 2}h", usable)


def measure_level_dbfs(pcm: bytes) -> dict:
    samples = _samples(pcm)
    if not samples:
        return {"rms_dbfs": -120.0, "peak_dbfs": -120.0}
    rms = (sum(v * v for v in samples) / len(samples)) ** 0.5
    peak = max(abs(v) for v in samples)
    return {
        "rms_dbfs": 20 * math.log10(rms / 32768.0) if rms else -120.0,
        "peak_dbfs": (20 * math.log10(peak / 32768.0)
                      if peak else -120.0),
    }


def is_weak_voice(pcm: bytes) -> bool:
    rms = measure_level_dbfs(pcm)["rms_dbfs"]
    return SILENCE_RMS_DBFS < rms < WEAK_RMS_DBFS


def normalize_weak_pcm(pcm: bytes):
    """(pcm, info). Only weak-but-real speech is lifted."""
    before = measure_level_dbfs(pcm)
    info = {"applied": False, "gain_db": 0.0,
            "rms_dbfs_before": round(before["rms_dbfs"], 2),
            "rms_dbfs_after": round(before["rms_dbfs"], 2),
            "peak_dbfs_after": round(before["peak_dbfs"], 2)}
    if not is_weak_voice(pcm):
        return pcm, info
    gain_db = min(TARGET_RMS_DBFS - before["rms_dbfs"], MAX_GAIN_DB)
    # Peak ceiling wins over the RMS target.
    gain_db = min(gain_db, PEAK_CEILING_DBFS - before["peak_dbfs"])
    if gain_db <= 0:
        return pcm, info
    factor = 10 ** (gain_db / 20.0)
    out = struct.pack(
        f"<{len(_samples(pcm))}h",
        *[max(-32768, min(32767, round(v * factor)))
          for v in _samples(pcm)])
    after = measure_level_dbfs(out)
    info.update({"applied": True, "gain_db": round(gain_db, 2),
                 "rms_dbfs_after": round(after["rms_dbfs"], 2),
                 "peak_dbfs_after": round(after["peak_dbfs"], 2)})
    return out, info


# --- WER / intent harness ---------------------------------------------

def normalize_text(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def word_error_rate(reference: str, hypothesis: str) -> float:
    """Word Levenshtein / reference words. Empty reference: 0.0
    only when the hypothesis is empty too, else 1.0."""
    ref, hyp = normalize_text(reference), normalize_text(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rword in enumerate(ref, 1):
        cur = [i]
        for j, hword in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (rword != hword)))
        prev = cur
    return prev[-1] / len(ref)


# Keyword intent, Hinglish + English. Order matters: specific
# nouns (timer/weather/reminder) before generic verbs, status
# before message so "status batao" is not a message, stop before
# close so "ruko, band karo" is a stop.
_INTENT_RULES = (
    ("timer", ("timer",)),
    ("weather", ("weather", "mausam", "baarish", "thand")),
    ("reminder", ("reminder", "yaad dilao", "yaad karvao")),
    ("status", ("status", "check karo", "dikhao", "chal raha",
                "kitni bachi")),
    ("stop", ("ruko", "ruk jao", "ruk jave", "stop", "rok do",
              "mat bolo")),
    ("message", ("message", "bhejo", "bhej do", "bolo", "batao")),
    ("search", ("search", "dhundo", "dhundho")),
    ("close", ("band karo", "band kar do", "close")),
    ("open", ("kholo", "open", "chalu karo")),
)


def intent_of(text: str) -> str:
    low = " " + " ".join(normalize_text(text)) + " "
    for intent, needles in _INTENT_RULES:
        if any(f" {n} " in low or f" {n}" in low for n in needles):
            return intent
    return "other"


def _score_rows(rows) -> dict:
    """rows: [(line, hypothesis_dict)]."""
    if not rows:
        return {"n": 0, "wer": None, "intent_accuracy": None,
                "language_accuracy": None}
    wers, intents, langs = [], [], []
    for line, hyp in rows:
        text = hyp.get("text", "")
        wers.append(word_error_rate(line["text"], text))
        intents.append(intent_of(text) == line.get("intent"))
        if hyp.get("language"):
            langs.append(hyp["language"] in ("hi", "en", "hi-en"))
    return {"n": len(rows),
            "wer": round(sum(wers) / len(wers), 4),
            "intent_accuracy": round(
                sum(intents) / len(intents), 4),
            "language_accuracy": (round(sum(langs) / len(langs), 4)
                                  if langs else None)}


def score_hypotheses(lines, hypotheses: dict) -> dict:
    """Score {line_id: {text, language, condition}} against the
    corpus. Numbers are synthetic unless every line carries a
    real ``audio_ref`` (G7 recording) — labelled, never implied."""
    rows, by_condition = [], {}
    for line in lines:
        hyp = hypotheses.get(line["id"])
        if hyp is None:
            continue
        rows.append((line, hyp))
        by_condition.setdefault(
            hyp.get("condition", "clean"), []).append((line, hyp))
    synthetic = not all(line.get("audio_ref") for line in lines)
    return {**_score_rows(rows),
            "by_condition": {k: _score_rows(v)
                             for k, v in sorted(by_condition.items())},
            "synthetic": synthetic,
            "note": ("Synthetic hypotheses — real-voice WER is G7, "
                     "later." if synthetic else
                     "Scored on recorded audio (G7).")}


def run_fixture(lines, transcribe_fn, *,
                conditions=("clean", "weak", "nc_on", "nc_off")):
    """NC-on/NC-off fixture interface for the G7 run.

    ``transcribe_fn(line, condition) -> {"text", "language"}`` is
    injected by the caller: on the PC it plays/records the line
    under that condition (noise-cancelling on/off, weak voice,
    clean) and runs the real STT; in tests it is a fake. This
    module never records, downloads or stores audio. Until lines
    carry ``audio_ref``, results are labelled synthetic."""
    hypotheses = {}
    for condition in conditions:
        for line in lines:
            hyp = dict(transcribe_fn(line, condition))
            hyp["condition"] = condition
            hypotheses[(condition, line["id"])] = hyp
    by_condition = {}
    for condition in conditions:
        rows = [(line, hypotheses[(condition, line["id"])])
                for line in lines]
        by_condition[condition] = _score_rows(rows)
    synthetic = not all(line.get("audio_ref") for line in lines)
    return {"by_condition": by_condition,
            "conditions": list(conditions),
            "synthetic": synthetic,
            "note": ("Synthetic run — real NC-on/NC-off WER needs "
                     "Teji's voice at G7." if synthetic else
                     "Scored on recorded audio (G7).")}


# --- model upgrade list: NO download without Teji GO ------------------
# Sizes are approximate faster-whisper (CTranslate2) weight sizes,
# checked 2026-12-18; verify exact bytes at download time. Whisper
# weights and faster-whisper are MIT. Current engine stays
# ``small`` until Teji gives the GO for a download.
MODEL_UPGRADES = (
    {"model": "medium", "approx_download_gb": 1.5,
     "license": "MIT", "downloaded": False, "needs_teji_go": True,
     "note": "769M params; better Hinglish than small, slower."},
    {"model": "large-v3-turbo", "approx_download_gb": 1.6,
     "license": "MIT", "downloaded": False, "needs_teji_go": True,
     "note": "809M params; near-large quality, much faster."},
    {"model": "large-v3", "approx_download_gb": 3.1,
     "license": "MIT", "downloaded": False, "needs_teji_go": True,
     "note": "1550M params; best accuracy, heaviest/slowest."},
)
