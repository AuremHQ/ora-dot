# ORA Dot Companion — Chrome Extension (Manifest v3)

Do things in the browser on your behalf — only when you ask. Wired to
ORA Dot on this PC (`http://127.0.0.1:8898`). Nothing runs without
your approval.

## Install (Chrome, on the same PC as Dot)

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and pick this `extension/` folder.
4. Open ORA Dot once in Chrome (`http://127.0.0.1:8898`) — that sets
   the desktop cookie the extension uses to prove it is you.

## How auth works

- The extension reads the `od_desktop` cookie Chrome already holds
  for Dot (set when Dot opens in this browser) and sends it as the
  `x-ora-dot-token` header. No token is stored by the extension, and
  no token ever appears in any response.
- If Dot has never opened in this browser, the cookie is missing and
  every call says so plainly: "open ORA Dot in Chrome first".

## What it can do

- `GET /api/extension/status` — is Dot up, is the browser running,
  how many approvals are waiting.
- `POST /api/extension/action` — one gated tool call: `browser_open`,
  `browser_read`, `browser_click`, `browser_fill`, `browser_download`,
  `browser_close`, `gui_move`, `gui_click`, `gui_double_click`,
  `gui_scroll`, `gui_type`, `gui_key`. Anything else is refused.
- An action without approval does NOT run — it opens a pending
  approval card in Dot instead. Deletes still need two confirmations.
- The content script runs only on Dot's own page and only answers
  "what page is this"; it never clicks, types, or changes anything.

## Honest limits

- Validated on this VM with `node --check` + manifest parse only.
  A live Chrome load was NOT possible here — load it in Chrome on
  the PC and confirm the popup says "Connected to Dot on this PC."
- The popup never runs a tool itself; it only opens Dot.
