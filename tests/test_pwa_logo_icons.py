"""Teji's Dot logo is the PWA / home-screen icon (2026-12-16).

Android Chrome needs raster PNG icons (192 + 512 + maskable) for
the install prompt; an SVG alone is not enough there. The repo
push route is UTF-8 text only, so the PNG bytes live base64-encoded
in backend/ora_dot/pwa_icons.py and a small router serves them as
real image/png. The logo itself is Teji's transparent PNG, squared
with padding; maskable/apple sit on Dot's existing canvas colour.
"""

import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot.access import _PUBLIC_PATHS
from ora_dot.pwa_icons import ICON_PATHS, icon_bytes

EXPECTED = {
    "/icon-192.png": 192,
    "/icon-512.png": 512,
    "/icon-maskable-512.png": 512,
    "/apple-touch-icon.png": 180,
}


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_logo_png_icons_served_at_declared_sizes():
    assert set(ICON_PATHS) == set(EXPECTED)
    for path, size in EXPECTED.items():
        assert _png_size(icon_bytes(path)) == (size, size)


def test_logo_icon_paths_are_public():
    for path in EXPECTED:
        assert path in _PUBLIC_PATHS


def test_manifest_declares_png_logo_icons():
    manifest = json.loads(
        (ROOT / "frontend" / "public" / "manifest.webmanifest")
        .read_text(encoding="utf-8"))
    by_src = {icon["src"]: icon for icon in manifest["icons"]}
    assert by_src["/icon-192.png"]["sizes"] == "192x192"
    assert by_src["/icon-512.png"]["sizes"] == "512x512"
    assert by_src["/icon-maskable-512.png"]["purpose"] == "maskable"
    for icon in manifest["icons"]:
        if icon["src"].endswith(".png"):
            assert icon["type"] == "image/png"
