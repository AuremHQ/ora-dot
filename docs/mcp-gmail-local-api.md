# MCP servers + Gmail + Local API (Dot v2, lane G)

Items 14.1 (MCP servers / plugins), 8.1 (Gmail — read / search / draft),
8.12 (local API / webhook for other apps). Calendar (8.2) and
Outlook/IMAP (8.3) are planned follow-ups on the same connector
interface (`backend/ora_dot/connectors.py`) — they are listed as
`planned` in the Connectors pane, not built here.

## What shipped

### MCP client (14.1)

- `backend/ora_dot/mcp_client.py` — real MCP JSON-RPC 2.0 client.
  Two transports: **stdio** (a local program, argv only, no shell)
  and **Streamable HTTP** (JSON or SSE replies). Protocol version
  `2024-11-05`.
- `backend/ora_dot/mcp_servers.py` — the registry
  (`<data_dir>/mcp-servers.json`). Add needs the user's explicit
  approval; remove needs two confirmations (v2 rule 4). A server
  entry holds NO secret: stdio entries hold the command + the NAMES
  of env vars to pass through (values come from the process
  environment at launch); HTTP entries must be `https` or loopback
  `http`.
- Every tool of every ENABLED server becomes a Dot tool named
  `mcp__<server>__<tool>` (chat can call it; `tools.run_tool`
  dispatches the prefix). MCP tools are opaque, so one is MUTATING
  unless the server entry lists it in `read_only_tools` — unknown
  tools open an approval card in chat, exactly like `write_file`.
- API: `GET /api/mcp/servers`, `POST /api/mcp/servers`,
  `POST /api/mcp/servers/{name}/enable|disable`,
  `DELETE /api/mcp/servers/{name}`,
  `GET /api/mcp/servers/{name}/tools`,
  `POST /api/mcp/servers/{name}/tools/{tool}/call`.

### Gmail (8.1) — the first connector

- `backend/ora_dot/gmail.py` — OAuth 2.0 (PKCE, S256, loopback
  redirect) + Gmail API over httpx. Scopes are least-privilege:
  `gmail.readonly`, `gmail.compose`, `gmail.send`.
- The user connects their OWN Google account. Teji creates a Google
  Cloud **desktop-app** OAuth client once and puts its id + secret
  in the environment (or `local.env`):
  `ORA_DOT_GOOGLE_CLIENT_ID` / `ORA_DOT_GOOGLE_CLIENT_SECRET`.
  Without them Gmail reports `not_configured` with the exact setup
  steps — it never fails silently and never asks for a Google
  password in chat.
- Tokens are stored **encrypted** (vault Fernet key, table
  `connector_tokens`, migration v12) — never in code, never in a
  log, never in an API response (status returns account + expiry
  only). Disconnect needs two confirmations.
- Chat tools: `gmail_search` / `gmail_read` (reads, run at once),
  `gmail_draft` / `gmail_send` (gated changes — see below).
- **Sending is a sensitive action.** A send proposed in chat opens
  an approval card (recipient + subject — never the body). The
  Connectors pane's Send button does the same: it opens the
  approval and tells the user to approve it in Approvals. Dot NEVER
  sends an email without the user's explicit approval for that
  exact send.
- The connect card lives in the Connectors pane: it opens Google's
  own sign-in page in the browser. Dot never sees the password.
  The OAuth callback (`/api/connectors/gmail/callback`) is
  token-gated like every `/api/` route — the browser holds the
  desktop cookie, so a normal connect from Dot's own page works.
  If the callback ever says "authentication required", reload Dot's
  page first (so the browser holds the token cookie), then press
  Connect again.

### Local API (8.12)

- `backend/ora_dot/local_api.py` — other apps on this PC talk to
  Dot with the SAME desktop token as the rest (loopback only,
  Origin allowlist — no new auth, no new port, no cloud):
  `GET /api/local/status`, `POST /api/local/chat` (202 + run id,
  same run registry as chat; webhooks fire when the run finishes),
  `GET/POST/DELETE /api/local/webhooks`.
- Webhooks are **loopback-only** (`http://127.0.0.1` /
  `http://localhost`) — enforced when registering AND at delivery
  time — so a stored URL can never post Dot's replies to a remote
  server. Deleting a webhook needs two confirmations. Delivery
  failures are recorded on the row, never raised into the chat turn.

### Frontend

- New **Connectors** section (SYSTEM group) + `ConnectorsPane`:
  Gmail status/connect/search/read/draft/send, MCP server
  add/list/enable/disable/remove + live tool list, local API status
  + webhook add/remove. Deletes ask twice, in the pane.
- New skill `email-assistant` (keywords gmail/email/mail/inbox) so
  chat routes mail requests to the Gmail tools.

## What is NOT verified live (needs Teji on the PC)

- **Live Gmail end-to-end.** The backend paths are tested against
  a fake Gmail transport (20 tests in
  `tests/test_mcp_connectors.py`). No real Google account, no real
  OAuth client, and no real Gmail API call has ever run from this
  build. Do not claim otherwise.
- **A real MCP server from the wild** (e.g. the filesystem server
  via `npx`). The stdio client is proven against a fake MCP server
  subprocess (real JSON-RPC over stdio) and the HTTP client against
  a mocked transport — a real `npx` server on the PC is still owed.

## Live-test steps (on Teji's PC, after this PR merges)

### Gmail

1. In Google Cloud Console: create a project, enable the Gmail API,
   create OAuth credentials (Desktop app). Copy the client ID and
   secret.
2. On the PC, add to `local.env` (or the environment):
   `ORA_DOT_GOOGLE_CLIENT_ID=<id>` and
   `ORA_DOT_GOOGLE_CLIENT_SECRET=<secret>`, then restart Dot.
3. Open Dot → Connectors → Gmail. It should say "set up, not
   connected" (not "not set up"). Press **Connect Gmail** — Google's
   sign-in page opens. Sign in, allow the three scopes.
4. The browser should show "Gmail connected" and Dot's Gmail card
   should show the account address.
5. Search: type `newer_than:7d` → real messages with real subjects
   must appear. Open one → the real body shows.
6. Send: fill To/Subject/Body, press **Send (needs approval)** → an
   approval card appears in Approvals (to + subject, no body).
   Approve it → the mail arrives in the recipient's inbox. Reject
   a second send → nothing is sent.
7. Disconnect (two confirms) → Gmail shows "not connected" and the
   stored tokens are gone.

### MCP

1. Connectors → MCP servers → Add server: name `filesystem`,
   transport stdio, command
   `npx -y @modelcontextprotocol/server-filesystem C:\Users\tejis\Documents`
   (or a folder Teji picks). Add.
2. Press **Show tools** → the server's real tools list (e.g.
   `read_file`, `list_directory`). In chat, ask Dot to list that
   folder — a read-only tool runs at once; a write tool must open
   an approval card first.
3. Disable the server → its tools disappear from chat. Remove it
   (two confirms) → it is gone.

### Local API

1. From a terminal on the PC (with the desktop token from
   `<data_dir>/desktop-token`):
   `curl -H "Authorization: Bearer <token>" http://127.0.0.1:8898/api/local/status`
   → `{"app": "ora-dot", ...}`.
2. Register a loopback webhook, then
   `POST /api/local/chat {"message": "hello"}` → 202 with a run id;
   the webhook receives `{"event": "chat_done", ...}` when the run
   finishes.
3. Registering `https://example.com/hook` must be refused
   (loopback only).

## Open decisions for Teji

- **Google OAuth client**: who creates it — Teji's own Google Cloud
  project (recommended: his account, his consent screen) or a shared
  Aurem one? The client ID/secret go in `local.env` on his PC only.
- **MCP server scanning**: skills load only behind a clean
  SkillSpector scan; MCP servers do not get scanned today (a server
  is local code the user adds deliberately, and the add card shows
  the exact command). If Teji wants the same scan gate for MCP
  server packages, that is a follow-up.
- **Gmail send from the pane**: today it always opens an approval
  card (strictest reading of the v2 rule). If Teji wants the pane's
  Send click itself to count as the approval, say so and the extra
  step goes away.
