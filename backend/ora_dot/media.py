"""Media Studio engine (Phase 2, v2 spec sections 4-5).

Local-first creative tools, driven only by an explicit user request
(Permission Model v2 rule 1: no autonomous action — every function
here runs because the user asked for that exact job, and every job is
audited by the caller).

What it does, all on this PC, no cloud:
- Banners / social graphics: pure-Python SVG templates (YouTube,
  Instagram, LinkedIn, thumbnail) — no image model needed.
- Image resize: FFmpeg.
- Video trim + vertical (Reels/Shorts 9:16) crop: FFmpeg.
- Audio trim (+ optional fade-out): FFmpeg.

Outputs are confined to ``<data_dir>/media/``. Inputs are resolved
relative to the workdir, same as the file tools. Every function
returns ``{"ok": True, ...}`` or ``{"ok": False, "error": ...}`` —
failures are data, never crashes. FFmpeg is invoked by argument
list, never through a shell.
"""

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Settings

BANNER_PRESETS = {
    "youtube": (2560, 1440),
    "instagram": (1080, 1080),
    "linkedin": (1584, 396),
    "thumbnail": (1280, 720),
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}

_FFMPEG_TIMEOUT = 120


def media_dir(settings: Settings) -> Path:
    """Where Media Studio outputs live: <data_dir>/media/."""
    return Path(settings.data_dir) / "media"


def _resolve(settings: Settings, path: str) -> Path:
    p = Path(path or "")
    return p if p.is_absolute() else (Path(settings.workdir) / p)


def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def _run(cmd: list[str]) -> tuple[int, str]:
    # No visible console for ffmpeg: it runs behind the scenes.
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=_FFMPEG_TIMEOUT,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return proc.returncode, (proc.stderr or "")[-2000:]


def _unique_path(directory: Path, stem: str, suffix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{n}{suffix}"
        n += 1
    return candidate


def _slug(text: str) -> str:
    slug = "".join(c.lower() if c.isalnum() else "-" for c in text.strip())
    slug = "-".join(filter(None, slug.split("-")))
    return slug[:40] or "banner"


def _xml(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def create_banner(
    settings: Settings,
    title: str,
    preset: str = "youtube",
    subtitle: str = "",
    background: str = "#1a1a2e",
    accent: str = "#f5c518",
) -> dict:
    """Render a banner SVG from a plain prompt. No model, no network.

    ``preset`` is one of youtube / instagram / linkedin / thumbnail.
    Returns the output path, preset and pixel size.
    """
    if not (title or "").strip():
        return {"ok": False, "error": "banner needs a title"}
    if preset not in BANNER_PRESETS:
        return {"ok": False,
                "error": f"unknown preset '{preset}': "
                         f"expected one of {sorted(BANNER_PRESETS)}"}
    width, height = BANNER_PRESETS[preset]
    title_size = max(28, min(120, width // 12))
    sub_size = max(18, title_size // 2)
    cy = height // 2 - (sub_size if subtitle else 0)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width}" height="{height}" viewBox="0 0 {width} {height}">\n'
        f'  <rect width="{width}" height="{height}" fill="{_xml(background)}"/>\n'
        f'  <rect width="{width}" height="10" fill="{_xml(accent)}"/>\n'
        f'  <rect y="{height - 10}" width="{width}" height="10" '
        f'fill="{_xml(accent)}"/>\n'
        f'  <text x="{width // 2}" y="{cy}" font-family="sans-serif" '
        f'font-size="{title_size}" font-weight="bold" fill="#ffffff" '
        f'text-anchor="middle">{_xml(title.strip())}</text>\n'
    )
    if subtitle:
        svg += (
            f'  <text x="{width // 2}" y="{cy + sub_size + 30}" '
            f'font-family="sans-serif" font-size="{sub_size}" '
            f'fill="#cccccc" text-anchor="middle">'
            f'{_xml(subtitle.strip())}</text>\n'
        )
    svg += "</svg>\n"
    out = _unique_path(
        media_dir(settings) / "banners", _slug(title), ".svg")
    try:
        out.write_text(svg, encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — write failure is data
        return {"ok": False, "error": f"cannot write banner: {e}"}
    return {"ok": True, "path": str(out), "preset": preset,
            "width": width, "height": height, "format": "svg"}


def _check_input(settings: Settings, path: str, exts: set[str],
                 what: str) -> Path | dict:
    src = _resolve(settings, path)
    if not src.is_file():
        return {"ok": False, "error": f"{what} not found: {src}"}
    if src.suffix.lower() not in exts:
        return {"ok": False,
                "error": f"unsupported {what} format '{src.suffix}': "
                         f"expected one of {sorted(exts)}"}
    return src


def _check_ffmpeg() -> dict | None:
    if _ffmpeg() is None:
        return {"ok": False,
                "error": "ffmpeg is not installed on this PC — "
                         "Media Studio video/image/audio jobs need it"}
    return None


def _number(value, name: str) -> float | dict:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return {"ok": False, "error": f"{name} must be a number"}
    return number


def resize_image(settings: Settings, path: str, width: Any,
                 height: Any) -> dict:
    """Resize an image with FFmpeg. Output: <data_dir>/media/images/."""
    missing = _check_ffmpeg()
    if missing:
        return missing
    src = _check_input(settings, path, IMAGE_EXTS, "image")
    if isinstance(src, dict):
        return src
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError):
        return {"ok": False, "error": "width and height must be integers"}
    if not (16 <= width <= 8192 and 16 <= height <= 8192):
        return {"ok": False,
                "error": "width and height must each be between 16 and 8192"}
    out = _unique_path(media_dir(settings) / "images",
                       f"{src.stem}-{width}x{height}", src.suffix.lower())
    rc, err = _run([str(_ffmpeg()), "-y", "-i", str(src), "-vf",
                    f"scale={width}:{height}", str(out)])
    if rc != 0 or not out.is_file():
        return {"ok": False, "error": f"ffmpeg resize failed: {err[-500:]}"}
    return {"ok": True, "path": str(out), "width": width, "height": height}


def trim_video(settings: Settings, path: str, start_seconds: Any,
               duration_seconds: Any) -> dict:
    """Trim a clip: keep ``duration_seconds`` starting at ``start_seconds``."""
    missing = _check_ffmpeg()
    if missing:
        return missing
    src = _check_input(settings, path, VIDEO_EXTS, "video")
    if isinstance(src, dict):
        return src
    start = _number(start_seconds, "start_seconds")
    duration = _number(duration_seconds, "duration_seconds")
    if isinstance(start, dict):
        return start
    if isinstance(duration, dict):
        return duration
    if start < 0 or duration <= 0:
        return {"ok": False,
                "error": "start_seconds must be >= 0 and "
                         "duration_seconds must be > 0"}
    out = _unique_path(media_dir(settings) / "videos",
                       f"{src.stem}-trim", ".mp4")
    rc, err = _run([str(_ffmpeg()), "-y", "-ss", str(start), "-i", str(src),
                    "-t", str(duration), "-c:v", "libx264", "-pix_fmt",
                    "yuv420p", "-c:a", "aac", "-movflags", "+faststart",
                    str(out)])
    if rc != 0 or not out.is_file():
        return {"ok": False, "error": f"ffmpeg trim failed: {err[-500:]}"}
    return {"ok": True, "path": str(out),
            "start_seconds": start, "duration_seconds": duration}


def vertical_video(settings: Settings, path: str) -> dict:
    """Crop a video to vertical 9:16 (720x1280) for Reels/Shorts."""
    missing = _check_ffmpeg()
    if missing:
        return missing
    src = _check_input(settings, path, VIDEO_EXTS, "video")
    if isinstance(src, dict):
        return src
    out = _unique_path(media_dir(settings) / "videos",
                       f"{src.stem}-reel", ".mp4")
    rc, err = _run([str(_ffmpeg()), "-y", "-i", str(src), "-vf",
                    "crop=ih*9/16:ih,scale=720:1280",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-movflags", "+faststart", str(out)])
    if rc != 0 or not out.is_file():
        return {"ok": False,
                "error": f"ffmpeg vertical crop failed: {err[-500:]}"}
    return {"ok": True, "path": str(out), "width": 720, "height": 1280,
            "format": "9:16 vertical"}


def trim_audio(settings: Settings, path: str, start_seconds: Any,
               duration_seconds: Any,
               fade_out_seconds: Any = 0) -> dict:
    """Trim an audio file, with an optional fade-out at the end."""
    missing = _check_ffmpeg()
    if missing:
        return missing
    src = _check_input(settings, path, AUDIO_EXTS, "audio")
    if isinstance(src, dict):
        return src
    start = _number(start_seconds, "start_seconds")
    duration = _number(duration_seconds, "duration_seconds")
    fade = _number(fade_out_seconds, "fade_out_seconds")
    if isinstance(start, dict):
        return start
    if isinstance(duration, dict):
        return duration
    if isinstance(fade, dict):
        return fade
    if start < 0 or duration <= 0 or fade < 0 or fade >= duration:
        return {"ok": False,
                "error": "start_seconds must be >= 0, duration_seconds > 0, "
                         "and fade_out_seconds must be < duration_seconds"}
    out = _unique_path(media_dir(settings) / "audio",
                       f"{src.stem}-trim", src.suffix.lower())
    cmd = [str(_ffmpeg()), "-y", "-ss", str(start), "-i", str(src),
           "-t", str(duration)]
    if fade > 0:
        cmd += ["-af", f"afade=t=out:st={duration - fade}:d={fade}"]
    cmd.append(str(out))
    rc, err = _run(cmd)
    if rc != 0 or not out.is_file():
        return {"ok": False, "error": f"ffmpeg audio trim failed: {err[-500:]}"}
    return {"ok": True, "path": str(out),
            "start_seconds": start, "duration_seconds": duration}


def _kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in IMAGE_EXTS or ext == ".svg":
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    return None


def pick_file(settings: Settings, name: str) -> Path | None:
    """A media output by plain file name, or None. The name must be one
    path part (no separators, no NUL, not '.'/'..'); the file must be a
    real file that still lives inside media_dir after links are
    resolved, of a media type."""
    if (not isinstance(name, str) or not name.strip() or "\x00" in name
            or "/" in name or "\\" in name or name.strip(".") == ""
            or name != name.strip()):
        return None
    root = media_dir(settings)
    try:
        cand = root / name
        real = cand.resolve(strict=True)
        if (cand.is_symlink() or not real.is_file()
                or real.parent != root.resolve()):
            return None
    except (OSError, ValueError):
        return None
    return real if _kind_of(real) else None


def list_files(settings: Settings, limit: int = 200) -> list[dict]:
    """Media outputs, newest first. Names only, never full paths."""
    root = media_dir(settings)
    if not root.is_dir():
        return []
    out: list[dict] = []
    for p in root.iterdir():
        real = pick_file(settings, p.name)
        kind = _kind_of(real) if real is not None else None
        if real is None or kind is None:
            continue
        st = real.stat()
        out.append({"name": p.name, "kind": kind, "size": st.st_size,
                    "modified": datetime.fromtimestamp(
                        st.st_mtime, UTC).isoformat()})
    out.sort(key=lambda f: str(f["modified"]), reverse=True)
    return out[:limit]
