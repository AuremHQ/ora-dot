"""Settings for ORA dot. Everything is overridable by environment variable.

Defaults are for the local machine: Ollama on localhost, model qwen3:8b
(same as the harness), data in the repo's data/ dir on the VM.
A real install points ORA_DOT_DATA_DIR at the app-data folder.
"""

import os
from dataclasses import dataclass
from pathlib import Path


def _default_data_dir() -> Path:
    # <repo>/data by default; override with ORA_DOT_DATA_DIR.
    # config.py is at <repo>/backend/ora_dot/config.py -> parents[2] is <repo>.
    return Path(__file__).resolve().parents[2] / "data"


@dataclass
class Settings:
    data_dir: Path = _default_data_dir()
    ollama_url: str = "http://localhost:11434"
    model: str = "qwen3:8b"
    host: str = "127.0.0.1"
    port: int = 8898
    workdir: Path = Path.home()
    max_tool_rounds: int = 5
    chat_timeout_seconds: float = 300.0
    tool_timeout_seconds: int = 60
    # Phase 4: the isolated browser worker. Downloads land in
    # <data_dir>/downloads; the worker's Chromium profile lives in
    # <data_dir>/browser-profile. Both are derived, not configured.
    browser_timeout_seconds: int = 60
    # Phase 5: the public address the phone reaches the app at — a
    # tunnel URL (like the harness mobile link) or a LAN address.
    # Empty means "this machine only": the pairing QR then shows the
    # loopback URL, which works for on-device testing but not for a
    # real phone. Set ORA_DOT_PUBLIC_URL to the tunnel URL to pair a
    # phone for real.
    public_url: str = ""
    # Browser agent: which driver runs the browser tools.
    # "playwright" (default) is the isolated Playwright worker.
    # "browser-use" is the browser-use Browser+Repl driver (local
    # Chrome over CDP). It stays behind this switch until it proves
    # out live on a real PC.
    browser_driver: str = "playwright"
    # Optional path to the Chrome/Chromium binary for the browser-use
    # driver (env ORA_DOT_BROWSER_EXECUTABLE). Empty means "whatever
    # Chrome is installed" — the normal case on a real PC. Set it only
    # when Chrome lives somewhere unusual (e.g. Playwright's cached
    # Chromium on a test machine).
    browser_executable: str = ""
    # Browser agent: max model turns per run (each turn may call
    # several tools, up to max_tool_rounds each).
    browser_agent_max_turns: int = 12
    # Dot v2: the scheduler loop (scheduled tasks run on their own).
    # Off by default; run.sh turns it on (ORA_DOT_SCHEDULER=1).
    scheduler_enabled: bool = False
    scheduler_poll_seconds: int = 60
    # Drop Inbox pilot: the one user-chosen local folder (read-only).
    # Empty = NOT SET — a placeholder Teji fills in; Dot never invents
    # a path on his PC. Env: ORA_DOT_DROP_INBOX_FOLDER.
    drop_inbox_folder: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        if v := os.environ.get("ORA_DOT_DATA_DIR"):
            s.data_dir = Path(v)
        if v := os.environ.get("ORA_DOT_OLLAMA_URL"):
            s.ollama_url = v.rstrip("/")
        if v := os.environ.get("ORA_DOT_MODEL"):
            s.model = v
        if v := os.environ.get("ORA_DOT_HOST"):
            s.host = v
        if v := os.environ.get("ORA_DOT_PORT"):
            s.port = int(v)
        if v := os.environ.get("ORA_DOT_WORKDIR"):
            s.workdir = Path(v)
        if v := os.environ.get("ORA_DOT_BROWSER_TIMEOUT"):
            s.browser_timeout_seconds = int(v)
        if v := os.environ.get("ORA_DOT_PUBLIC_URL"):
            s.public_url = v.rstrip("/")
        if v := os.environ.get("ORA_DOT_BROWSER_DRIVER"):
            s.browser_driver = v.strip().lower()
        if v := os.environ.get("ORA_DOT_BROWSER_EXECUTABLE"):
            s.browser_executable = v.strip()
        if v := os.environ.get("ORA_DOT_BROWSER_AGENT_MAX_TURNS"):
            s.browser_agent_max_turns = int(v)
        if os.environ.get("ORA_DOT_SCHEDULER") == "1":
            s.scheduler_enabled = True
        if v := os.environ.get("ORA_DOT_DROP_INBOX_FOLDER"):
            s.drop_inbox_folder = v
        return s

    @property
    def base_url(self) -> str:
        """The address the pairing QR points at: the public URL when
        one is configured, else this machine's loopback address."""
        if self.public_url:
            return self.public_url
        return f"http://127.0.0.1:{self.port}"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ora.sqlite3"

    @property
    def downloads_dir(self) -> Path:
        return self.data_dir / "downloads"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    @property
    def browser_use_workspace(self) -> Path:
        """Where browser-use keeps its REPL cells and downloads for
        a run. Cell files persist here — Dot never writes a secret
        into a cell (credentials go through type_secret placeholders),
        so nothing sensitive lands on disk."""
        return self.data_dir / "browser-use-workspace"

    @property
    def demo_base_url(self) -> str:
        """The demo invoice portal Dot serves itself, on loopback.
        Only the browser-use driver may open loopback URLs, and only
        this exact base URL — the Playwright worker keeps its
        public-URLs-only rule."""
        return f"http://127.0.0.1:{self.port}/demo/invoices"


settings = Settings.from_env()
