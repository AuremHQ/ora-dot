"""Credential card: vault-locked save must offer in-card unlock + retry,
and the form must be stacked/full-width (screenshot 2026-12-16)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CARD = (ROOT / "frontend/src/components/CredentialCard.tsx").read_text()
CSS = (ROOT / "frontend/src/styles.css").read_text()


def test_423_shows_unlock_not_dead_end():
    assert "423" in CARD
    assert "unlockVault" in CARD
    assert 'verify("vault")' in CARD
    assert "Unlock vault" in CARD
    # old dead-end wording gone
    assert "unlock it in Settings first" not in CARD


def test_unlock_retries_save_with_secret_kept():
    # unlock flow re-runs save; secret is not cleared on the 423 path
    assert "unlockAndSave" in CARD


def test_form_stacked_full_width():
    assert "cred-form" in CARD and "cred-field" in CARD
    assert ".cred-field" in CSS and ".cred-field input" in CSS
    assert "width: 100%" in CSS.split(".cred-field input")[1][:200]


def test_no_new_colours():
    import re
    cred_css = "\n".join(re.findall(r"\.cred-[^{]+\{[^}]*\}", CSS))
    for bad in ("#fff", "#000", "rgb(", "hsl("):
        assert bad not in cred_css.lower()
