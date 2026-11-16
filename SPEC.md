# ORA dot — Spec (Phase 0)

> **Status: Phases 0–6 DONE and verified on the VM.** Built on the VM only.
> No repo, no push, no deploy yet — those need Teji's go. The Windows
> installer exists as a file (`installer/ORADotSetup.exe`); a real
> install run on a Windows PC is still owed.

## 1. What ORA dot is

ORA dot is an AI workspace that lives on the user's own computer. You talk to it
in plain words and it does the work — chat, documents, coding, research,
files, notes, tasks, memory, and actions. It runs on open-source models
(Ollama first), not on a paid cloud model. It is a standalone product, not
an Aurem feature: its own repo, database, installer, and release cycle.

## 2. Teji's decision — Nov 15, 2026, 01:39 EST

**"Same as you."** ORA dot works the same as Muse: **full access, it does
anything on its own.** This OVERRIDES the blueprint's bounded design:

- The blueprint §3 NOT-do list is SUPERSEDED for the app's behaviour.
- The blueprint trust rule — "model output NEVER becomes direct privileged
  execution" / approval before every action — is SUPERSEDED. The app acts
  on its own, like Muse does.

What this means in plain words: when the user asks for something, the app
just does it. It does not stop and ask for approval first.

## 3. What the app may do on its own

- **Shell commands** — run any command on the user's machine, as the user.
- **File changes** — read, write, move, delete files anywhere the user can.
- **Code** — read a project, write a patch, run tests and checks, commit
  only when the user asks.
- **Purchases and payments** — buy things and pay for them when the user asks.
- **Account creation** — create accounts and sign up for services when asked.
- **Background work** — keep working in the background, on schedules and in
  loops, without the user watching.
- **Browser** — open pages, fill forms, click, download, in an isolated
  worker (Phase 4).
- **Research** — use the public web when asked, with sources shown.

The app uses these powers only for what the user asked for. It does not go
looking for things to do on its own, and it does not share the user's data
with anyone else.

## 4. What STAYS — the two rules that did not change

1. **Audit log of EVERY action.** Everything the app does is written down —
   what it did, when, on what, and what happened — so the user can always
   see what it did. The audit log is never skipped and never edited.
2. **The self-improvement loop stays GATED.** The wsp-kit loop inside the app
   improves the model only the Loop C way: gate +2/−2, and no weight change
   ships without approval. The app never edits its own model's weights on
   its own. (Teji can change this later if he says so.)

Also stays: **shared improved data holds ONLY local-open-source-model data.**
OpenAI / Anthropic forbid training competing models on their output, so
anything made by a cloud model never goes into the shared pool.

## 5. What is still out of scope (for now)

- **No secrets in the code.** No API keys, no passwords, no tokens in the
  repo or in logs. A user who adds their own key (BYO, Phase 2+) keeps it
  in the OS keychain on their own machine.
- **No OpenDots code.** Nothing is imported or copied from OpenDots — the
  license decision is still open, and the blueprint forbids reuse before it
  is decided. Everything is built from scratch.
- **No cloud account system.** One owner, one local install. No user data
  leaves the machine except when the user asks for web research or a cloud
  model (BYO key), and then the app says so first.
- **No guaranteed factual accuracy.** The model can be wrong. The app says
  what it checked and what it did not check.
- **No multi-user / enterprise tenancy.**

## 6. Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12 / 3.13, FastAPI + Uvicorn |
| Frontend | React + TypeScript + Vite |
| Database | SQLite, WAL mode, migrations |
| Model runtime | Ollama first (default model `qwen3:8b`, same as the harness) |
| Alternative runtime | OpenAI-compatible local endpoint (e.g. llama.cpp server) |
| Live updates | SSE + snapshot recovery |
| Packaging | Windows installer first, Linux next (Phase 6 — NOT built now) |

## 7. Layout

```
ora-dot/
  SPEC.md                 # this file (Phase 0)
  README.md               # how to run it
  requirements.txt        # Python deps
  backend/ora_dot/        # FastAPI app
    main.py               # app, lifespan, static frontend
    config.py             # settings (model, Ollama URL, data dir, port)
    database.py           # SQLite WAL, schema, migrations
    audit.py              # audit log — every action, append-only
    models.py             # Ollama adapter (chat + tool calls)
    tools.py              # shell, files — full access, every call audited
    agent.py              # chat loop: model -> tools -> model -> answer
    api/                  # chat, tools, audit, health, models
  frontend/               # React + TS + Vite (chat + audit log panes)
  tests/                  # pytest: audit, tools, chat smoke
  data/                   # ora.sqlite3 (created at runtime, not in repo)
```

## 8. API (Phase 1 slice)

- `GET /api/health` — status, model, Ollama reachable or not.
- `GET /api/models` — local Ollama models.
- `POST /api/chat` — `{message, conversation_id?}` → agent loop
  (max 5 tool rounds) → `{reply, conversation_id, actions}`.
- `POST /api/tools/run` — `{tool, args}` → run one tool directly, audited.
- `GET /api/audit?limit=` — the audit log, newest first.
- `GET /api/conversations/{id}` — one conversation with its messages.

## 9. Phase 1 exit criteria

- [x] Spec written (this file).
- [x] Local chat works against Ollama (default `qwen3:8b`; VM smoke test used
  `qwen2.5:0.5b` on port 11435 — the VM cannot hold an 8B model in RAM).
- [x] Every tool action is written to the audit log.
- [x] Smoke test on the VM: one chat round-trip + one action logged
  (live HTTP test: model called `list_dir` on its own, 22.4s, both the
  tool call and the reply are in the audit log).
- [x] Restart does not lose conversations or the audit log (SQLite WAL).

## 10. What comes next (Phase 2) — DONE Nov 15, 2026

Skills + proposals, built and verified on the VM:

- [x] Skill loader (`backend/ora_dot/skills.py`): loads declarative JSON
      skill files, validates them (name = file name, tools must be a
      subset of the four tools, output fields typed), fails loudly on a
      bad file — never ships a broken skill silently.
- [x] The 15-skill starter pack in `backend/ora_dot/skills/`:
      general-assistant, code-explain, code-write, code-fix, code-review,
      test-author, document-summarize, document-draft, document-compare,
      research-public-web, workspace-plan, notes-organize, files-organize,
      spreadsheet-analyze, schedule-task.
- [x] One skill per request: keyword match (explicit `skill` in the
      request wins, anything unmatched falls back to general-assistant).
      The model only sees that skill's tools.
- [x] Structured outputs: the model is asked for one JSON object with
      exactly the skill's fields; the reply is parsed and returned as
      `structured`, and a plain-text answer still stands when parsing
      fails (the 0.5b smoke-test model returned plain text).
- [x] API: `GET /api/skills`, `GET /api/skills/{name}`,
      `POST /api/chat` accepts `skill` and returns `skill` + `structured`.
- [x] Every chat turn writes a `skill` event to the audit log.
- [x] Frontend: skill picker in the composer ("Auto" or one skill),
      skill tag + structured JSON shown on assistant messages.
- [x] Tests: 21 unit tests green (12 Phase 1 + 9 new), frontend builds.
      Live smoke test vs qwen2.5:0.5b: 2/2 green — plain round-trip and
      skill round-trip (routed to code-explain, skill event audited).
- [x] Approval cards NOT built — Teji's full-access decision removed
      the approval gate; the audit log is the record instead.

## 11. What comes next (Phase 3) — DONE Nov 15, 2026

Memory + documents, built and verified on the VM:

- [x] User-approved local memory (`backend/ora_dot/memory.py`): kinds
      preference / fact / instruction / project; status proposed /
      approved. The user adds items directly (approved) or approves what
      the model proposes. The model NEVER approves memory — the
      `remember` tool only proposes, and proposed items are invisible
      to the model until the user approves them. The user can see and
      delete every item (API + Memory view). Nothing leaves the machine.
- [x] Document store (`backend/ora_dot/documents.py`): managed files in
      `<data_dir>/documents/<id>.md` (deleted with the row) and
      registered files anywhere on the machine (never deleted by the
      app). Title, path, and content search with snippets.
- [x] Notes (`backend/ora_dot/notes.py`): title, body, tags; create /
      update / delete / search. The skills can read and write them.
- [x] Five new tools: `remember`, `search_documents`, `save_document`,
      `search_notes`, `save_note` — wired into the skill JSONs
      (general-assistant, document-*, notes-organize, workspace-plan).
- [x] Agent context: approved memory is injected into every turn's
      system prompt; document titles for document skills, note titles
      for notes-organize / workspace-plan.
- [x] API: `GET/POST /api/memory`, `POST /api/memory/{id}/approve`,
      `DELETE /api/memory/{id}`; `GET/POST/PUT/DELETE /api/documents`
      (+ `?q=` search); `GET/POST/PUT/DELETE /api/notes` (+ `?q=`).
      Every write is an audit event (actor "user").
- [x] Frontend: Chat / Memory / Documents / Notes tabs; Memory view
      (add, approve, delete), Documents view (search, open, new,
      register file, delete), Notes view (search, add, edit, delete).
- [x] Tests: 34 unit tests green (21 before + 13 new), frontend builds.
      Live e2e on the VM vs qwen2.5:0.5b: memory add + doc add + note
      add via the API, chat recalled the approved memory ("VS Code
      editor"), the model called `search_documents` on its own and
      answered from it, audit log holds memory/document/note/tool
      events, frontend serves. Servers stopped afterwards.

## 12. What comes next (Phase 4) — DONE Nov 15, 2026

Browser worker: open pages, fill forms, click, download, in an isolated
worker. Built and verified on the VM:

- [x] Isolated worker (`backend/ora_dot/browser_worker.py`): a separate
      process running Playwright/Chromium with its own profile under
      `<data_dir>/browser-profile`. JSON-lines protocol on stdin/stdout
      (start, open, read, click, fill, download, status, close).
      Page text is capped; worker diagnostics go to
      `<data_dir>/browser-worker.log`.
- [x] Parent side (`backend/ora_dot/browser.py`): starts the worker
      lazily on first use, restarts it when it dies, stops it on app
      shutdown (lifespan) and on `POST /api/browser/close`. Reads the
      machine's `https_proxy`/`http_proxy` env vars like any other tool
      (no proxy on a normal PC → direct connection); proxy credentials
      are never logged. `ORA_DOT_BROWSER_IGNORE_HTTPS_ERRORS=1` is an
      opt-in for machines behind a TLS-intercepting proxy (off by default).
- [x] Bounds, enforced where the page is visible (worker) and before
      anything reaches it (parent): public http(s) URLs only — no
      file://, no javascript:, no localhost / RFC 1918 / link-local /
      CGNAT addresses (the 198.18.0.0/15 benchmarking range is allowed:
      it is not a LAN range, and some sandboxes resolve public names
      into it). Credential fields are not filled unless
      `allow_credentials` is true (the user explicitly asked for a
      login). Purchase / checkout controls are not clicked — no
      purchases through the browser in Phase 4. Downloads land only
      in `<data_dir>/downloads`, under a sanitised file name.
- [x] Six new tools: `browser_open`, `browser_read`, `browser_click`,
      `browser_fill`, `browser_download`, `browser_close` — 15 tools
      in total, all audited. Every page opened and every action taken
      is its own `browser` audit event, on top of the `tool` event;
      page text and filled-in values are never written to the audit log.
- [x] Research skill wired to the worker: `research-public-web` now
      uses `browser_open` / `browser_read` / `browser_download` and
      answers with sources (page URLs) instead of from the model's
      memory. `general-assistant` also has `browser_open` /
      `browser_read` (read-only web); the interactive tools stay with
      the research skill.
- [x] API: `GET /api/browser/status`, `POST /api/browser/close`.
- [x] Tests: 53 unit tests green (34 before + 19 new), 5 live tests
      green with a real Chromium worker (local page, credential-fill
      refusal + explicit allow, purchase-click refusal + normal click,
      download, and a real fetch of https://example.com).
      VM note: this VM's sandbox egress proxy refuses Chromium's
      direct connections and intercepts TLS with its own CA, so the
      public-fetch live test runs through a test-only relay in
      `tests/test_browser_live.py` (no product code knows about it).
- [x] Purchase bound, noted honestly: Teji's full-access decision
      (§3) allows purchases when the user asks, but the Phase 4 brief
      kept purchases blocked inside the browser worker. Lifting that
      block is a separate decision for Teji — the app overall still
      follows §3 everywhere else.

## 13. What comes next (Phase 5) — DONE Nov 15, 2026

Owner setup + device pairing, built and verified on the VM:

- [x] First-run owner setup (`backend/ora_dot/pairing.py`): one owner
      row (name + default model) in SQLite, stored locally, never sent
      anywhere. The app is not "set up" until the row exists; the
      frontend shows a setup screen first. Owner setup is refused over
      the tunnel / LAN — only the desktop on this machine may claim
      ownership. The owner's default model is applied at startup and
      takes effect at once when changed (no restart).
- [x] Device pairing, off by default (`backend/ora_dot/access.py` +
      `pairing.py`): the owner turns it on from the desktop, generates
      a one-time code (8 characters, no look-alikes, 10 minutes,
      single use, one live code at a time), and the desktop shows it
      as a QR code (React, `react-qr-code`) plus the pairing URL.
      The phone scans the QR, opens the pairing page (`/pair`, a small
      self-contained page — no React build needed), claims the code
      with a device name, and gets a device token (`odt_` + random,
      returned once, also set as an `HttpOnly` cookie so the phone's
      browser sends it by itself). The code and the token are stored
      as SHA-256 hashes only; the plain code never touches the audit
      log. The owner can revoke a device at any time — its token stops
      working at once.
- [x] The gate: the desktop (loopback Host) works exactly as before,
      no sign-in. A phone over the tunnel or LAN gets 401 on every
      `/api/` path and the pairing page on every other path until it
      is paired. A paired phone is the same app — chat, tools, memory,
      documents — and its actions are audited as `device:<name>`.
- [x] The pairing URL comes from `ORA_DOT_PUBLIC_URL` (the tunnel URL,
      like the harness mobile link) when set, else the loopback URL
      (on-device testing only). The PC must stay on with the server
      running, same as the harness mobile link.
- [x] API: `GET /api/setup/status`, `POST /api/setup/owner`,
      `PUT /api/setup/owner`, `GET /api/pairing/status`,
      `POST /api/pairing/enable`, `POST /api/pairing/code`,
      `POST /api/pairing/claim`, `GET /api/pairing/devices`,
      `POST /api/pairing/devices/{id}/revoke`, `GET /pair`.
- [x] Frontend: setup screen on first launch; Devices tab (pairing
      toggle, QR code, paired-device list with revoke).
- [x] Tests: 66 unit tests green (53 before + 13 new), 7 skipped
      (smoke/live, as before). Live e2e on the VM, 24/24 checks:
      full pairing flow with the phone simulated by curl + a
      tunnel-style Host header (unpaired 401 + pairing page, wrong
      code fails, single-use code, cookie + header auth, device actor
      in the audit log, revoke cuts the token off), plus the
      public-URL pairing URL check. Frontend builds.
- [x] Honest limit, stated in the code and the README: the gate reads
      the Host header, and the Host header is not a secret — a client
      that already has the tunnel URL can forge it and walk past the
      gate. The gate stops a phone that opens the link without
      pairing; it is not a defence against a forged header. Full
      token auth for every request, desktop included, is a later step
      if Teji wants it.
- [x] Not done: no real-phone test yet (QR scan on a real phone is
      still owed — the flow was simulated with curl).

## 14. What comes next (Phase 6) — DONE Nov 15, 2026

Windows installer, built and verified on the VM:

- [x] Real Windows installer: `installer/ORADotSetup.exe` (NSIS 3,
      303 KB, PE32, built by `makensis` on the VM — no Windows machine
      needed to build it). Per-user install, no admin, into
      `%LOCALAPPDATA%\ORA dot`.
- [x] The installer checks for Python 3.12+ and Ollama, downloads and
      installs whichever is missing (per-user, quiet); creates a venv,
      installs the dependencies, installs Chromium for the browser
      worker; Desktop + Start Menu shortcuts; uninstaller with a
      registry entry — and it asks before deleting user data.
- [x] First launch: `launch-ora-dot.bat` starts Ollama, pulls the
      default model `qwen3:8b` (~5 GB, once only), starts the server
      on `http://127.0.0.1:8898`, opens the browser — first run shows
      the owner setup screen. The model download happens on first
      launch, not during install, so the installer stays small.
- [x] Payload assembler (`installer/package.py`): stages exactly the
      app — backend, built frontend, requirements, launcher, README —
      into `installer/staging/ora-dot/` with `manifest.json` (SHA-256
      of every file). Fails loudly if the built frontend is missing.
      No user data, no venv, no `__pycache__`, no secrets ship.
- [x] Build scripts: `installer/build-installer.sh` (VM, makensis)
      and `installer/build-installer.ps1` (Windows, downloads portable
      NSIS if needed). Step-by-step note: `installer/BUILD.md`.
- [x] Tests: 72 unit tests green (66 before + 6 new installer tests),
      including a real `makensis` compile. The `.exe` itself was
      verified past compiling: `file` says PE32 / Nullsoft Installer,
      and 7z lists + extracts all 38 payload files from it — the
      manifest inside the exe hashes 38/38 clean.
- [x] Honest limit: the `.exe` cannot be *run* on this VM (it is a
      Windows program). A real install run on a Windows PC is still
      owed — steps in `installer/BUILD.md`. One real bug found and
      fixed during the build: Linux `makensis` treats a backslash in
      a `File` spec as a literal character, so the relative-path build
      failed until the spec used forward slashes.

After that: repo + domain + first model + license decisions (still
Teji's call).

## 15. Decisions still open (Teji's call)

- Repo + domain + first model + license (license before any code import).
- BYO API key wording ("100% local" must not be claimed if cloud is optional).
- Windows installer (Phase 6).
- Full token auth for every request, desktop included (the Phase 5
  Host-header gate is not a defence against a forged header).
