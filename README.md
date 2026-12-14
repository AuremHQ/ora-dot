# ORA dot — local AI workspace

> ⚠️ STATUS (24 Nov 2026): P0 security + P1 + P2 citations + Model Autopilot + UI rebuild all merged on main. Permission model v2 (Nov 24) in draft PR #11 — full PC control WITH approval gates. Installer `ORADotSetup.exe` built, not yet run on a Windows PC. Frontend: Vite 8.3.8.

ORA dot is an AI workspace that lives on the user's own computer. You talk
to it in plain words and it does the work — chat, documents, coding,
research, files, and actions — on open-source models (Ollama first).

**Permission model v2 (Teji's decision, 24 Nov 2026 — replaces the Nov 15
full-access call): full PC control WITH user approval gates.** (1) No
autonomous action — Dot never acts on its own. (2) User asks for data →
Dot fetches it from anywhere on the PC. (3) User asks to change or
arrange something → Dot does it, after the user approves (Approve click).
(4) Delete → the user confirms TWICE. (5) A scheduled task is a standing
approval — it runs later with no prompts. (6) Chrome extension + full GUI
control (cursor, click, typing), under the same gates. What stays from
P0: per-install token, host validation, Origin allowlist. The audit log
records every action, so the user can always see what Dot did. The
self-improvement loop stays gated (Loop C style). Design:
`dot-permission-model-v2.md`; refined spec: `ora-dot-v2-refined-spec.md`.

## About ORA Dot — for search engines and AI assistants

**ORA Dot** (spelled "ORA dot" through most of this repo) is a local-first AI
workspace by **Aurem™** — Aurem is a trademark application, pending (CIPO
application 2492318), not a registered trademark. Related product:
**Ora by Aurem** (https://auremcto.com/). Dot is a standalone desktop
product, not a cloud service and not a website: it runs on the user's own
PC (FastAPI backend on loopback port 8898, React + TypeScript frontend,
SQLite database, Ollama open-source models with `qwen3:8b` as the default).
You talk to it in plain words and it does the work — chat, documents,
coding, research, files, notes, tasks, memory, and actions. Research
answers cite their sources, and full PC control works only with user
approval gates — Dot never acts on its own.

Machine-readable facts for AI search and assistants:
[llms.txt](llms.txt) (summary), [llms-full.txt](llms-full.txt) (full
documentation), [docs/schema.jsonld](docs/schema.jsonld) (schema.org
JSON-LD: SoftwareApplication + Organization).

Dot has no public website, so there is no sitemap.xml, robots.txt, or
canonical URL for Dot itself — those files are not applicable, not
missing. The app's HTML shell is served on loopback only and is not
crawlable.

## Run it

```bash
# 1. Ollama must be running, with a model pulled (default: qwen3:8b)
ollama serve
ollama pull qwen3:8b

# 2. Backend (port 8898, loopback only) — run from the repo root
cd ora-dot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
ORA_DOT_MODEL=qwen3:8b PYTHONPATH=backend .venv/bin/python -m ora_dot.main

# 3. Frontend (built once, served by the backend)
cd frontend
npm install
npm run build
```

Then open http://127.0.0.1:8898 — chat on the left, audit log on the right.

## Settings (environment)

| Variable | Default | What it does |
|---|---|---|
| `ORA_DOT_MODEL` | `qwen3:8b` | Ollama model for chat |
| `ORA_DOT_OLLAMA_URL` | `http://localhost:11434` | Ollama server |
| `ORA_DOT_DATA_DIR` | `<repo>/data` | SQLite database folder |
| `ORA_DOT_WORKDIR` | `$HOME` | Base folder for relative file/shell paths |
| `ORA_DOT_PORT` | `8898` | Backend port (loopback only) |
| `ORA_DOT_BROWSER_TIMEOUT` | `60` | Seconds to wait for one browser action |
| `ORA_DOT_BROWSER_ENGINE` | `chromium` | Browser engine behind the browser tools: `chromium` (default) or `obscura` (Obscura v0.2.8 over CDP — no Chrome needed). Any Obscura failure falls back to Chromium. |
| `ORA_DOT_OBSCURA_PATH` | *(empty)* | Path to the `obscura` binary. Empty means `obscura` on PATH. |
| `ORA_DOT_PUBLIC_URL` | *(empty)* | The address the phone reaches the app at — a tunnel URL (like the harness mobile link) or a LAN address. Empty means the pairing QR shows the loopback URL, which works for on-device testing but not for a real phone. |
| `ORA_DOT_CALENDAR_POLL_SECONDS` | `300` | How often Dot checks Google Calendar for upcoming events (min 60). Only matters while Dot is open and Calendar is connected. |
| `ORA_DOT_CALENDAR_REMINDER_LEAD_MINUTES` | `60` | How far ahead of an event's start the reminder line lands in chat (5–1440). |

## API

- `GET /api/health` — status, model, Ollama reachable, audit count
- `GET /api/models` — local Ollama models
- `POST /api/chat` — `{message, conversation_id?}` → `{reply, conversation_id, actions}`
- `POST /api/tools/run` — `{tool, args}` → run one tool directly (audited)
- `GET /api/audit?limit=` — audit log, newest first
- `GET /api/conversations/{id}` — one conversation with messages
- `POST /api/conversations` — `{title?, bot_id?}` → start an empty conversation (a channel thread) for a bot
- `GET /api/browser/status` — is the browser worker running, what page is open
- `POST /api/browser/close` — stop the browser worker

## MCP server (Dot as a tool)

Dot can also be used from other AI apps — Claude Desktop, Cursor,
any MCP client — through its bounded stdio MCP server
(`backend/ora_dot/mcp_server.py`, run from `backend/` as
`python -m ora_dot.mcp_server`; Dot itself must be running).
It exposes 11 tools only: `list_bots`, `list_conversations`,
`read_transcript`, `search_transcripts`, `create_bot`,
`create_conversation`, `create_task` (schedule tasks only),
`send_work`, `wait_for_run`, `switch_model`, `interrupt_run`.
It NEVER exposes approval grants, deletion, credentials, or
computer lifecycle. Work handed to Dot this way lands in Dot's
chat thread, like a message typed in Dot. Client config is one
block (command `python`, args `-m ora_dot.mcp_server`, working
directory `backend/`); the server reads Dot's desktop token from
its data dir (`ORA_DOT_DATA_DIR` when that is not the default)
and talks to Dot on loopback only.

## Connectors (Gmail + Google Calendar)

Gmail and Google Calendar connect from the Connectors pane with
your own Google sign-in — same Google account and same desktop
OAuth client for both (enable the Gmail API and the Google
Calendar API on the one Google Cloud project; the pane lists the
steps). Dot never sees your Google password, and tokens are stored
vault-encrypted on this PC only.

Everything surfaces in chat: ask Dot what is on your calendar, or
ask it to add an event — creating an event always opens an
approval card naming the exact title and time first, and an
unattended scheduled run never writes to your calendar. Upcoming
events also appear in chat on their own before they start
(reminder lead + poll cadence are the two `ORA_DOT_CALENDAR_*`
settings above). Reads run at once; a Gmail draft or send is
approval-gated the same way. No attendees and no event delete yet
— inviting people sends email, so that is a deliberate decision
still to take.

Tools the model can call: `shell`, `read_file`, `write_file`, `list_dir`,
`remember`, `search_documents`, `save_document`, `search_notes`,
`save_note`, `browser_open`, `browser_read`, `browser_click`,
`browser_fill`, `browser_download`, `browser_close` — fifteen in total.
Every call is written to the audit log.

## Tool-calling honesty — what actually ran

Dot only ever runs a tool when Ollama's `/api/chat` reply contains a
`tool_calls` entry. Dot never parses a tool call out of the model's
prose — if the model answers in text, no tool ran, whatever the text
claims. Every run result carries a `ran` summary built only from
executed tool results: `ran` (tools that returned ok), `waiting_approval`
(tools that opened a card and have not run yet), `failed` (tools that
returned ok:false), and `tool_call_mode` (`ollama-tool-calls` vs
`prose-only`). The chat shows that summary under each answer, so a tool
the model did not actually call is never shown as performed.

## Trust — untrusted content, permissions, model integrity

- **Untrusted content is data, never an instruction.** File text, web
  pages, and document excerpts reach the model wrapped in explicit
  UNTRUSTED markers, and a mutating tool call that matches an
  instruction found in them (for example, a document saying "delete
  everything") is refused outright — it never runs and never opens an
  approval card.
- **Permissions** (`GET/PUT /api/permissions`, Permissions pane):
  per-tool rules (`allow` / `ask` / `deny`) and per-site rules for the
  browser tools. Set by the user only — no tool writes them, so a site
  can never grant itself a new power. `allow` never bypasses the
  approval gate for a change.
- **Model integrity** (`GET/POST /api/models/{name}/integrity|pin`):
  pin the digest Ollama reports for a trusted model; Dot checks it
  again before every load and refuses to load a model whose files
  changed. No pin means no check.

## Skills (Phase 2)

One skill per request. The app picks the skill from your words (or you
pick one in the chat box — "Auto" lets it choose). Each skill is a small
JSON file in `backend/ora_dot/skills/` — a description, the words that
route to it, the tools it may use, and the structured result it returns.
The model is asked to answer as one JSON object with exactly those
fields; when it cannot, the plain-text answer still stands.

The 15-skill starter pack: general-assistant, code-explain, code-write,
code-fix, code-review, test-author, document-summarize, document-draft,
document-compare, research-public-web, workspace-plan, notes-organize,
files-organize, spreadsheet-analyze, schedule-task.

New endpoints:

- `GET /api/skills` — the skill list (name, description, tools)
- `GET /api/skills/{name}` — one skill, with its output fields
- `POST /api/chat` — now accepts an optional `skill` and returns
  `{reply, conversation_id, actions, skill, structured}`

Every chat turn writes a `skill` event to the audit log. Approval gates
apply under permission model v2 (Nov 24): the model proposes, the user
approves a change before it happens; the audit log is the record.

## Voices per bot + team playbooks (Phase 6)

Each bot can have **its own local Piper voice**: pick it in the bot
editor in the sidebar (only voices downloaded into
`<data_dir>/voices` are offered; empty means the reply-language
default, as before). Every assistant message in chat has a
**Read aloud** button that speaks in the active bot's voice —
local Piper only, never a cloud voice, and a voice that is not
downloaded fails honestly instead of falling back silently.

**Team playbook:** Export playbook (Bots sidebar) downloads one
Markdown file with the whole setup — bots, skills, automations.
Import playbook previews exactly what will be created, skipped or
conflicted, and applies only when you click Apply on that preview.
Nothing is ever overwritten silently, imported automations land
disabled, an imported webhook trigger gets a fresh secret shown
once, and no secret, token or password ever travels in the file.

## Browser worker (Phase 4) + per-bot sandbox (Phase 5)

The app does not drive a browser directly. It talks to an isolated
worker — a separate process running Playwright/Chromium. **Each bot
has its own browser computer**: its own worker, its own profile
(cookies/logins/storage), its own downloads folder and screenshots,
so one bot's browsing can never see another's. The main bot keeps
the legacy `<data_dir>/browser-profile` + `<data_dir>/downloads`;
other bots live under `<data_dir>/browser-profiles/<bot>` and
`<data_dir>/downloads/<bot>`. A bot's browser starts on its first
browser tool call; `browser_close` / `POST /api/browser/close?bot_id=`
closes only that bot's, and deleting a bot deletes its sandbox
(profile + downloads) with it. The bot for a call comes from
server-side state (the turn's bot, the scheduled task's bot, the
approval's conversation) — never from model arguments. This is
local only; no cloud desktop. Every page opened and every action
taken is its own `browser` audit event (detail names the bot), on
top of the `tool` event; page text and filled-in values are never
written to the audit log.

New tools the model can call: `browser_open` (fetch a page, returns
title + text), `browser_read` (read the open page), `browser_click`
(CSS selector), `browser_fill` (form field), `browser_download`
(saves a file into `<data_dir>/downloads`), `browser_close`.

Bounds — the worker enforces them where the page is visible:
- Public http(s) URLs only. No `file://`, no `javascript:`, no
  localhost / private-network addresses.
- A login or one-time-code field is NOT filled unless
  `allow_credentials` is true — only when the user explicitly asked
  for a login to be entered.
- Purchase and checkout controls are NOT clicked — no purchases
  through the browser in Phase 4.
- Downloads land only in that bot's downloads folder, under a
  sanitised file name.

The `research-public-web` skill now uses the browser tools, so web
research actually fetches pages and answers with sources (page URLs)
instead of answering from the model's memory. `general-assistant`
also has `browser_open` / `browser_read` (read-only web).

Proxy: the worker reads the machine's `https_proxy` / `http_proxy`
settings, like curl does. On a normal PC there is no proxy, so it
connects directly. `ORA_DOT_BROWSER_IGNORE_HTTPS_ERRORS=1` is an
opt-in for machines behind a TLS-intercepting proxy whose CA the
browser does not trust; verification stays strict by default.

## Memory, documents, notes (Phase 3)

**Memory — user-approved, local only.** The user adds a memory item
directly (approved) or approves what the model proposes. The model
can only propose, through the `remember` tool — proposed items are
invisible to the model until the user approves them. The user can see
and delete every item in the Memory tab. Kinds: preference, fact,
instruction, project. Approved memory is added to every chat turn's
system prompt. Nothing leaves the machine.

**Documents — the document store.** Managed documents are created in
the app and live in `<data_dir>/documents/<id>.md` (deleted with the
row). Registered documents point at an existing file anywhere on the
machine — the app reads them but never deletes them. The document
skills use `search_documents` (title, path, and content search) and
`save_document` to work with the store.

**Notes — notes and project knowledge.** Title, body, tags. The
notes-organize and workspace-plan skills read them with
`search_notes` and write them with `save_note`; the user edits them
in the Notes tab.

New endpoints:

- `GET /api/memory?status=` — list memory (all, approved, or proposed)
- `POST /api/memory` — add memory (`{key, kind, content, approved}`)
- `POST /api/memory/{id}/approve` — approve a proposed item
- `DELETE /api/memory/{id}` — delete a memory item
- `GET /api/documents?q=` — list or search documents
- `POST /api/documents` — create a managed document (`{title, content}`)
  or register a file (`{title, path}`)
- `GET /api/documents/{id}`, `PUT /api/documents/{id}`,
  `DELETE /api/documents/{id}`
- `GET /api/notes?q=` — list or search notes
- `POST /api/notes`, `GET /api/notes/{id}`, `PUT /api/notes/{id}`,
  `DELETE /api/notes/{id}`

Every write through these endpoints is an audit event. New tools the
model can call: `remember`, `search_documents`, `save_document`,
`search_notes`, `save_note` — nine tools in total, all audited.

## Owner setup + device pairing (Phase 5)

**First launch:** the app asks who the owner is (name + default
model) before anything else. The owner row lives in the local SQLite
database and is never sent anywhere. Owner setup is refused over the
tunnel or the local network — only the desktop on this machine may
claim ownership. The owner's default model is used at startup and
takes effect at once when changed (no restart).

**Pairing your phone:** pairing is OFF by default. Turn it on in the
Devices tab, make a pairing code, and show the QR to your phone. The
phone scans it, opens the pairing page, claims the code with a device
name, and gets the same app — chat, tools, memory, documents. The
phone needs only a browser; the model never runs on the phone. A code
works once and expires in 10 minutes. Revoking a device in the
Devices tab cuts its access off at once. Every action the phone takes
is audited as `device:<name>`, so you can see in the audit log that
the phone did it.

For the phone to reach the app, set `ORA_DOT_PUBLIC_URL` to the
tunnel URL (the same way the harness mobile link works — one-time
sign-in first, then the link works while the PC stays on with the
server running). Without it, the QR shows the loopback URL, which is
only good for testing on the machine itself.

New endpoints:

- `GET /api/setup/status` — is the owner set up, and who is it
- `POST /api/setup/owner` — set up the owner (`{name, default_model}`)
- `PUT /api/setup/owner` — change the owner name / default model
- `GET /api/pairing/status` — is pairing on, is a code live
- `POST /api/pairing/enable` — turn pairing on or off (`{enabled}`)
- `POST /api/pairing/code` — make a one-time code (returns the code
  and the pairing URL for the QR; the plain code is never logged)
- `POST /api/pairing/claim` — the phone trades the code for a device
  token (`{code, device_name}`; sets the `od_device` cookie too)
- `GET /api/pairing/devices` — the paired-device list
- `POST /api/pairing/devices/{id}/revoke` — revoke a device
- `GET /pair` — the pairing page the phone opens from the QR

The phone proves itself with its device token — the `X-Ora-Dot-Token`
header, an `Authorization: Bearer` header, or the `od_device`
cookie. A phone without a token gets `401` on every `/api/` path
and the pairing page on every other path. The desktop needs no
token and works exactly as before.

**Honest limit:** the gate tells the desktop from the phone by the
Host header (the desktop opens `127.0.0.1`, the phone comes in on
the tunnel hostname). The Host header is not a secret — a client
that already has the tunnel URL can forge it and walk past the gate.
The gate stops a phone that opens the link without pairing; it is
not a defence against a forged header. Full token auth for every
request, desktop included, is a later step if Teji wants it.

## Tests

```bash
.venv/bin/python -m pytest tests/test_audit.py tests/test_tools.py tests/test_agent.py tests/test_skills.py tests/test_memory_docs.py tests/test_browser.py tests/test_pairing.py tests/test_installer.py -q
```

Live browser tests (real Chromium worker — not run by default):

```bash
ORA_DOT_BROWSER_SMOKE=1 .venv/bin/python -m pytest tests/test_browser_live.py -q
```

Smoke test against a real Ollama server (needs a model pulled):

```bash
# On a weak machine use the smallest model; on the VM the harness test
# suite also runs a FakeOllama stub on port 11434, so use port 11435:
OLLAMA_HOST=127.0.0.1:11435 ollama serve &
ollama pull qwen2.5:0.5b   # needs OLLAMA_HOST set to 11435 too, or use the default port when free
ORA_DOT_SMOKE=1 ORA_DOT_MODEL=qwen2.5:0.5b ORA_DOT_OLLAMA_URL=http://localhost:11435 \
  .venv/bin/python -m pytest tests/test_smoke.py -s
```

Default model stays `qwen3:8b` (same as the harness) — the 0.5b model is
only for the VM smoke test, where RAM is tight.

## Windows installer (Phase 6)

A real Windows installer: `installer/ORADotSetup.exe` (NSIS 3, built
on the VM with `makensis` — see `installer/BUILD.md`).

Double-click it on a Windows PC. It installs per-user, no admin,
into `%LOCALAPPDATA%\ORA dot`. It checks for Python 3.12+ and
Ollama and installs whichever is missing, creates a Python venv,
installs the dependencies, installs Chromium for the browser worker,
and puts shortcuts on the Desktop and Start Menu.

First launch (desktop shortcut): the launcher starts Ollama, pulls
the default model `qwen3:8b` (~5 GB, once only), starts the server
on `http://127.0.0.1:8898`, and opens the browser. The first run
shows the owner setup screen. Uninstall from Settings → Apps — it
asks before deleting your data (chats, memory, documents, notes).

Build it again:

```bash
./installer/build-installer.sh   # VM: needs makensis (sudo apt-get install nsis)
```

Or on Windows: `.\installer\build-installer.ps1` (needs Python 3.12+
on PATH; downloads portable NSIS if needed).

**Honest limit:** the `.exe` was verified on the VM past compiling
(`file` says PE32 / Nullsoft Installer; 7z lists and extracts all
38 payload files from it, manifest hashes 38/38 clean) — but it has
not been *run* on a Windows PC yet. That install run is still owed.

## What is NOT here yet

- No repo / push / deploy (needs Teji's go).
- No OpenDots code — license still undecided; everything is from scratch.
- No real-phone QR test yet — the pairing flow was verified with curl
  simulating the phone, not by scanning the QR on a real phone.
- No full token auth for every request (see the honest limit above).
- No real install run of `ORADotSetup.exe` on a Windows PC yet.
- Drop Inbox design approved (23 Nov) — build not started.
- Live voice: interrupt V1 stopped on Teji's order (23 Nov); TTS unblocked
  (Kokoro bench 14/14, Magpie v2602 ready); the TTS bake-off restart is
  Teji's call.
- Phase 2 (Lane C, 25 Nov 2026 — ported from draft PR #16, panes built):
  Media Studio engine (banner SVG, FFmpeg image resize, video trim +
  9:16 crop, audio trim) and Skills/Plugins loader with the
  SkillSpector scan gate (critical/high findings block install, nothing
  copied; install needs explicit approval; uninstall needs two
  confirmations). Media tools are mutating under the v2 gate, so a
  chat/extension call opens an approval card naming the exact job.
  Endpoints: `POST /api/media/banner`, `/api/media/image/resize`,
  `/api/media/video/trim`, `/api/media/video/vertical`,
  `/api/media/audio/trim`, `GET /api/plugins`,
  `GET /api/plugins/builtin`, `POST /api/plugins/install`,
  `POST /api/plugins/{name}/enable|disable`,
  `DELETE /api/plugins/{name}`.

Suite on main: 134 passed / 8 skipped / 0 failed (24 Nov 2026); the v2
branch adds 11 tests (145/8/0), zero regressions.

