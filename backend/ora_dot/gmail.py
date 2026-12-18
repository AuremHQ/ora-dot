"""Gmail connector (Dot v2, lane G — item 8.1, the first connector).

The user connects their OWN Google account. The flow:

1. Teji (or the user) creates a Google Cloud **desktop-app** OAuth
   client once and puts its id + secret in the environment (or
   ``local.env``): ``ORA_DOT_GOOGLE_CLIENT_ID`` /
   ``ORA_DOT_GOOGLE_CLIENT_SECRET``. Without them Gmail reports
   ``not_configured`` with the exact setup steps — it never fails
   silently and never asks for a Google password in chat.
2. The Connectors pane shows a **card** with a button that opens
   Google's own sign-in page (loopback redirect to this PC). The
   user signs in to Google there — Dot never sees the password.
3. Google returns a code to ``/api/connectors/gmail/callback``;
   Dot exchanges it (PKCE, S256) and stores the tokens **encrypted**
   (vault Fernet key, table ``connector_tokens``) — never in code,
   never in a log, never in an API response.

Scopes are least-privilege for what Dot does: read-only mail,
compose (drafts), send. No full ``gmail.modify``.

Sending is a sensitive action under Permission Model v2: the chat
tool ``gmail_send`` and the pane's Send button both go through the
approval gate — Dot NEVER sends an email without the user's explicit
approval for that exact send (to + subject on the card). Reads
(search / read) run at once inside a user request, like any read.

Live Gmail needs Teji's Google sign-in, which this build cannot do:
the live path is exercised here only against a fake transport in
tests (see tests/test_mcp_connectors.py). The exact live-test steps
are in docs/mcp-gmail-local-api.md.

Outlook/IMAP (8.3) and Google Calendar (8.2) are follow-ups: they
plug into the same shape — see connectors.py.
"""

import base64
import hashlib
import json
import secrets
import time
from email.message import EmailMessage
from pathlib import Path

import httpx

from . import vault
from .config import Settings
from .database import Database

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://gmail.googleapis.com/gmail/v1"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
]
CONNECTOR = "gmail"
_STATE_TTL_SECONDS = 600
_TOKEN_LEEWAY_SECONDS = 60

# One-time OAuth states: state -> {verifier, created_at}. In-memory
# only (single-process desktop app); a restart invalidates a pending
# connect, which is the safe direction.
_PENDING: dict[str, dict] = {}

# Test hook (tests only): a fake Gmail transport. When set, the
# service skips real token loading and talks to the fake instead —
# no network, no Google account. Never set in production code.
_FAKE_TRANSPORT = None


def set_fake_transport(transport) -> None:
    global _FAKE_TRANSPORT
    _FAKE_TRANSPORT = transport


def clear_fake_transport() -> None:
    global _FAKE_TRANSPORT
    _FAKE_TRANSPORT = None


def _redirect_uri(settings: Settings) -> str:
    return (f"http://127.0.0.1:{settings.port}"
            f"/api/connectors/gmail/callback")


def is_configured(settings: Settings) -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def setup_steps(settings: Settings) -> list[str]:
    return [
        ("Create a Google Cloud project at console.cloud.google.com, "
        "enable the Gmail API."),
        ("Create OAuth credentials (Desktop app) and copy the client ID "
        "and client secret."),
        ("Put them in this PC's environment or local.env as "
        "ORA_DOT_GOOGLE_CLIENT_ID and ORA_DOT_GOOGLE_CLIENT_SECRET, "
        "then restart Dot."),
        ("Come back here and press Connect — Google's own sign-in page "
        "opens; Dot never sees your Google password."),
    ]


def status(settings: Settings, db: Database) -> dict:
    """Public Gmail status — account + expiry only, never a token."""
    row = db.query_one(
        "SELECT account_email, scopes, token_expires_at FROM "
        "connector_tokens WHERE connector = ?", (CONNECTOR,))
    return {
        "connector": CONNECTOR,
        "configured": is_configured(settings),
        "connected": row is not None,
        "account": row["account_email"] if row else None,
        "scopes": json.loads(row["scopes"]) if row and row["scopes"] else [],
        "token_expires_at": row["token_expires_at"] if row else None,
        "setup_steps": [] if is_configured(settings) else setup_steps(settings),
    }


def start_connect(settings: Settings) -> dict:
    """Begin OAuth: return Google's auth URL (PKCE, one-time state)."""
    if not is_configured(settings):
        return {"ok": False, "error": "gmail_not_configured",
                "setup_steps": setup_steps(settings)}
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(32)
    _PENDING[state] = {"verifier": verifier, "at": time.time()}
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _redirect_uri(settings),
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    query = httpx.QueryParams(params)
    return {"ok": True, "auth_url": f"{AUTH_URL}?{query}",
            "state": state,
            "note": "Sign in on Google's own page. Dot never sees "
                    "your Google password."}


def finish_connect(settings: Settings, db: Database, code: str,
                   state: str) -> dict:
    """Exchange the OAuth code for tokens and store them encrypted."""
    pending = _PENDING.pop(state, None)
    if pending is None:
        return {"ok": False,
                "error": "unknown or expired sign-in — press Connect again"}
    if time.time() - pending["at"] > _STATE_TTL_SECONDS:
        return {"ok": False,
                "error": "sign-in expired — press Connect again"}
    if not code:
        return {"ok": False, "error": "Google sent no code"}
    try:
        resp = httpx.post(TOKEN_URL, data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "code": code,
            "code_verifier": pending["verifier"],
            "grant_type": "authorization_code",
            "redirect_uri": _redirect_uri(settings),
        }, timeout=30)
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"could not reach Google: {e}"}
    if resp.status_code >= 400:
        return {"ok": False,
                "error": f"Google refused the sign-in (HTTP {resp.status_code})"}
    tokens = resp.json()
    if not tokens.get("access_token"):
        return {"ok": False, "error": "Google sent no access token"}
    account = _fetch_account(tokens["access_token"])
    _store_tokens(settings, db, account, tokens)
    return {"ok": True, "connected": True, "account": account}


def _fetch_account(access_token: str) -> str | None:
    try:
        resp = httpx.get(PROFILE_URL, headers={
            "Authorization": f"Bearer {access_token}"}, timeout=30)
        if resp.status_code == 200:
            return resp.json().get("emailAddress")
    except httpx.HTTPError:
        pass
    return None


def _store_tokens(settings: Settings, db: Database, account: str | None,
                  tokens: dict) -> None:
    data_dir = Path(settings.data_dir)
    access_enc = vault.encrypt_secret(data_dir, tokens["access_token"])
    refresh_enc = (vault.encrypt_secret(data_dir, tokens["refresh_token"])
                   if tokens.get("refresh_token") else None)
    expires_at = int(time.time()) + int(tokens.get("expires_in", 3600))
    existing = db.query_one(
        "SELECT id, refresh_token_enc FROM connector_tokens "
        "WHERE connector = ?", (CONNECTOR,))
    # Google only sends a refresh token on the first consent — keep
    # the old one when a refresh does not return a new one.
    if refresh_enc is None and existing is not None:
        refresh_enc = existing["refresh_token_enc"]
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    if existing is None:
        db.execute(
            "INSERT INTO connector_tokens (connector, account_email, "
            "access_token_enc, refresh_token_enc, token_expires_at, "
            "scopes, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (CONNECTOR, account or "", access_enc, refresh_enc or "",
             expires_at, json.dumps(SCOPES), now))
    else:
        db.execute(
            "UPDATE connector_tokens SET account_email = ?, "
            "access_token_enc = ?, refresh_token_enc = ?, "
            "token_expires_at = ?, scopes = ?, updated_at = ? "
            "WHERE connector = ?",
            (account or "", access_enc, refresh_enc or "", expires_at,
             json.dumps(SCOPES), now, CONNECTOR))


def _load_tokens(settings: Settings, db: Database) -> dict | None:
    row = db.query_one(
        "SELECT * FROM connector_tokens WHERE connector = ?", (CONNECTOR,))
    if row is None:
        return None
    data_dir = Path(settings.data_dir)
    try:
        access = vault.decrypt_secret(data_dir, row["access_token_enc"])
        refresh = (vault.decrypt_secret(data_dir, row["refresh_token_enc"])
                   if row["refresh_token_enc"] else None)
    except ValueError:
        return None
    return {"access_token": access, "refresh_token": refresh,
            "expires_at": row["token_expires_at"],
            "account": row["account_email"]}


def disconnect(settings: Settings, db: Database, *,
               confirm: bool = False, confirm_again: bool = False) -> dict:
    """Forget the Gmail connection (delete stored tokens). Deleting
    under v2 rule 4 needs two confirmations."""
    if not (confirm and confirm_again):
        return {"ok": False,
                "error": "disconnecting Gmail needs two confirmations — "
                         "confirm once, then confirm again ('are you sure?')"}
    db.execute("DELETE FROM connector_tokens WHERE connector = ?",
               (CONNECTOR,))
    return {"ok": True, "disconnected": CONNECTOR}


class _HttpxTransport:
    """The real Gmail transport: one httpx call per request."""

    def request(self, method: str, url: str, headers: dict,
                payload: dict | None) -> tuple[int, dict]:
        try:
            resp = httpx.request(method, url, headers=headers,
                                 json=payload, timeout=30)
        except httpx.HTTPError as e:
            raise ConnectionError(f"could not reach Gmail: {e}") from e
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:500]}
        return resp.status_code, data


def _raw_message(to: str, subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body or "")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def _header(headers: list, name: str) -> str:
    for h in headers or []:
        if str(h.get("name", "")).lower() == name.lower():
            return str(h.get("value", ""))
    return ""


def _body_text(payload: dict) -> str:
    """Best plain-text body from a Gmail message payload."""
    if not isinstance(payload, dict):
        return ""
    mime = payload.get("mimeType", "")
    if mime == "text/plain":
        data = (payload.get("body") or {}).get("data", "")
        try:
            return base64.urlsafe_b64decode(data + "==").decode(
                "utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — undecodable body is empty
            return ""
    for part in payload.get("parts") or []:
        if part.get("mimeType") == "text/plain":
            return _body_text(part)
    for part in payload.get("parts") or []:
        text = _body_text(part)
        if text:
            return text
    return ""


class GmailService:
    """Gmail calls for one (settings, db). ``transport`` is injected
    by tests; production always uses the httpx transport + the stored
    encrypted tokens. Every method returns {"ok": ...} — never raises
    for a Gmail-side failure."""

    def __init__(self, settings: Settings, db: Database,
                 transport=None):
        self._settings = settings
        self._db = db
        self._transport = transport or _FAKE_TRANSPORT or _HttpxTransport()

    def _auth_headers(self) -> dict | tuple[dict, dict]:
        """Authorisation headers, refreshing the token when needed.

        Returns headers, or ({"ok": False, "error": ...}) when Gmail
        is not connected. The fake transport (tests) skips tokens.
        """
        if _FAKE_TRANSPORT is not None and self._transport is _FAKE_TRANSPORT:
            return {"Authorization": "Bearer fake-test-token"}
        tokens = _load_tokens(self._settings, self._db)
        if tokens is None:
            return {"ok": False,
                    "error": "gmail not connected — connect your Google "
                             "account in the Connectors pane first"}
        if tokens["expires_at"] and tokens["expires_at"] - _TOKEN_LEEWAY_SECONDS <= int(time.time()):
            refreshed = self._refresh(tokens)
            if refreshed is not None:
                tokens = refreshed
            else:
                return {"ok": False,
                        "error": "Gmail sign-in expired — reconnect in "
                                 "the Connectors pane"}
        return {"Authorization": f"Bearer {tokens['access_token']}"}

    def _refresh(self, tokens: dict) -> dict | None:
        if not tokens.get("refresh_token"):
            return None
        try:
            resp = httpx.post(TOKEN_URL, data={
                "client_id": self._settings.google_client_id,
                "client_secret": self._settings.google_client_secret,
                "refresh_token": tokens["refresh_token"],
                "grant_type": "refresh_token",
            }, timeout=30)
        except httpx.HTTPError:
            return None
        if resp.status_code >= 400:
            return None
        _store_tokens(self._settings, self._db, tokens.get("account"),
                      resp.json())
        return _load_tokens(self._settings, self._db)

    def _call(self, method: str, path: str,
              payload: dict | None = None,
              params: dict | None = None) -> dict:
        headers = self._auth_headers()
        if isinstance(headers, dict) and headers.get("ok") is False:
            return headers
        url = f"{API_BASE}{path}"
        if params:
            url += "?" + str(httpx.QueryParams(params))
        try:
            code, data = self._transport.request(
                method, url, headers, payload)
        except ConnectionError as e:
            return {"ok": False, "error": str(e)}
        if code == 401 and _FAKE_TRANSPORT is None:
            # Token died mid-call: refresh once and retry once.
            tokens = _load_tokens(self._settings, self._db)
            refreshed = self._refresh(tokens) if tokens else None
            if refreshed is None:
                return {"ok": False,
                        "error": "Gmail sign-in expired — reconnect in "
                                 "the Connectors pane"}
            headers = {"Authorization": f"Bearer {refreshed['access_token']}"}
            try:
                code, data = self._transport.request(
                    method, url, headers, payload)
            except ConnectionError as e:
                return {"ok": False, "error": str(e)}
        if code >= 400:
            detail = data.get("error", {}).get("message", "") if isinstance(
                data.get("error"), dict) else str(data)[:300]
            return {"ok": False,
                    "error": f"Gmail refused (HTTP {code}): {detail}"}
        return {"ok": True, "data": data}

    def search(self, query: str, max_results: int = 10) -> dict:
        """Search mail. Returns [{id, subject, from, date, snippet}]."""
        query = (query or "").strip()
        if not query:
            return {"ok": False, "error": "search needs a query"}
        listed = self._call("GET", "/users/me/messages",
                            params={"q": query, "maxResults": max(1, min(25, max_results))})
        if not listed.get("ok"):
            return listed
        out = []
        for item in (listed["data"].get("messages") or []):
            got = self._call("GET", f"/users/me/messages/{item['id']}",
                             params={"format": "metadata",
                                     "metadataHeaders": "Subject,From,Date"})
            if not got.get("ok"):
                continue
            msg = got["data"]
            headers = msg.get("payload", {}).get("headers") or []
            out.append({
                "id": msg.get("id", ""),
                "subject": _header(headers, "Subject"),
                "from": _header(headers, "From"),
                "date": _header(headers, "Date"),
                "snippet": msg.get("snippet", ""),
            })
        return {"ok": True, "messages": out}

    def get_message(self, message_id: str) -> dict:
        """One message, full plain-text body."""
        if not message_id:
            return {"ok": False, "error": "message id is required"}
        got = self._call("GET", f"/users/me/messages/{message_id}",
                         params={"format": "full"})
        if not got.get("ok"):
            return got
        msg = got["data"]
        headers = msg.get("payload", {}).get("headers") or []
        return {"ok": True, "message": {
            "id": msg.get("id", ""),
            "subject": _header(headers, "Subject"),
            "from": _header(headers, "From"),
            "to": _header(headers, "To"),
            "date": _header(headers, "Date"),
            "snippet": msg.get("snippet", ""),
            "body_text": _body_text(msg.get("payload") or {}),
        }}

    def create_draft(self, to: str, subject: str, body: str) -> dict:
        """Create a draft. A change — the caller gates it (approval
        card in chat, approved send in the API)."""
        if not (to or "").strip():
            return {"ok": False, "error": "draft needs a recipient"}
        created = self._call("POST", "/users/me/drafts", payload={
            "message": {"raw": _raw_message(to, subject or "", body or "")}})
        if not created.get("ok"):
            return created
        return {"ok": True,
                "draft_id": created["data"].get("id", ""),
                "to": to, "subject": subject or ""}

    def send(self, to: str, subject: str, body: str) -> dict:
        """Send an email. NEVER called without the user's explicit
        approval for this exact send — the gate lives in the caller
        (tools.run_tool / the API route), not here."""
        if not (to or "").strip():
            return {"ok": False, "error": "send needs a recipient"}
        sent = self._call("POST", "/users/me/messages/send", payload={
            "raw": _raw_message(to, subject or "", body or "")})
        if not sent.get("ok"):
            return sent
        return {"ok": True, "message_id": sent["data"].get("id", ""),
                "to": to, "subject": subject or ""}


def ping(settings: Settings, db: Database, transport=None) -> dict:
    """D0 proof: ONE read-only call (the profile). Leaves an audit row so
    there is a record that setup worked (or why not). No token is ever
    returned or logged."""
    from . import audit
    res = GmailService(settings, db, transport=transport)._call(
        "GET", "/users/me/profile")
    if res.get("ok"):
        d = res.get("data") or {}
        audit.log_event(db, actor="user", kind="gmail-setup", action="ping",
                        target=str(d.get("emailAddress", "")))
        return {"ok": True, "account": d.get("emailAddress"),
                "messages_total": d.get("messagesTotal")}
    err = str(res.get("error") or "ping failed")[:200]
    audit.log_event(db, actor="user", kind="gmail-setup", action="ping",
                    detail=err, status="failed")
    return {"ok": False, "error": err}


def get_service(settings: Settings, db: Database,
                transport=None) -> GmailService:
    return GmailService(settings, db, transport=transport)
