"""Self-diagnostics — Dot explains, in plain words, why it will not
start or why it feels stuck, with one fix hint per problem.

Checks: the app port (8898) already taken by something else, Ollama
answering, the brain model (qwen3:8b) actually downloaded, the data
folder writable, the database file openable (not locked/corrupt),
free disk space, and the built frontend present. Every check returns
{ id, label, status: ok|warn|fail, message, fix } — the UI shows the
message and fix exactly as written here, no jargon.
"""

from __future__ import annotations

import json
import shutil
import socket
import sqlite3
import urllib.request
from pathlib import Path

from .config import Settings


def port_in_use(host: str, port: int) -> bool:
    """True when something already listens on host:port."""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((probe_host, port)) == 0


def _ollama_probe(ollama_url: str) -> tuple[bool, list[str]]:
    try:
        with urllib.request.urlopen(
                ollama_url.rstrip("/") + "/api/tags", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        names = [str(m.get("name", "")) for m in data.get("models", [])
                 if isinstance(m, dict)]
        return True, names
    except Exception:  # noqa: BLE001 — down is a finding, not a crash
        return False, []


def _check(check_id, label, status, message, fix=""):
    return {"id": check_id, "label": label, "status": status,
            "message": message, "fix": fix}


def run_diagnostics(settings: Settings, ollama_probe=None,
                    port_probe=None, self_running: bool = False) -> dict:
    ollama_probe = ollama_probe or _ollama_probe
    port_probe = port_probe or port_in_use
    checks = []

    taken = port_probe(settings.host, settings.port)
    if self_running:
        # Called from the running server: the port is taken by Dot
        # itself — that is the healthy state, not a clash.
        checks.append(_check(
            "port", "App port", "ok",
            f"Dot is running on port {settings.port}."))
    else:
        checks.append(_check(
            "port", "App port",
            "fail" if taken else "ok",
            (f"Port {settings.port} is already in use — another "
             "copy of Dot (or another app) is holding it, so a new "
             "Dot cannot start." if taken else
             f"Port {settings.port} is free for Dot."),
            ("Close the other Dot window/app using it, then start "
             "Dot again. If Dot is already open in your browser, "
             "just use that copy." if taken else "")))

    ollama_up, models = ollama_probe(settings.ollama_url)
    checks.append(_check(
        "ollama", "Ollama (the local brain engine)",
        "ok" if ollama_up else "fail",
        ("Ollama is answering." if ollama_up else
         "Ollama is not answering — Dot's brain is off, so chat "
         "cannot reply."),
        ("" if ollama_up else
         "Start Ollama (open the Ollama app, or run: ollama serve), "
         "then ask Dot again.")))

    have_model = any(m == settings.model
                     or m.startswith(settings.model + ":")
                     for m in models)
    checks.append(_check(
        "model", f"Brain model {settings.model}",
        "ok" if have_model else "fail",
        (f"{settings.model} is downloaded and ready."
         if have_model else
         f"{settings.model} is not downloaded yet — Dot has no "
         "brain to think with."),
        ("" if have_model else
         f"Run: ollama pull {settings.model}  (about 5 GB, once "
         "only), then restart Dot.")))

    data_dir = Path(settings.data_dir)
    writable = False
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".diagnostics-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        writable = True
    except OSError:
        writable = False
    checks.append(_check(
        "data_dir", "Data folder",
        "ok" if writable else "fail",
        (f"Dot can save its data in {data_dir}." if writable else
         f"Dot cannot write to its data folder {data_dir} — chats "
         "and settings cannot be saved."),
        ("" if writable else
         "Check the folder exists and is not read-only, and that "
         "antivirus is not blocking Dot, then restart Dot.")))

    db_path = settings.db_path
    db_status, db_message, db_fix = "ok", "Database opens fine.", ""
    if not Path(db_path).exists():
        db_status = "warn"
        db_message = ("No database file yet — Dot will create one on "
                      "first start.")
    else:
        try:
            conn = sqlite3.connect(
                f"file:{db_path}?mode=ro", uri=True, timeout=2)
            try:
                conn.execute("PRAGMA quick_check").fetchone()
            finally:
                conn.close()
        except sqlite3.Error as e:
            db_status = "fail"
            db_message = (f"The database file is locked or damaged "
                          f"({e}). Dot may hang or fail to start.")
            db_fix = ("Close every Dot window so the file unlocks, "
                      "then start Dot again. If it still fails, "
                      "restore the newest backup folder next to the "
                      "install.")
    checks.append(_check("database", "Database", db_status,
                         db_message, db_fix))

    try:
        free_gb = shutil.disk_usage(
            data_dir if data_dir.exists() else Path.home()).free / 1e9
    except OSError:
        free_gb = -1
    checks.append(_check(
        "disk", "Free disk space",
        "ok" if free_gb >= 2 else "warn" if free_gb >= 0 else "warn",
        (f"{free_gb:.1f} GB free on this drive." if free_gb >= 0
         else "Could not read free disk space."),
        ("Free up space — Dot and its model need a few GB."
         if 0 <= free_gb < 2 else "")))

    dist = (Path(__file__).resolve().parents[2]
            / "frontend" / "dist" / "index.html")
    checks.append(_check(
        "frontend", "App screen (frontend)",
        "ok" if dist.exists() else "warn",
        ("The app screen is built and present." if dist.exists()
         else "The built app screen is missing — the browser may "
              "show a blank page."),
        ("" if dist.exists() else
         "Reinstall/update Dot so the frontend build is included.")))

    fails = [c for c in checks if c["status"] == "fail"]
    warns = [c for c in checks if c["status"] == "warn"]
    if fails:
        summary = ("Dot found " + str(len(fails)) + " problem(s) that "
                   "can stop it working: "
                   + "; ".join(c["label"] for c in fails) + ".")
    elif warns:
        summary = ("Dot is working, with " + str(len(warns))
                   + " warning(s) worth a look.")
    else:
        summary = "Everything Dot needs is working."
    return {"ok": not fails, "summary": summary, "checks": checks}
