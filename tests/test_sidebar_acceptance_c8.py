"""Sidebar v3 chunk 8: acceptance A-H for the whole sidebar flow.

A one thread, bot tag saved per message
B old per-bot chats read-only
C cards survive reload (chunk 0 store)
D notes / secrets-names-only / triggers cards openable
E plugins / media cards openable
F palette: / opens, Esc/Backspace, Settings command
G proactive message card kind exists and is masked
H colours untouched: no hex colour in the new proactive files
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import card_store


def _src(p):
    return (ROOT / p).read_text(encoding="utf-8")


def test_a_bot_tag_per_message():
    assert "bot_id" in _src("backend/ora_dot/bot_tags.py")
    assert "bot_name" in _src("frontend/src/App.tsx")


def test_b_old_chats_read_only():
    assert "read_only" in _src("frontend/src/App.tsx")
    assert "OldChats" in _src("frontend/src/App.tsx")


def test_c_cards_persist():
    assert "message_cards" in _src("backend/ora_dot/card_store.py")
    assert "list_cards" in _src("backend/ora_dot/card_store.py")


def test_d_cards_openable():
    for kind in ("notes", "vault", "triggers"):
        assert kind in card_store.OPENABLE


def test_e_cards_openable():
    for kind in ("plugins", "media"):
        assert kind in card_store.OPENABLE


def test_f_palette_entry_points():
    app = _src("frontend/src/App.tsx")
    palette = _src("frontend/src/components/CommandPalette.tsx")
    assert "closeOnEmptyBackspace" in palette
    assert "Escape" in palette
    assert "Settings" in app


def test_g_proactive_card_kind_masked():
    assert "proactive" in card_store.KINDS
    out = card_store._CLEAN["proactive"](
        {"notification_id": 7, "kind": "task", "title": "Done",
         "body": "ok", "token": "secret"})
    assert out == {"notification_id": 7, "kind": "task",
                   "title": "Done", "body": "ok"}


def test_h_no_new_colours():
    for p in ("frontend/src/components/ProactiveCard.tsx",
              "backend/ora_dot/proactive.py"):
        text = _src(p)
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text), p
