"""The REAL Qwen tokenizer (Part E G25), not a chars/4 guess.

Context % is wrong until the tokenizer is real: the estimate
over-counts short English and under-counts code, Hinglish and long
words, so the meter lied in both directions. Dot now counts with
the actual Qwen3 tokenizer (HuggingFace `tokenizers` library,
tokenizer.json for Qwen/Qwen3-8B) whenever it can, and says so in
every usage report ("tokenizer": "qwen3", "exact": true). When it
cannot — no `tokenizers` install, no network for the first
download, a corrupt cache file, or a non-Qwen model — it falls back
to the chars/4 estimate and says so ("tokenizer": "estimate"), so
the UI keeps showing ≈ and never presents a guess as exact.

The tokenizer file is downloaded ONCE (11 MB) from Hugging Face
and cached in the data dir (tokenizer-qwen3.json); every later
start reads the cache, no network. The download runs in a
background daemon thread — never on a chat turn's path, so the
first turn stays fast (TTFT) and simply counts with the estimate
until the file lands; the next turn picks up the real tokenizer
automatically. All Qwen3 sizes share one tokenizer (the same 151k
vocabulary), so one file covers qwen3:0.6b through qwen3:32b. A
non-Qwen model gets the estimate — counting it with Qwen's
vocabulary would be a different wrong number.

The download passes the proxy explicitly (trust_env=False): this
sandbox's NO_PROXY holds IPv6 literals that crash httpx's env
parsing, and Ollama is localhost while Hugging Face is not — the
same reason models.py uses trust_env=False.

Nothing here ever raises: a missing tokenizer degrades to the
estimate, exactly like the old behaviour.
"""

import os
import threading
from pathlib import Path

TOKENIZER_URL = (
    "https://huggingface.co/Qwen/Qwen3-8B/resolve/main/tokenizer.json")
TOKENIZER_FILE = "tokenizer-qwen3.json"

# Chars-per-token fallback — the same number context.py always used.
CHARS_PER_TOKEN = 4

# One counter per (data dir, Qwen-or-not). An estimate counter is
# re-checked on every call: a background download may have landed
# the file since the last turn.
_cache: dict[str, "TokenCounter"] = {}
_download_started: set[str] = set()


class TokenCounter:
    """Counts tokens with the real tokenizer when one loaded, else
    the chars/4 estimate. `exact` tells the UI which it is."""

    def __init__(self, tokenizer=None):
        self._tok = tokenizer

    @property
    def exact(self) -> bool:
        return self._tok is not None

    @property
    def name(self) -> str:
        return "qwen3" if self._tok is not None else "estimate"

    def count(self, text: str) -> int:
        if not text:
            return 0
        if self._tok is None:
            return max(1, len(text) // CHARS_PER_TOKEN)
        return len(self._tok.encode(text).ids)


def _download_in_background(data_dir) -> None:
    """Fetch tokenizer.json once, in a daemon thread. Never raises,
    never blocks a turn — a dead network just leaves the estimate
    in place until a restart retries."""
    key = str(data_dir)
    if key in _download_started:
        return
    _download_started.add(key)

    def _run() -> None:
        try:
            import httpx
            from tokenizers import Tokenizer

            proxy = (os.environ.get("HTTPS_PROXY")
                     or os.environ.get("https_proxy")
                     or os.environ.get("HTTP_PROXY")
                     or os.environ.get("http_proxy"))
            with httpx.Client(timeout=30, trust_env=False,
                              proxy=proxy or None) as client:
                r = client.get(TOKENIZER_URL, follow_redirects=True)
                r.raise_for_status()
                raw = r.content
            # Validate before caching: a bad file must never poison
            # the cache for every later start.
            Tokenizer.from_str(raw.decode("utf-8"))
            path = Path(data_dir) / TOKENIZER_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        except Exception:  # noqa: BLE001 — download is best-effort
            return

    threading.Thread(target=_run, daemon=True).start()


def _load_tokenizer(data_dir):
    """The Qwen3 tokenizer from the data-dir cache. When the file is
    missing, the download starts in the background and this returns
    None — the caller counts with the estimate this turn. Returns
    None on any failure. Never raises."""
    try:
        from tokenizers import Tokenizer
    except ImportError:
        return None
    path = Path(data_dir) / TOKENIZER_FILE
    if not path.exists():
        _download_in_background(data_dir)
        return None
    try:
        return Tokenizer.from_file(str(path))
    except Exception:  # noqa: BLE001 — corrupt cache, drop + estimate
        try:
            path.unlink()
        except OSError:
            pass
        return None


def get_counter(data_dir, model: str | None = None) -> TokenCounter:
    """The counter for this data dir and model. Never raises. An
    estimate counter is re-checked on every call, so a background
    download that landed mid-session is picked up by the next turn
    without a restart."""
    is_qwen = (model or "qwen3").strip().lower().startswith("qwen3")
    key = f"{data_dir}|{is_qwen}"
    cached = _cache.get(key)
    if cached is not None and cached.exact:
        return cached
    tok = None
    if is_qwen:
        try:
            tok = _load_tokenizer(data_dir)
        except Exception:  # noqa: BLE001 — never raise from a counter
            tok = None
    counter = TokenCounter(tok)
    _cache[key] = counter
    return counter
