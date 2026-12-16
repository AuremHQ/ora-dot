"""Teji 2026-12-16: Dot ek hi line baar-baar dohrata raha (model
degeneration loop) aur self-healing ne nahi pakda — gap detection
sirf ability-missing dekhta tha, reply quality ka koi check nahi tha.

Ye test usi asli conversation par hai: sentence 40+ baar repeat.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.reply_quality import apply_reply_quality, detect_repetition

LOOP_SENTENCE = ("Aapko kuch bhi sochne ya karna ho, mere liye zaroori "
                 "nahi hai.")
TEJI_REPLY = "Understood. 😊 " + (LOOP_SENTENCE + " ") * 40


def test_detects_teji_loop():
    info = detect_repetition(TEJI_REPLY)
    assert info is not None
    assert info["count"] >= 10


def test_clean_reply_keeps_sentence_once():
    clean, info = apply_reply_quality(TEJI_REPLY)
    assert info is not None
    assert clean.count(LOOP_SENTENCE) == 1
    assert len(clean) < len(TEJI_REPLY) // 4
    assert "Understood" in clean


def test_normal_reply_untouched():
    reply = ("Samajh gaya Teji. Pareshaani apne aap se hai to pehle "
             "saans lo, phir batao kya chal raha hai dimag me. "
             "Main yahin hu, sun raha hu.")
    clean, info = apply_reply_quality(reply)
    assert info is None
    assert clean == reply


def test_legit_repeat_twice_untouched():
    reply = "Theek hai. Theek hai, kal karte hain."
    clean, info = apply_reply_quality(reply)
    assert info is None
    assert clean == reply


def test_repeated_lines_loop():
    reply = "Step one\n" + "same line here\n" * 8
    clean, info = apply_reply_quality(reply)
    assert info is not None
    assert clean.count("same line here") == 1


def test_empty_and_short_safe():
    assert apply_reply_quality("") == ("", None)
    assert apply_reply_quality("Hlo!") == ("Hlo!", None)
