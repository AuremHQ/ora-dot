# Dot Browser Agent — Design

> **Status: BUILT — Nov 24, 2026. Teji's go: 13:50 ("browser-use se banao — har sensitive step pe approval").**
> **Engine: browser-use 1.0.6 (pinned), local Ollama brain, local Chrome via CDP. No cloud, no API key.**
> **Branch: `dot-browser-agent-2026-11-24` (from main `36dcd008`, the merged PR #11 v2 gates).**

## What it is

An AI agent inside Dot that drives a real Chrome browser on the user's PC,
like the reel: log in to a site, list unpaid invoices, download a PDF,
move a payment date, and end with a Done summary card (steps, time,
approvals, confirmation). This is Dot v2 item (6) — "Chrome extension +
full GUI control, same gates" — made real.

## The one finding that shapes everything (verified in code)

**browser-use 1.0's `Agent` cannot be used as-is.** Its loop is: the model
writes arbitrary Python, the REPL runs it with raw CDP access
(`cdp(...)`, `bu.click(...)`, `http_get(...)`). There is no hook to pause
before an action — only an after-the-fact observer. One cell could log
in AND submit a payment before any gate sees it. So:

- **Dot does NOT use `Agent`.** Dot uses browser-use's `Browser` (the
  local Chrome session over CDP) and its `Repl` (the cell runner) as the
  **driver only**.
- **Dot owns the loop.** Dot's model picks ONE action per turn from a
  fixed set (open / read / click / fill / download / finish). Dot
  authors the REPL cell itself from a fixed template — the model never
  writes Python. Every action runs through `tools.run_tool` with the v2
  `Gate`, so a sensitive action opens an approval card and the run
  PAUSES until the user approves or rejects it.
- **The model's tool surface does not change.** The browser agent uses
  the existing Dot browser tools (`browser_open`, `browser_read`,
  `browser_click`, `browser_fill`, `browser_download`). Only the driver
  underneath changes: Playwright worker today, browser-use
  Browser+Repl behind a switch (below).

## Pieces

1. **`backend/ora_dot/browser_use_driver.py`** (new, ~20KB) — starts a
   `browser_use.Browser(kind='chromium', user_data_dir=..., allowed_domains=...)`
   (or `kind='chrome'` for the user's own open Chrome), attaches a
   `Repl`, and runs Dot-authored cells for the five primitives. Sync
   outside, browser-use's async API on a worker-thread loop.
   Hardening, all verified in the installed 1.0.6:
   - `ANONYMIZED_TELEMETRY=false` + `BROWSER_USE_NO_UPDATE_CHECK=1`
     set before import (telemetry off, update check is CLI-only anyway).
   - No `Browser()` cloud default, no `BROWSER_USE_API_KEY`, no
     `web_search`, no `judge` cloud calls. `captcha_solver` is a
     cloud-only option and is NOT passed for local browsers.
   - `allowed_domains` set per run — the agent can only open the
     domains in the task. Loopback only for the demo portal, and only
     its exact base URL.
   - Downloads land in Dot's downloads folder only, file names
     sanitised by the existing `safe_filename`.
   - `browser_executable` (`ORA_DOT_BROWSER_EXECUTABLE`): an optional
     path to the Chrome/Chromium binary, for machines where Chrome
     lives somewhere unusual (Playwright's cached Chromium on a test
     machine). Empty on a real PC — plain installed Chrome is used.
2. **`backend/ora_dot/browser_agent.py`** (new) — the run state machine.
   A run is a DB row: task, status (`running` / `awaiting_approval` /
   `stopped` / `done` / `failed`), steps (each action + result), the
   pending approval id, started/finished time, and the Done summary.
   - Start: `POST /api/browser-agent/run` with the task in plain words.
     The loop is the existing chat loop (`run_chat_async`) with a new
     skill `browser-agent` whose tools are ONLY the five browser tools.
   - Pause: a sensitive action returns "needs approval" — the run
     stops at that step, status `awaiting_approval`, the card shows in
     the UI (existing approvals endpoints).
   - Resume: `POST /api/browser-agent/runs/{id}/resume` after the user
     approves (the model re-calls the same tool; the gate's
     `find_executed` returns the executed result) or rejects (the run
     stops cleanly with a plain message, status `stopped`). A rejected
     pending approval also stops the run if `drive_run` is called on
     it again, and stopping a run rejects its pending card so no
     "waiting" card lingers.
   - Secret: `POST /api/browser-agent/runs/{id}/secret` — the user
     types a password at the approval card; it lives in memory only
     for this run (`_RUN_SECRETS`), is handed to the driver via
     `driver.set_secrets()` (restarts only the REPL, the browser and
     its tabs stay up), and is dropped the moment the run ends.
   - Stop: `POST /api/browser-agent/runs/{id}/stop` — idempotent;
     stopping a finished run reports its real state, never an error.
   - Finish: the model calls no more tools — status `done`, summary
     card built from the steps (count, elapsed time, approvals
     granted/denied, files downloaded, confirmation text).
3. **Driver switch** — `browser.py` routes the five browser tools to
   either the Playwright worker (default, `ORA_DOT_BROWSER_DRIVER=
   playwright`) or the browser-use driver (`browser-use`). Default stays
   Playwright until the new driver proves out live on Teji's PC.
4. **Demo portal** — `backend/ora_dot/demo_invoices.py`: Dot serves a
   tiny invoice demo on loopback (`/demo/invoices`: login form,
   unpaid-invoice list, invoice PDF download, payment-date form). The
   reel's numbers: INV-2047 $12,400 due 25 Nov, INV-2049 $8,215.50 due
   02 Dec, INV-2050 $7,000 due 09 Dec — 3 unpaid, $27,615.50 total;
   moving INV-2047's payment returns confirmation PD-58213. Login is
   demo@harborline.example / `demo` (published demo data, not a
   secret). It is allow-listed ONLY for the browser-use driver; the
   Playwright worker keeps its public-URLs-only rule. The portal is a
   deliberate public exception in the P0 auth test: the desktop
   browser has no token, and the middleware still serves the pairing
   page to any non-loopback host; its POSTs still need a loopback
   Origin. No real money, no real site — the gates prove out here
   first.
5. **API** — `POST /api/browser-agent/run` (202 + background task, one
   active run via the RunRegistry slot), `GET /api/browser-agent/runs`,
   `GET /api/browser-agent/runs/{id}`, `POST .../resume`,
   `POST .../stop`, `POST .../secret` (see §2). All token-gated like
   every other `/api/` route. Schema v6 adds `browser_agent_runs`.
6. **Skill** — `backend/ora_dot/skills/browser-agent.json` (16th
   starter skill): tools = the five browser tools only; output fields
   summary / confirmation / downloads / outstanding. The prompt tells
   the model to read after every action, to use `<secret:name>` for a
   password it does not know, and never to buy, pay, or delete.
5. **Frontend** — a Browser Agent panel: run status, steps so far,
   pending approval card (existing `ApprovalCard`), and the Done
   summary card. Honest labels: the panel says `browser-use driver`
   or `playwright driver` and `demo only` until a real run proves it.

## What is sensitive (needs an approval card)

- Login / any fill of a credential field (password, OTP, PIN).
- Any click that submits a form or changes state (pay, move date,
  save, confirm, delete).
- Any download.
- Reads (open page, read text) run at once — the user's ask IS the
  approval for reading, per v2 rule 2.
- Purchases stay refused entirely (the worker's existing guard).

## Passwords

Never stored in plain text, never in Dot's DB, never in logs. Two
routes, user's pick each run: (a) Chrome's own saved logins — the
browser fills them from the system Chrome profile, Dot never sees the
value; (b) the user types the password into the approval card at run
time. How (b) actually works — no `sensitive_data` is used (its own
doc says it is NOT a sandbox, and the model never writes Python here
anyway):
- The model fills the placeholder `<secret:password>` (never a real
  value). The approval card stores the placeholder; the run's step
  record keeps the selector only.
- The user types the real value into the card's secret box. It goes to
  `POST /api/browser-agent/runs/{id}/secret` → memory only
  (`_RUN_SECRETS`, keyed by run id) → `driver.set_secrets()` restarts
  only the REPL with the secret registered.
- Approving runs the fill; the driver types it with
  `type_secret('password')` — the value never appears in cell code,
  cell output, the audit log, or the database. The secret is dropped
  when the run reaches any terminal status.
- Known limit: if the user pastes a real password into the task text
  itself, the model may fill it literally and the literal value lands
  in the approval's stored args (the same as any tool argument). The
  skill prompt tells the model to use the placeholder; the UI tells
  the user to type the password at the card, not in the task.

## What is NOT in this build

- The browser-use `Agent` (see above — cannot be gated).
- Any cloud: no Browser Use Cloud, no hosted API, no API key.
- Real payment/date moves on a real site — demo portal only, until
  Teji watches the gates work live and picks the first real site.
- The Chrome extension driving the agent (the extension stays a
  separate v2 piece; the agent drives Chrome over CDP directly).

## Tests

- `tests/test_browser_agent.py` (11 tests) — loop + gates with a fake
  driver and a scripted model: a sensitive step pauses for approval
  and the fill runs exactly once after approve; a denied step stops
  the run cleanly; a read-only task needs no approval; stop is
  idempotent; turns exhausted fails plainly; the summary card lists
  steps/time/approvals/downloads/confirmation from the run's own
  records; no credential value ever reaches the audit log, the steps,
  or the approvals table. The test caught a real bug: a gated
  download executes at approval time, outside any turn, so the Done
  card's filename now comes from the URL on the re-call (see
  `_sanitise_action`).
- `tests/test_browser_use_driver.py` (13 tests) — cell templates
  (exact CDP calls), env hardening (telemetry/update-check off, no
  cloud), domain allow-list (demo loopback in, other loopback out,
  non-http out), the `<secret:name>` placeholder. No live browser.
- `tests/test_demo_invoices.py` (7 tests) — login, list, PDF validity
  (header, xref offsets, amounts), download, move-date confirmation.
- Full Dot suite: **177 passed, 2 skipped, 0 failed** (Nov 24).
  Two existing tests were updated for the new feature, not weakened:
  the skills count 15 → 16, and the P0 auth test lists the demo
  portal as the deliberate loopback-only public exception.
- Frontend: `npm run build` (tsc + vite) clean; the pane is a new
  "Browser Agent" sidebar section with the run status, steps, the
  pending approval card with its secret box, and the Done card.

## Live proof (this VM, Nov 24 — no Ollama here, so no model)

Real server (this tree, port 8898) serves the demo portal; real
Chromium (Playwright's cached binary, via `ORA_DOT_BROWSER_EXECUTABLE`)
driven by Dot's browser-use driver through `browser.open_page` /
`fill_field` / `click_element` / `download_file`: login → list
(3 unpaid, $27,615.50) → PDF download (real PDF, 950 bytes, in Dot's
downloads dir) → move-date → confirmation PD-58213 on the page.
**PASS, exit 0, twice** (proof script
`~/workspace/tmp/dot-browser-agent/live/proof.py`). The model loop
itself is proven only by the scripted tests above — live on Teji's PC
with qwen3:8b is still owed.

The proof caught 4 real driver bugs, all fixed in this branch with a
regression test each:
1. **Deadlock (critical):** every public driver method took a plain
   `threading.Lock` and then called `start()`, which took it again —
   the first call hung forever. Fix: `threading.RLock`.
2. **`bu` does not exist:** `bu` is only in the REPL in ultrafast
   mode (`BU_MODE=ultrafast`); in default mode `bu.settle()` raised
   `NameError` and killed every navigation cell. Fix: a plain-CDP
   `document.readyState` poll.
3. **Wrong CDP shape:** browser-use's `cdp()` already unwraps one
   level — an evaluate comes back as `{'result': {'value': ...}}`,
   not the raw two-level shape. Direct indexing raised `KeyError`
   mid-navigation. Fix: the defensive `_v()` accessor.
4. **Downloads went to ~/Downloads:** only the Agent sets
   `browser._downloads_dir`; Dot does not use Agent. Fix: set it in
   `_start_async` before `start()` (Chrome `setDownloadBehavior`
   `allowAndName` to the workspace downloads dir). Also fixed: an
   attachment download never navigates the tab, so the old
   contentType check read the previous page's type and refused real
   files; and a form-submit click needs a 0.5 s pause before the
   readyState poll or it reports the old URL.

## Needs Teji (after this build)

- Live demo on his PC (real Chrome + qwen3:8b): run the invoice demo,
  watch the approval cards, approve each step, confirm the Done card.
  Only then pick the first real site.
- First real site + password route (Chrome saved logins vs type each time).
