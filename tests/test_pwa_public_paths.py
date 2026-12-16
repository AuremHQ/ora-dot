"""PWA install files are public static assets (2026-12-16).

Chrome fetches the web app manifest WITHOUT cookies unless told
otherwise, and an unpaired phone gets the pairing page for every
non-public path — so the manifest, worker and logo icons
must be public or "Install on home screen" can never work on
dot.auremcto.com. They carry no data: name, colours, Teji's Dot logo,
and a network-first worker that never caches /api/.
Everything else stays gated exactly as before.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.access import _PUBLIC_PATHS


def test_pwa_files_are_public():
    for path in ("/manifest.webmanifest", "/sw.js", "/icon.svg"):
        assert path in _PUBLIC_PATHS


def test_no_data_path_became_public():
    for path in _PUBLIC_PATHS:
        assert path in (
            "/api/pairing/claim",
            "/api/pairing/status",
            "/api/setup/status",
            "/pair",
            "/manifest.webmanifest",
            "/sw.js",
            "/icon.svg",
            "/icon-192.png",
            "/icon-512.png",
            "/icon-maskable-512.png",
            "/apple-touch-icon.png",
        )
