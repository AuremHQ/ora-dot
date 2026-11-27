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
    # P0: ON by default for desktop/Windows launches — the
    # scheduler-breaks-pytest claim was refuted (215/0/8 with the
    # scheduler on, zero "database is locked"), and tests force it
    # off via tests/conftest.py (ORA_DOT_SCHEDULER=0).
    scheduler_enabled: bool = True
    scheduler_poll_seconds: int = 60
    # Drop Inbox pilot: the one user-chosen local folder (read-only).
    # Empty = NOT SET — a placeholder Teji fills in; Dot never invents
    # a path on his PC. Env: ORA_DOT_DROP_INBOX_FOLDER.
    drop_inbox_folder: str = ""
    # Gmail connector (lane G): the user's OWN Google OAuth client
    # (desktop-app credentials from Google Cloud Console). Empty =
    # not configured — Gmail reports "not_configured" with the setup
    # steps instead of failing. Env: ORA_DOT_GOOGLE_CLIENT_ID /
    # ORA_DOT_GOOGLE_CLIENT_SECRET (or local.env). The secret is a
    # credential: it lives in env/local.env only, never in code, the
    # database, or a log.
    google_client_id: str = ""
    google_client_secret: str = ""

    @staticmethod
    def _load_local_env(data_dir: Path) -> dict[str, str]:
        """A gitignored local.env that survives updates: values set
        here (ORA_DOT_HOST, ORA_DOT_PUBLIC_URL, ...) outlive a
        ``git pull`` that would overwrite run.sh / defaults. Loaded
        from <repo>/local.env first, then <data_dir>/local.env
        (data wins). Only KEY=VALUE lines, # comments, no exports,
        no quoting tricks. A real environment variable always wins
        over local.env. Returns {} when neither file exists.
        """
        found: dict[str, str] = {}
        repo_root = Path(__file__).resolve().parents[2]
        for path in (repo_root / "local.env", data_dir / "local.env"):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                value = value.strip().strip("\"'")
                if key:
                    found[key] = value
        return found

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        # local.env first (lowest priority after defaults), then the
        # real environment on top. _load_local_env needs the data dir
        # — which the env itself may override — so resolve the data
        # dir first, then load local.env for that dir.
        if v := os.environ.get("ORA_DOT_DATA_DIR"):
            s.data_dir = Path(v)
        local = cls._load_local_env(s.data_dir)

        def _pick(key: str) -> str | None:
            if key in os.environ:
                return os.environ[key]
            return local.get(key)

        if v := _pick("ORA_DOT_DATA_DIR"):
            s.data_dir = Path(v)
        if v := _pick("ORA_DOT_OLLAMA_URL"):
            s.ollama_url = v.rstrip("/")
        if v := _pick("ORA_DOT_MODEL"):
            s.model = v
        if v := _pick("ORA_DOT_HOST"):
            s.host = v
        if v := _pick("ORA_DOT_PORT"):
            s.port = int(v)
        if v := _pick("ORA_DOT_WORKDIR"):
            s.workdir = Path(v)
        if v := _pick("ORA_DOT_BROWSER_TIMEOUT"):
            s.browser_timeout_seconds = int(v)
        if v := _pick("ORA_DOT_PUBLIC_URL"):
            s.public_url = v.rstrip("/")
        if v := _pick("ORA_DOT_BROWSER_DRIVER"):
            s.browser_driver = v.strip().lower()
        if v := _pick("ORA_DOT_BROWSER_EXECUTABLE"):
            s.browser_executable = v.strip()
        if v := _pick("ORA_DOT_BROWSER_AGENT_MAX_TURNS"):
            s.browser_agent_max_turns = int(v)
        if _pick("ORA_DOT_SCHEDULER") == "1":
            s.scheduler_enabled = True
        elif _pick("ORA_DOT_SCHEDULER") == "0":
            s.scheduler_enabled = False
        if v := _pick("ORA_DOT_DROP_INBOX_FOLDER"):
            s.drop_inbox_folder = v
        if v := _pick("ORA_DOT_GOOGLE_CLIENT_ID"):
            s.google_client_id = v
        if v := _pick("ORA_DOT_GOOGLE_CLIENT_SECRET"):
            s.google_client_secret = v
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
