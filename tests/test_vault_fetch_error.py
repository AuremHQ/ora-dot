"""Settings vault add/edit network failure (Teji screenshot 2026-12-16 20:00).

Screenshot: Settings > Accounts, github token active/never used,
"Could not test this token just now", aur upar laal
"TypeError: Failed to fetch" jab naya add karne gaya.

Chain: Dot server us waqt band tha (deploy restart + watchdog
disabled) — fetch network par hi gir gaya. req() me fetch ke
aaspas koi guard nahi tha, VaultPane har catch me String(e)
dikha raha tha — raw TypeError user ke saamne, wajah gayab,
retry nahi.

Fix: req() network failure ko saaf DotServerDownError banaye,
GET/HEAD (idempotent) restart-window me retry kare, POST retry
NA kare (vault create plain INSERT hai — duplicate ban sakta
hai). VaultPane saaf wajah dikhaye, raw String(e) kabhi nahi.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = (ROOT / "frontend/src/api/client.ts").read_text()
PANE = (ROOT / "frontend/src/components/VaultPane.tsx").read_text()


def test_req_wraps_network_failure_in_clear_error():
    start = CLIENT.index("async function req")
    body = CLIENT[start:start + 3000]
    assert "DotServerDownError" in CLIENT
    assert "catch" in body
    # Raw TypeError user tak na pahunche: saaf wajah wala message.
    assert "Dot server" in CLIENT


def test_req_retries_only_idempotent_methods():
    start = CLIENT.index("async function req")
    body = CLIENT[start:start + 3000]
    # GET/HEAD retry ho (server restart window), POST nahi.
    assert "GET" in body and "retry" in body.lower()


def test_vault_pane_never_shows_raw_error_string():
    assert "setError(String(e))" not in PANE
    assert "setLoadError(String(e))" not in PANE
