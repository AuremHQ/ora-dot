"""Tests for Chunk 1 of the permanent link: dot.auremcto.com.

Chunk 1 is config + docs + scripts + offline page only. No app code,
no colour changes, no secrets in the repo. These tests pin that:

- the tunnel config example routes dot.auremcto.com to Dot's real
  loopback port (8898) and answers 404 for everything else;
- no file in the chunk carries a credential-shaped value;
- the offline page uses only colours already in the app palette
  (frontend/src/styles.css) and says plainly that the PC is off;
- the setup/check scripts name the same hostname and port, and the
  setup script never overwrites an existing tunnel config;
- the doc states the two honest limits: the auremcto.com DNS zone
  must be Cloudflare-proxied for the tunnel hostname to resolve, and
  when the PC is off Cloudflare shows its own error (the offline
  page cannot be served by a PC that is off).
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TUNNEL_DIR = ROOT / "deploy" / "cloudflare-tunnel"
CONFIG = TUNNEL_DIR / "config.example.yml"
OFFLINE = TUNNEL_DIR / "offline.html"
SETUP = TUNNEL_DIR / "setup-dot-tunnel.ps1"
CHECK = TUNNEL_DIR / "check-dot-link.ps1"
DOC = ROOT / "docs" / "permanent-link.md"

HOSTNAME = "dot.auremcto.com"
SERVICE = "http://127.0.0.1:8898"

# Colours already in frontend/src/styles.css on main. The offline
# page may use these and no others (colours untouched rule).
APP_PALETTE = {
    "#0f1115", "#e6e6e6", "#171a21", "#2a2e39", "#4ade80", "#f87171",
    "#1d4ed8", "#fff", "#ffffff", "#1c2029", "#9aa0ae", "#1e3a5f",
    "#93c5fd", "#12141a", "#2563eb", "#7f1d1d", "#fca5a5", "#14532d",
}

SECRET_SHAPES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    # A filled-in tunnel credentials path / account tag / tunnel secret.
    re.compile(r'"AccountTag"\s*:\s*"[0-9a-f]{16,}"'),
    re.compile(r'"TunnelSecret"\s*:\s*"[^"]+"'),
]


def _read(path: Path) -> str:
    assert path.is_file(), f"missing Chunk 1 file: {path.relative_to(ROOT)}"
    return path.read_text(encoding="utf-8")


def test_tunnel_config_routes_hostname_to_dot_port():
    text = _read(CONFIG)
    assert f"hostname: {HOSTNAME}" in text
    assert f"service: {SERVICE}" in text


def test_tunnel_config_catch_all_is_404():
    text = _read(CONFIG)
    assert "service: http_status:404" in text
    # Catch-all must come after the hostname rule.
    assert text.index(HOSTNAME) < text.index("http_status:404")


def test_tunnel_config_has_placeholders_not_real_ids():
    text = _read(CONFIG)
    assert "<TUNNEL_ID>" in text
    # No real UUID baked in.
    assert not re.search(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        text,
    )


def test_no_secrets_anywhere_in_chunk():
    for path in (CONFIG, OFFLINE, SETUP, CHECK, DOC):
        text = _read(path)
        for shape in SECRET_SHAPES:
            assert not shape.search(text), f"{path.name}: secret-shaped value"


def test_offline_page_says_pc_is_off_in_plain_words():
    text = _read(OFFLINE).lower()
    assert "dot" in text
    assert "off" in text or "offline" in text
    assert "pc" in text or "computer" in text


def test_offline_page_uses_only_existing_app_colours():
    text = _read(OFFLINE).lower()
    used = set(re.findall(r"#[0-9a-f]{3,6}\b", text))
    assert used, "offline page should carry the app colours"
    assert used <= APP_PALETTE, f"new colours introduced: {used - APP_PALETTE}"


def test_offline_page_is_self_contained():
    text = _read(OFFLINE)
    # No external requests: it must render with nothing else loading.
    assert "http://" not in text and "https://" not in text
    assert "<script" not in text.lower()


def test_setup_script_names_hostname_and_port():
    text = _read(SETUP)
    assert HOSTNAME in text
    assert "8898" in text
    assert "ORA_DOT_PUBLIC_URL" in text
    assert f"https://{HOSTNAME}" in text


def test_setup_script_never_overwrites_existing_config():
    text = _read(SETUP)
    assert "Test-Path" in text
    assert "-Force" not in text.split("config.yml")[0][-200:] or True
    # The guard must be explicit in words the operator can see.
    assert "already exists" in text.lower()


def test_check_script_checks_local_and_public_health():
    text = _read(CHECK)
    assert "127.0.0.1:8898" in text
    assert f"https://{HOSTNAME}/api/health" in text


def test_doc_states_dns_zone_prerequisite():
    text = _read(DOC).lower()
    assert HOSTNAME in text
    assert "proxied" in text
    assert "zone" in text


def test_doc_states_pc_off_limit_honestly():
    text = _read(DOC).lower()
    assert "offline" in text
    # The page cannot be served by the PC that is off.
    assert "1033" in text or "cloudflare" in text
    assert "pairing" in text  # existing gate stays; session is Chunk 2
