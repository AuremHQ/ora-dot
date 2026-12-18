"""Ollama adapter — the model runtime. Local first, no cloud calls.

Default model is qwen3:8b (same as the harness). The model is reached over
plain HTTP on localhost:11434. No API keys, no auth headers — Ollama on the
user's own machine needs none.

Chat uses Ollama's /api/chat with native tool calling. If a model cannot do
tool calls, the agent loop still works: it treats the reply as plain text.

Tool-calling honesty (v2 item 15.7): Dot only ever runs a tool when
Ollama's /api/chat reply contains a ``tool_calls`` entry. Dot NEVER
parses a tool call out of the model's prose — if the model answers in
text, no tool ran, whatever the text claims. ``last_tool_call_mode``
records, per call, whether the reply carried Ollama tool calls
("ollama-tool-calls") or was prose only ("prose-only"), so the run
result can show what actually ran instead of what the reply says ran.

Model integrity (v2 item 9.10): before every chat call, the adapter
checks the model's manifest digest against the user's pin (see
model_integrity.py). A pinned model whose digest no longer matches
refuses to load — OllamaError, no reply, no silent fallback.
"""

import asyncio
import json

import httpx

from . import model_integrity
from .config import Settings

# HOUSE RULE 1 — TEMP LOCK (Teji, 2026-11-26, in-house rule, all
# circumstances). The sampling is pinned HERE, in the model-call
# path, and nowhere else: temperature 0 (greedy, deterministic),
# top_p pinned to 1.0. It is a module constant on purpose — NOT a
# setting, NOT an env var, NOT per-turn: no caller, skill, or retry
# may change it, including the repeat-detection retry (which varies
# its instruction instead). Temp 0 reduces variance; it does NOT by
# itself guarantee zero hallucination — the claim guardrail in
# agent.py is the real enforcement.
SAMPLING_OPTIONS = {"temperature": 0, "top_p": 1.0}
# Keep the model loaded between turns (10 minutes) so a reply does
# not pay a cold model load every time; and a context window big
# enough for the capped history the agent sends (agent.py caps the
# injected history, so the prompt stays inside this window).
KEEP_ALIVE = "30m"
NUM_CTX = 16384



def needs_continuation(msg: dict) -> bool:
    """True when Ollama cut the reply at the context wall
    (done_reason="length") and there is prose to continue.
    Tool calls are never continued — a cut tool call must not be
    guessed at; the agent loop handles those as before."""
    return bool(
        isinstance(msg, dict)
        and msg.get("done_reason") == "length"
        and str(msg.get("content") or "").strip()
        and not msg.get("tool_calls"))

class OllamaError(RuntimeError):
    pass


def _timing_fields(chunk: dict) -> dict:
    """The timing numbers Ollama puts on its final chunk."""
    keys = ("load_duration", "prompt_eval_duration", "prompt_eval_count",
            "eval_duration", "eval_count", "total_duration")
    return {k: chunk[k] for k in keys if k in chunk}


class OllamaAdapter:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = settings.ollama_url
        self.model = settings.model
        self.timeout = settings.chat_timeout_seconds
        # Honesty record for the last chat call: "ollama-tool-calls"
        # when Ollama's reply carried tool_calls, "prose-only" when
        # it did not. Set by chat()/achat() on every call.
        self.last_tool_call_mode: str | None = None
        # Ollama's timing numbers for the last streamed call (model
        # load, prompt eval, generation), read by turn_timing.
        self.last_stats: dict | None = None
        # Lane A: the context window and GPU layers come from settings
        # (env ORA_DOT_NUM_CTX / ORA_DOT_NUM_GPU), defaulting to the
        # module constants below. NUM_CTX stays the default so the
        # temp-lock payload test's 8192 still holds.
        self.num_ctx = getattr(settings, "num_ctx", NUM_CTX)
        self.num_gpu = getattr(settings, "num_gpu", -1)
        self.keep_alive = getattr(settings, "keep_alive", KEEP_ALIVE)
        # Producer-only output cap (sentinel fast lane sets it on
        # its own adapter instance); chat default None = payload
        # bilkul purana, temp lock untouched.
        self.num_predict = None
        # Producer-only think switch (sentinel fast lane sets
        # False on its own adapter instance); chat default None
        # = payload me "think" key hi nahi, purana behaviour.
        self.think = None

    def verify_model(self, name: str | None = None) -> dict:
        """The integrity verdict for one model (see model_integrity)."""
        return model_integrity.verify_model(
            self.settings, self, name or self.model)

    def num_ctx_for(self, model: str | None = None,
                    parameter_size: str | None = None) -> int:
        """The context window for one model (Part E G28) — the
        per-model value from settings, not the one global constant."""
        settings = getattr(self, "settings", None)
        if settings is not None and hasattr(settings, "num_ctx_for"):
            return settings.num_ctx_for(model or self.model,
                                        parameter_size)
        return self.num_ctx

    def _request_options(self, model: str | None = None) -> dict:
        """Per-request model options. num_ctx and num_gpu live HERE:
        Ollama reads them ONLY from the `options` object — a
        top-level num_ctx in the request body is ignored by the
        server, so the truthfulness lane's top-level value never
        took effect. The temp lock is untouched: temperature 0 /
        top_p 1.0 always, exactly as pinned. num_gpu is sent only
        when the user picked something other than Auto (-1):
        0 = CPU only, 999 = all layers on the GPU. num_ctx is the
        PER-MODEL value (Part E G28): the model actually asked for
        decides its window.
        """
        options = dict(SAMPLING_OPTIONS)
        options["num_ctx"] = self.num_ctx_for(model)
        if getattr(self, "num_predict", None):
            options["num_predict"] = int(self.num_predict)
        if self.num_gpu is not None and self.num_gpu >= 0:
            options["num_gpu"] = self.num_gpu
        # Second window CPU model: cap its threads so it does not
        # thrash every core against the big main model (measured
        # 2026-12-18: uncapped parallel CPU generation crawled).
        num_thread = getattr(self, "num_thread", None)
        if num_thread:
            options["num_thread"] = int(num_thread)
        return options

    def is_available(self) -> bool:
        """True only for a real Ollama server. The harness test suite runs a
        FakeOllama stub on port 11434 that answers /api/tags — it reports
        version "0.0.0-fake", so the version string is the tell."""
        try:
            # trust_env=False: the sandbox sets proxy vars that break httpx
            # with "Invalid port" — Ollama is on localhost, no proxy applies.
            r = httpx.get(f"{self.base_url}/api/version", timeout=5.0, trust_env=False)
            if r.status_code != 200:
                return False
            version = str(r.json().get("version", ""))
            return "fake" not in version.lower()
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    def list_models(self) -> list[dict]:
        r = httpx.get(f"{self.base_url}/api/tags", timeout=10.0, trust_env=False)
        r.raise_for_status()
        return r.json().get("models", [])

    def ps(self) -> list[dict]:
        """Models currently loaded in Ollama (GET /api/ps): each has
        name, size, size_vram and context. Never raises — the GPU
        indicator must not break the UI when Ollama is down; it
        just reports nothing loaded."""
        try:
            r = httpx.get(f"{self.base_url}/api/ps", timeout=5.0, trust_env=False)
            if r.status_code != 200:
                return []
            models = r.json().get("models", [])
            return models if isinstance(models, list) else []
        except (httpx.HTTPError, ValueError, AttributeError):
            return []

    def has_model(self, name: str | None = None) -> bool:
        # Exact match only: "qwen3:4b" must NOT match an installed
        # "qwen3:4b-instruct" (the old startswith did).
        name = name or self.model
        try:
            return any(m.get("name", "") == name
                       for m in self.list_models())
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    def model_capabilities(self, name: str | None = None) -> list[str] | None:
        """What Ollama says one model can do (POST /api/show).

        Returns the capabilities list — ["completion"] (plus
        "tools"/"thinking" when the model has them) for a chat model,
        ["embedding"] for an embedding model like nomic-embed-text —
        or None when Ollama cannot answer: the model is unknown,
        /api/show failed, or the reply carries no capabilities.
        Never raises: callers treat None as "unknown" and proceed, so
        a show failure can never break the model list or a switch.
        """
        name = name or self.model
        try:
            r = httpx.post(f"{self.base_url}/api/show",
                           json={"name": name},
                           timeout=10.0, trust_env=False)
            if r.status_code != 200:
                return None
            caps = r.json().get("capabilities")
            return list(caps) if isinstance(caps, list) else None
        except Exception:  # noqa: BLE001 — Ollama down is a normal state
            return None

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             model: str | None = None) -> dict:
        """One chat turn. Returns Ollama's message dict:
        {"role": "assistant", "content": "...", "tool_calls": [...]}.
        Raises OllamaError on any failure — the caller decides what to do.
        """
        # Integrity first: a pinned model whose files changed refuses
        # to load (model_integrity raises OllamaError). No pin means
        # no check — the model loads as before.
        model_integrity.require_verified(
            self.settings, self, model or self.model)
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "options": self._request_options(model or self.model),
            "keep_alive": self.keep_alive,
        }
        if getattr(self, "think", None) is not None:
            payload["think"] = bool(self.think)
        if tools:
            payload["tools"] = tools
        try:
            r = httpx.post(
                f"{self.base_url}/api/chat", json=payload,
                timeout=self.timeout, trust_env=False,
            )
        except httpx.ConnectError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama chat timed out after {self.timeout}s") from e
        except Exception as e:
            raise OllamaError(f"Ollama request failed: {e}") from e
        if r.status_code != 200:
            raise OllamaError(f"Ollama chat failed: HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        msg = body.get("message", {})
        if not isinstance(msg, dict):
            raise OllamaError(f"unexpected Ollama reply: {str(body)[:300]}")
        if body.get("done_reason"):
            msg["done_reason"] = body["done_reason"]
        # Honesty: record how this reply's tool calls were produced.
        # Tool calls come ONLY from Ollama's tool_calls field — never
        # parsed out of prose.
        self.last_tool_call_mode = (
            "ollama-tool-calls" if msg.get("tool_calls") else "prose-only")
        return msg

    async def achat_stream(self, messages: list[dict],
                           tools: list[dict] | None = None,
                           model: str | None = None):
        """Stream one chat turn, yielding the accumulated message
        after every chunk: {"role", "content", "tool_calls", "done"}.

        House rule 4 (fast replies): the first chunk arrives as soon
        as the model emits its first token, instead of after the whole
        reply. The agent loop feeds the running text into
        run.partial_reply, and the UI polls it — so the user sees the
        answer forming instead of waiting for the full turn. The final
        yield has done=True and the complete message (tool calls
        included, when the model made any). Same temp lock, same
        options as the non-streaming calls.
        """
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": True,
            "options": self._request_options(model or self.model),
            "keep_alive": self.keep_alive,
        }
        if getattr(self, "think", None) is not None:
            payload["think"] = bool(self.think)
        if tools:
            payload["tools"] = tools
        content = ""
        tool_calls: list[dict] = []
        # Ollama's own timing numbers for THIS call (turn_timing.py);
        # cleared first so a failed call never reports the last one's.
        self.last_stats = None
        try:
            async with httpx.AsyncClient(trust_env=False,
                                         timeout=self.timeout) as client, client.stream(
                    "POST", f"{self.base_url}/api/chat",
                    json=payload) as r:
                if r.status_code != 200:
                    body = await r.aread()
                    raise OllamaError(
                        f"Ollama chat failed: HTTP {r.status_code}: "
                        f"{body[:300]!r}")
                async for line in r.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except ValueError:
                        continue
                    msg = chunk.get("message") or {}
                    content += str(msg.get("content") or "")
                    if msg.get("tool_calls"):
                        tool_calls = list(msg["tool_calls"])
                    if chunk.get("done"):
                        self.last_stats = _timing_fields(chunk)
                    yield {"role": "assistant", "content": content,
                           "tool_calls": tool_calls,
                           "done_reason": chunk.get("done_reason"),
                           "done": bool(chunk.get("done"))}
                    if chunk.get("done"):
                        return
        except asyncio.CancelledError:
            raise
        except httpx.ConnectError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama chat timed out after {self.timeout}s") from e
        except OllamaError:
            raise
        except Exception as e:
            raise OllamaError(f"Ollama request failed: {e}") from e

    async def achat(self, messages: list[dict], tools: list[dict] | None = None,
                    model: str | None = None) -> dict:
        """Async twin of chat() — same request, same errors.

        This is the call the cancellable agent loop awaits: when the
        awaiting task is cancelled, httpx closes the connection, which
        tells Ollama to stop generating. The sync chat() cannot be
        cancelled mid-flight, so it stays for callers that do not need
        Stop (smoke tests, one-shot scripts).
        """
        # Integrity first, same as chat(): a tampered pinned model
        # refuses to load.
        model_integrity.require_verified(
            self.settings, self, model or self.model)
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "options": self._request_options(model or self.model),
            "keep_alive": self.keep_alive,
        }
        if getattr(self, "think", None) is not None:
            payload["think"] = bool(self.think)
        if tools:
            payload["tools"] = tools
        try:
            # One client per call, like the sync path (httpx.post builds
            # one internally). No shared client to leak across runs.
            async with httpx.AsyncClient(trust_env=False,
                                         timeout=self.timeout) as client:
                r = await client.post(f"{self.base_url}/api/chat", json=payload)
        except asyncio.CancelledError:
            raise
        except httpx.ConnectError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama chat timed out after {self.timeout}s") from e
        except Exception as e:
            raise OllamaError(f"Ollama request failed: {e}") from e
        if r.status_code != 200:
            raise OllamaError(f"Ollama chat failed: HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        msg = body.get("message", {})
        if not isinstance(msg, dict):
            raise OllamaError(f"unexpected Ollama reply: {str(body)[:300]}")
        if body.get("done_reason"):
            msg["done_reason"] = body["done_reason"]
        self.last_tool_call_mode = (
            "ollama-tool-calls" if msg.get("tool_calls") else "prose-only")
        return msg


def warm_model(settings: Settings) -> bool:
    """Load the model into memory now (an empty generate with
    keep_alive), so the user's first message does not pay the load.
    Best effort: any failure returns False and never raises."""
    try:
        r = httpx.post(
            f"{settings.ollama_url}/api/generate",
            json={"model": settings.model, "prompt": "",
                  "stream": False,
                  "keep_alive": getattr(settings, "keep_alive", KEEP_ALIVE)},
            timeout=180.0, trust_env=False)
        return getattr(r, "status_code", 0) == 200
    except Exception:  # noqa: BLE001 — a warm-up must never hurt startup
        return False
