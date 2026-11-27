"""Windows Hello verification (Dot v2, lane F).

Why this module exists: on a shared PC a click on "Approve" is not
enough — anyone sitting at the machine can click it. Windows Hello
(biometric / PIN, via the OS prompt) proves the person at the
keyboard is the owner. This module is the ONLY place that talks to
the Windows Hello API, and it never sees, stores, or logs any
biometric data: the OS prompt returns a yes/no, and all Dot keeps is
a short-lived, single-use, random verification token in process
memory.

How it is wired:
- ``get_verifier()`` picks the platform verifier: on Windows, the
  real WinRT ``UserConsentVerifier`` (``winrt`` package, lazy
  import — it is Windows-only and is NOT in requirements.txt, so a
  Linux install never tries to import it); anywhere else, an
  ``UnavailableVerifier`` that always reports "not available".
- Tests (and only tests) inject a fake by setting
  ``app.state.hello_verifier`` — the API routes read that first.
  There is no environment-variable override that could silently
  auto-pass a check on a real machine.
- A successful check issues a one-time token (``VerificationStore``)
  bound to one scope (``approval`` / ``vault`` / ``wipe`` /
  ``recall`` / ``settings``), valid 120 seconds, consumed on first
  use. A token for one scope can never authorise another, and a
  reused token fails.
- The protection itself is opt-in per setting (preferences keys
  ``hello_approvals`` / ``hello_vault`` / ``recall_opt_in``, "1"/"0",
  default off): a machine without Hello must still work, and turning
  the protection on is refused while Hello is unavailable — otherwise
  the user would lock themselves out of every approval with no way
  back. When the setting is ON and Hello is unavailable, actions
  fail CLOSED (refused, never silently approved).

What this module does NOT do: no custom biometric code, no secrets
in code, no fallback PIN of Dot's own, no "remember me". If the OS
says no, Dot says no.
"""

import secrets
import sys
import threading
import time
from dataclasses import dataclass, field

# How long a successful Hello check authorises one action.
TOKEN_TTL_SECONDS = 120
# How long the vault stays unlocked after a Hello check.
VAULT_UNLOCK_SECONDS = 15 * 60

HELLO_SCOPES = ("approval", "vault", "wipe", "recall", "settings")

# Preference keys (preferences table, via profile.get_preference).
PREF_HELLO_APPROVALS = "hello_approvals"
PREF_HELLO_VAULT = "hello_vault"
PREF_RECALL_OPT_IN = "recall_opt_in"


@dataclass
class VerifyResult:
    """The outcome of one OS prompt. ``ok`` is the only thing that
    ever authorises anything; ``reason`` is a short machine-readable
    word (``verified`` / ``cancelled`` / ``failed`` / ``unavailable``)
    and ``detail`` is the plain sentence the UI shows."""
    ok: bool
    reason: str
    detail: str


class HelloVerifier:
    """Interface every verifier implements. ``available()`` says
    whether this machine can show a Hello prompt at all."""

    def available(self) -> bool:
        return False

    def available_reason(self) -> str:
        return "Windows Hello is not available on this PC."

    def verify(self, message: str) -> VerifyResult:
        return VerifyResult(False, "unavailable", self.available_reason())


class UnavailableVerifier(HelloVerifier):
    """The verifier for every non-Windows machine (and for a Windows
    machine whose WinRT stack cannot be reached): every check fails
    closed with a plain reason, never a silent pass."""

    def __init__(self, reason: str | None = None):
        if reason is None:
            if sys.platform == "win32":
                reason = ("Windows Hello is not available on this PC — "
                          "the Windows Hello API could not be reached.")
            else:
                reason = ("Windows Hello is not available on this PC — "
                          "this is not Windows, so there is no Hello "
                          "prompt to show.")
        self._reason = reason

    def available_reason(self) -> str:
        return self._reason


def _map_winrt_result(result_name: str) -> VerifyResult:
    """Pure mapping from a UserConsentVerificationResult name to a
    VerifyResult. Kept separate from the WinRT call so tests can
    prove every OS outcome maps correctly without Windows."""
    if result_name == "Verified":
        return VerifyResult(True, "verified",
                            "Windows Hello check passed.")
    if result_name == "Canceled":
        return VerifyResult(False, "cancelled",
                            "Windows Hello check was cancelled — "
                            "nothing was approved.")
    if result_name == "RetriesExhausted":
        return VerifyResult(False, "failed",
                            "Windows Hello check failed too many times — "
                            "nothing was approved.")
    if result_name == "DeviceNotPresent":
        return VerifyResult(False, "unavailable",
                            "Windows Hello is not available on this PC — "
                            "no biometric device or PIN is set up.")
    if result_name == "NotConfiguredForUser":
        return VerifyResult(False, "unavailable",
                            "Windows Hello is not set up for this user — "
                            "set up a PIN or fingerprint in Windows "
                            "Settings first.")
    if result_name == "DisabledByPolicy":
        return VerifyResult(False, "unavailable",
                            "Windows Hello is disabled by policy on "
                            "this PC.")
    return VerifyResult(False, "failed",
                        f"Windows Hello check did not pass ({result_name}).")


class WindowsHelloVerifier(HelloVerifier):
    """The real verifier: Windows.Security.Credentials.UI.
    UserConsentVerifier — the OS prompt, no custom biometric code.

    The ``winrt`` package is imported lazily (Windows-only); if the
    import fails the verifier reports unavailable instead of raising.
    The WinRT async call runs on its own thread with a 120-second
    timeout, so a user who walks away from the prompt does not hang
    the server forever.
    """

    def __init__(self):
        self._import_error: str | None = None
        try:
            import winrt.windows.security.credentials.ui as _ui  # noqa: F401
        except Exception as e:  # noqa: BLE001 — any import failure
            self._import_error = str(e)

    def available(self) -> bool:
        return self._import_error is None

    def available_reason(self) -> str:
        if self._import_error is None:
            return "Windows Hello is available on this PC."
        return ("Windows Hello is not available on this PC — the "
                f"Windows Hello API could not be loaded ({self._import_error}).")

    def verify(self, message: str) -> VerifyResult:
        if not self.available():
            return VerifyResult(False, "unavailable", self.available_reason())
        try:
            import asyncio
            import winrt.windows.security.credentials.ui as ui
        except Exception as e:  # noqa: BLE001
            return VerifyResult(False, "unavailable",
                                "Windows Hello is not available on this PC — "
                                f"the Windows Hello API could not be loaded ({e}).")
        result_holder: dict = {}

        async def _run():
            op = ui.UserConsentVerifier.request_verification_async(message)
            result_holder["result"] = await op

        def _thread():
            try:
                asyncio.run(asyncio.wait_for(_run(), timeout=120))
            except Exception as e:  # noqa: BLE001 — timeout / COM error
                result_holder["error"] = e

        worker = threading.Thread(target=_thread, daemon=True)
        worker.start()
        worker.join(timeout=130)
        if "error" in result_holder:
            return VerifyResult(False, "failed",
                                "Windows Hello check could not run — "
                                f"{result_holder['error']}. Nothing was approved.")
        if "result" not in result_holder:
            return VerifyResult(False, "failed",
                                "Windows Hello check timed out — "
                                "nothing was approved.")
        return _map_winrt_result(str(result_holder["result"]))


_verifier: HelloVerifier | None = None
_verifier_lock = threading.Lock()


def get_verifier() -> HelloVerifier:
    """The platform verifier, built once. Windows gets the real
    WinRT verifier; anything else gets the unavailable one."""
    global _verifier
    with _verifier_lock:
        if _verifier is None:
            if sys.platform == "win32":
                candidate = WindowsHelloVerifier()
                _verifier = candidate if candidate.available() else \
                    UnavailableVerifier(candidate.available_reason())
            else:
                _verifier = UnavailableVerifier()
        return _verifier


def reset_verifier_for_tests() -> None:
    """Tests only: drop the cached verifier so get_verifier() picks
    it up again. Never used by the app itself."""
    global _verifier
    with _verifier_lock:
        _verifier = None


# --- one-time verification tokens -------------------------------------------
# A successful Hello check is worth exactly one action: the token is
# random, bound to one scope, expires after TOKEN_TTL_SECONDS, and is
# deleted the first time it is used — a stolen or replayed token is
# useless. Tokens live in process memory only; a restart voids them.

@dataclass
class _Token:
    scope: str
    expires_at: float


class VerificationStore:
    """In-memory single-use tokens. One store per process (the app
    keeps one on app.state); tests build their own."""

    def __init__(self):
        self._tokens: dict[str, _Token] = {}
        self._lock = threading.Lock()

    def issue(self, scope: str, ttl_seconds: int = TOKEN_TTL_SECONDS) -> str:
        if scope not in HELLO_SCOPES:
            raise ValueError(f"unknown hello scope: {scope}")
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = _Token(
                scope=scope, expires_at=time.monotonic() + ttl_seconds)
        return token

    def consume(self, token: str | None, scope: str) -> bool:
        """True only for a live, unused token of the right scope.
        Consumes it either way — a wrong-scope or expired token is
        deleted, never left to be retried."""
        if not token:
            return False
        with self._lock:
            entry = self._tokens.pop(token, None)
        if entry is None or entry.scope != scope:
            return False
        if time.monotonic() > entry.expires_at:
            return False
        return True

    def purge_expired(self) -> None:
        now = time.monotonic()
        with self._lock:
            stale = [t for t, e in self._tokens.items()
                     if e.expires_at <= now]
            for t in stale:
                del self._tokens[t]


# --- vault unlock ------------------------------------------------------------
# When hello_vault is on, the vault is locked until a Hello check
# passes. The unlock is process memory only (an expiry timestamp, not
# a persisted flag): a restart locks the vault again.

@dataclass
class VaultUnlock:
    unlocked_until: float = 0.0

    def is_unlocked(self) -> bool:
        return time.monotonic() < self.unlocked_until

    def unlock(self, seconds: int = VAULT_UNLOCK_SECONDS) -> None:
        self.unlocked_until = time.monotonic() + seconds

    def lock(self) -> None:
        self.unlocked_until = 0.0


# --- preference helpers ------------------------------------------------------

def hello_required(db, key: str) -> bool:
    """Is the Hello protection switched on for this key? Default off:
    a machine without Hello must still work until the owner turns
    it on in Settings."""
    from . import profile

    return profile.get_preference(db, key, "0") == "1"


def set_hello_preference(db, key: str, enabled: bool) -> None:
    from . import profile

    profile.set_preference(db, key, "1" if enabled else "0")


def vault_unlock_state(app_state) -> VaultUnlock:
    """The process-wide vault unlock, created on first use."""
    unlock = getattr(app_state, "vault_unlock", None)
    if unlock is None:
        unlock = VaultUnlock()
        app_state.vault_unlock = unlock
    return unlock


def verification_store(app_state) -> VerificationStore:
    """The process-wide one-time-token store, created on first use."""
    store = getattr(app_state, "hello_tokens", None)
    if store is None:
        store = VerificationStore()
        app_state.hello_tokens = store
    return store


def app_verifier(app_state) -> HelloVerifier:
    """The verifier for this app: an injected test fake wins, else
    the platform verifier."""
    injected = getattr(app_state, "hello_verifier", None)
    return injected if injected is not None else get_verifier()
