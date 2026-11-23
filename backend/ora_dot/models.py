"""Ollama adapter — the model runtime. Local first, no cloud calls.

Default model is qwen3:8b (same as the harness). The model is reached over
plain HTTP on localhost:11434. No API keys, no auth headers — Ollama on the
user's own machine needs none.

Chat uses Ollama's /api/chat with native tool calling. If a model cannot do
tool calls, the agent loop still works: it treats the reply as plain text.
"""

import asyncio

import httpx

from .config import Settings


class OllamaError(RuntimeError):
    pass


class OllamaAdapter:
    def __init__(self, settings: Settings):
        self.base_url = settings.ollama_url
        self.model = settings.model
        self.timeout = settings.chat_timeout_seconds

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
        except Exception:
            return False

    def list_models(self) -> list[dict]:
        r = httpx.get(f"{self.base_url}/api/tags", timeout=10.0, trust_env=False)
        r.raise_for_status()
        return r.json().get("models", [])

    def has_model(self, name: str | None = None) -> bool:
        name = name or self.model
        try:
            return any(m.get("name", "").startswith(name) for m in self.list_models())
        except Exception:
            return False

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             model: str | None = None) -> dict:
        """One chat turn. Returns Ollama's message dict:
        {"role": "assistant", "content": "...", "tool_calls": [...]}.
        Raises OllamaError on any failure — the caller decides what to do.
        """
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
        }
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
        except Exception as e:  # noqa: BLE001 — any transport failure is an Ollama error
            raise OllamaError(f"Ollama request failed: {e}") from e
        if r.status_code != 200:
            raise OllamaError(f"Ollama chat failed: HTTP {r.status_code}: {r.text[:300]}")
        msg = r.json().get("message", {})
        if not isinstance(msg, dict):
            raise OllamaError(f"unexpected Ollama reply: {str(r.json())[:300]}")
        return msg

    async def achat(self, messages: list[dict], tools: list[dict] | None = None,
                    model: str | None = None) -> dict:
        """Async twin of chat() — same request, same errors.

        This is the call the cancellable agent loop awaits: when the
        awaiting task is cancelled, httpx closes the connection, which
        tells Ollama to stop generating. The sync chat() cannot be
        cancelled mid-flight, so it stays for callers that do not need
        Stop (smoke tests, one-shot scripts).
        """
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
        }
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
        except Exception as e:  # noqa: BLE001 — any transport failure is an Ollama error
            raise OllamaError(f"Ollama request failed: {e}") from e
        if r.status_code != 200:
            raise OllamaError(f"Ollama chat failed: HTTP {r.status_code}: {r.text[:300]}")
        msg = r.json().get("message", {})
        if not isinstance(msg, dict):
            raise OllamaError(f"unexpected Ollama reply: {str(r.json())[:300]}")
        return msg
