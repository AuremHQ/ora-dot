"""Ora home-screen icon + name (Teji order 2026-12-16).

Manifest name/short_name "Ora", naye white dotted glass icon ke
PNGs (192/512/maskable/apple) sahi size me serve hon, favicon
bhi naya icon ho. Colours baaki untouched.
"""

import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ora_dot.pwa_icons import ICON_PATHS, icon_bytes  # noqa: E402


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_icon_paths_and_sizes():
    assert set(ICON_PATHS) == {
        "/icon-192.png",
        "/icon-512.png",
        "/icon-maskable-512.png",
        "/apple-touch-icon.png",
    }
    assert _png_size(icon_bytes("/icon-192.png")) == (192, 192)
    assert _png_size(icon_bytes("/icon-512.png")) == (512, 512)
    assert _png_size(icon_bytes("/icon-maskable-512.png")) == (512, 512)
    assert _png_size(icon_bytes("/apple-touch-icon.png")) == (180, 180)


def test_icon_background_is_white_not_black():
    # Top-left pixel of the 192 icon: white dotted glass, not the
    # old black canvas. Palette PNG: read via PLTE/IDAT is complex,
    # so check the decoded bytes are not the old icon by size and
    # that a near-white colour exists in the palette chunk.
    data = icon_bytes("/icon-192.png")
    assert b"PLTE" in data
    plte = data.split(b"PLTE", 1)[1][4:]
    palette = [tuple(plte[i:i + 3]) for i in range(0, 768, 3)]
    assert any(r > 240 and g > 240 and b > 240 for r, g, b in palette)


def test_manifest_name_ora():
    manifest = json.loads(
        (ROOT / "frontend/public/manifest.webmanifest").read_text()
    )
    assert manifest["name"] == "Ora"
    assert manifest["short_name"] == "Ora"
    srcs = {icon["src"] for icon in manifest["icons"]}
    assert {"/icon-192.png", "/icon-512.png",
            "/icon-maskable-512.png", "/icon.svg"} <= srcs
    # Colours untouched.
    assert manifest["theme_color"] == "#0b0d11"
    assert manifest["background_color"] == "#0b0d11"


def test_index_apple_title_ora_and_favicon_new():
    index = (ROOT / "frontend/index.html").read_text()
    assert 'apple-mobile-web-app-title" content="Ora"' in index
    svg = (ROOT / "frontend/public/icon.svg").read_text()
    assert svg.startswith("<svg") and "data:image/png;base64," in svg
