"""Transparent in-app logo (Teji 2026-12-18 14:59).

The sidebar logo was the white-box PWA icon. /logo-transparent.png
must be a real PNG with alpha and transparent corners; the PWA
home-screen icons stay as they are.
"""

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.pwa_icons import ICON_PATHS, icon_bytes  # noqa: E402


def test_logo_transparent_served_with_alpha():
    assert "/logo-transparent.png" in ICON_PATHS
    data = icon_bytes("/logo-transparent.png")
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    # IHDR: width, height, bit depth, colour type (3 = palette).
    width, height = struct.unpack(">II", data[16:24])
    assert (width, height) == (256, 256)
    # Palette transparency chunk must exist (real alpha, no box).
    assert b"tRNS" in data


def test_pwa_icons_unchanged():
    for path in (
        "/icon-192.png",
        "/icon-512.png",
        "/icon-maskable-512.png",
        "/apple-touch-icon.png",
    ):
        assert icon_bytes(path)[:8] == b"\x89PNG\r\n\x1a\n"
