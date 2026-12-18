"""F6 PRESENTATION (truth pack): Hinglish sawal -> Hinglish jawab
mirror rule prompt me, aur salesy/unprompted ending cleaner final
reply boundary par.

Pehle: model Hinglish sawal par English salesy closer chipka deta
tha — "Need help with anything else? 🚀" — user ne manga hi nahi.
Ab: house rule 16 mirror + no unprompted offer/emoji, aur
reply_quality trailing salesy ending kaat deta hai (fence exempt,
user khud emoji tone use kare to emoji rehta hai).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import reply_quality
from ora_dot.house_rules import HOUSE_RULES


def test_house_rule_16_presentation_mirror_present():
    assert "16. PRESENTATION" in HOUSE_RULES
    assert "Hinglish" in HOUSE_RULES
    assert "mirror" in HOUSE_RULES.lower()
    # unprompted offers / salesy closers / emoji banned, tone-match exception
    assert "unprompted" in HOUSE_RULES.lower()
    assert "salesy" in HOUSE_RULES.lower()
    assert "emoji" in HOUSE_RULES.lower()


def test_hinglish_sawal_salesy_rocket_ending_cleaned():
    reply = ("File mil gayi, usme 3 sections hain aur last wala "
             "payment par hai.\n\nNeed help with anything else? 🚀")
    clean, info = reply_quality.apply_reply_quality(
        reply, user_message="ye file me kya hai, batao")
    assert "Need help" not in clean
    assert "🚀" not in clean
    assert clean.endswith("payment par hai.")
    assert info is not None and info.get("presentation_fixed", 0) >= 1


def test_english_salesy_closers_cleaned():
    for ending in (
        "Let me know if you need anything else!",
        "Feel free to ask if you have more questions. 😊",
        "Anything else I can help you with?",
        "Hope this helps! Happy to help anytime.",
        "Aur kuch chahiye to batao!",
        "Koi aur help chahiye ho to bolna 🙏",
    ):
        reply = f"Report ready hai, 12 pages ki hai.\n{ending}"
        clean, _ = reply_quality.apply_reply_quality(
            reply, user_message="report ka status batao")
        assert ending.split("!")[0].split("?")[0].strip() not in clean, ending
        assert "12 pages" in clean


def test_user_emoji_tone_match_keeps_emoji():
    reply = "Ho gaya, file save kar di 🎉"
    clean, _ = reply_quality.apply_reply_quality(
        reply, user_message="file save kar do 🎉")
    assert "🎉" in clean


def test_trailing_emoji_stripped_when_user_plain():
    reply = "Ho gaya, file save kar di. 🚀✨"
    clean, info = reply_quality.apply_reply_quality(
        reply, user_message="file save kar do")
    assert "🚀" not in clean and "✨" not in clean
    assert clean.endswith("save kar di.")
    assert info is not None and info.get("presentation_fixed", 0) >= 1


def test_normal_reply_untouched():
    reply = "File mil gayi.\nUsme 3 sections hain."
    clean, info = reply_quality.apply_reply_quality(
        reply, user_message="file me kya hai")
    assert clean == reply
    assert info is None


def test_real_question_ending_kept():
    # Asli sawal (user se info maangna) salesy offer nahi — rehta hai.
    reply = "Do files mili hain. Kaunsi wali kholun, pehli ya dusri?"
    clean, _ = reply_quality.apply_reply_quality(
        reply, user_message="file kholo")
    assert clean == reply


def test_fenced_copy_content_exempt():
    reply = ("Prompt ye raha:\n```\nNeed help with anything else? 🚀\n```")
    clean, _ = reply_quality.apply_reply_quality(
        reply, user_message="prompt do")
    assert "Need help with anything else? 🚀" in clean


def test_only_salesy_reply_not_emptied():
    clean, _ = reply_quality.apply_reply_quality(
        "Need help with anything else? 🚀", user_message="hi")
    assert clean.strip()  # khali reply kabhi nahi


def test_agent_wires_user_message_into_reply_quality():
    src = (Path(__file__).resolve().parents[1]
           / "backend/ora_dot/agent.py").read_text()
    assert "apply_reply_quality(reply, user_message=message)" in src
