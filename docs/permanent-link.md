# Dot permanent link — dot.auremcto.com

> **Chunk 1 of 5. Config, docs, scripts, offline page only.**
> No app code changes, no colour changes, nothing goes live by
> merging this. The link works only after the one-time PC setup
> below, and only while the PC is on.

## Why

Dot on the phone today rides a Tailscale link over plain HTTP.
Phone browsers only allow the mic on secure HTTPS pages, so the
mic stays off. One permanent HTTPS link fixes that and ends the
"which link today?" problem:

```
phone browser ──HTTPS──> dot.auremcto.com (Cloudflare)
                              │  Cloudflare Tunnel (outbound from PC,
                              │  no open ports, no port forwarding)
                              ▼
                         cloudflared on the PC
                              │
                              ▼
                         Dot on http://127.0.0.1:8898 (unchanged)
```

Dot itself does not move. Model, files, vault — all stay on the PC.
HTTPS ends at Cloudflare, so the phone gets a secure page (mic
works) while Dot still sees loopback HTTP, exactly as today.

## What Chunk 1 contains

| File | What it is |
|---|---|
| `deploy/cloudflare-tunnel/config.example.yml` | Tunnel config template: `dot.auremcto.com` → `http://127.0.0.1:8898`, everything else 404. Placeholders only, no real IDs. |
| `deploy/cloudflare-tunnel/setup-dot-tunnel.ps1` | One-time PC setup, run by hand. Stops at the first problem, never overwrites an existing config. |
| `deploy/cloudflare-tunnel/check-dot-link.ps1` | Read-only check of both ends, plain-words verdict. |
| `deploy/cloudflare-tunnel/offline.html` | "Dot is offline" page in the app's existing colours. See the honest limit below. |
| `tests/test_permanent_link.py` | Pins the hostname, port, 404 catch-all, no-secrets, and existing-colours-only rules. |

## Before setup: the DNS prerequisite (read this first)

A tunnel hostname only resolves on the public internet when its
DNS record is **Cloudflare-proxied** (orange cloud) in the same
Cloudflare account that owns the tunnel. A CNAME added at another
DNS host is not enough — it resolves to Cloudflare-internal
addresses that never answer publicly. This was proven the hard
way with the deploy tunnel in November.

So one of these must be true before `setup-dot-tunnel.ps1` can
finish its DNS step:

1. The **auremcto.com zone** is in the Cloudflare account used for
   the tunnel (nameservers pointed at Cloudflare), **or**
2. a subdomain zone / partial setup puts just `dot.auremcto.com`
   under Cloudflare's control.

Moving the whole auremcto.com zone is a DNS decision with live-site
risk (the apex is already behind Cloudflare through the current
host). **Chunk 1 does not make that decision and changes no DNS.**
If the zone is not ready, the setup script stops at the DNS step
with a plain message and changes nothing else.

## One-time setup (on the PC, by hand)

1. Install cloudflared: `winget install Cloudflare.cloudflared`
2. Start Dot. Confirm `http://127.0.0.1:8898/api/health` answers.
3. Run `deploy\cloudflare-tunnel\setup-dot-tunnel.ps1`.
   - Browser opens once for Cloudflare sign-in — pick the account
     that holds the auremcto.com zone.
   - It creates tunnel `ora-dot`, routes `dot.auremcto.com`,
     writes `%USERPROFILE%\.cloudflared\config.yml` (only if none
     exists — an existing config is never overwritten), and sets
     `ORA_DOT_PUBLIC_URL=https://dot.auremcto.com` so the pairing
     QR points at the permanent link.
   - Service install needs an admin PowerShell; the script says so
     and prints the one command if the window is not admin.
4. Restart Dot (so it picks up `ORA_DOT_PUBLIC_URL`).
5. Run `check-dot-link.ps1`. Both ends should answer 200.
6. Open `https://dot.auremcto.com` on the phone and pair it
   (existing pairing flow — see Security).

Rollback: stop/disable the cloudflared service, delete the
`dot.auremcto.com` DNS record in Cloudflare, and clear
`ORA_DOT_PUBLIC_URL`. Dot on the PC is untouched either way.

## When the PC is off — honest limit

Dot runs on the PC. PC off or asleep = Dot offline, and **no page
served by the PC can say so**, because the PC is off. What the
phone actually sees then is Cloudflare's own tunnel error
(1033 / 530), not our page.

`offline.html` in this chunk is ready for the two places that can
serve it: a Cloudflare custom error page (paid-plan feature), or
the Chunk 5 customer relay, which can answer "Dot is offline"
itself. Until one of those exists, the plain truth for the phone
is: Cloudflare error page = PC is off. `check-dot-link.ps1` says
the same in words when run on the PC.

## Security — what stays, what comes next

- **Pairing gate stays.** A phone on `dot.auremcto.com` is a
  non-loopback Host, so the existing gate
  (`backend/ora_dot/access.py`) applies unchanged: unpaired phone
  gets the pairing page / `401` on `/api/`, paired phone proves
  itself with its device token. Chunk 1 opens no new hole — it
  only gives the tunnel a stable name. The known Host-header limit
  documented in `access.py` is unchanged by this chunk.
- **Secrets stay on the PC.** Tunnel credentials JSON and the real
  `config.yml` live in `%USERPROFILE%\.cloudflared\`. Never commit
  them, never paste them in chat. The repo holds placeholders only;
  `tests/test_permanent_link.py` fails if a secret-shaped value
  lands in any Chunk 1 file.
- **Next chunks** (not in this PR): 2 = session login (pair once,
  90-day cookie, device list + revoke), 3 = per-user isolation,
  4 = admin, 5 = customer relay (which also serves the offline
  page for real).

## Verify

```
python -m pytest tests/test_permanent_link.py -q
```

On the PC after setup: `check-dot-link.ps1`, then open the link
on the phone — pairing page first, Dot after pairing, mic on.
