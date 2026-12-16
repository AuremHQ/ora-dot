# Phase 4+5 — Admin panel, encrypted backup, hardening

Status: DRAFT PR, not merged, not wired into `main.py`/`App.tsx`.
Colours untouched. New files only (Phase 0–3 lanes run in parallel).

## What exists on main ff32da6c (verified)
Single-user product: `backup.py` (passphrase backup), `wipe.py`,
`sessions.py` (device sessions), `audit.py`, `vault.py`. No multi-user
accounts, no admin, no quota, no invite — those are Phase 0–3.

## What this lane built
`backend/ora_dot/admin45/` — `interfaces.py` (ports Phase 0–3 must
implement), `store.py` (reference SQLite implementation, tables
prefixed `admin45_`, so every rule is really tested), `service.py`
(admin rules), `api.py` (FastAPI router factory), `backup45.py`
(encrypted daily backup), `hardening.py`, `leak_matrix.py`.
`frontend/src/components/AdminPanel45.tsx` (standalone, inherits theme).

Admin: users list (usage + sessions, **no chat**), invite (hashed
token, 72h, single-use), suspend (**live sessions revoked in the same
call**, and `session_valid` also re-checks status), unsuspend, role
(owner-only changes), quota, password reset (revokes sessions),
export-then-delete, logs filter + CSV/JSON export.

**Chat rule:** default admin view = logs + usage only. Chat needs a
written reason (10+ chars) + `disclosure_ack=true`; the audit row is
written *before* messages return. Disclosure text lives in
`service.CHAT_DISCLOSURE` and is served to the panel so UI/docs/user
wording cannot drift.

**Backup:** passphrase mandatory (PBKDF2-HMAC-SHA256 200k + Fernet,
same scheme as existing `backup.py`), sqlite backup-API snapshot,
sha256 manifest, verify-before-write restore, traversal members
refused, **retention 30 days**, `run_daily_if_due` (one per UTC day,
restore-tested immediately — a corrupt backup fails the same day).

**Delete semantics (plain):** delete wipes live data immediately,
after a recorded export. Copies inside encrypted backups taken before
the delete can remain for **at most the 30-day retention**, then those
backups are pruned. Tombstones are kept outside the backup
(`tombstones.json` beside backups + live table); restore re-applies
them, so an old backup can never resurrect a deleted user. Audit rows
about the delete are kept (they contain no chat content).

**Hardening:** brute-force lockout (account + IP, exponential,
generic error), CSRF double-submit on every mutation, path-traversal
`safe_join` + zip-member checks, enumeration-safe login/reset
(identical message/shape, dummy PBKDF2 for unknown emails), atomic
quota reservation (BEGIN IMMEDIATE — concurrent reservations cannot
overshoot), owner recovery codes (hashed, single-use) + dry-run drill.

**Leak matrix:** `leak_matrix.MATRIX` — 39 cells (actor × action ×
self/other/owner) executed against the real service in tests; a new
admin surface must add its row.

## Integration note for Phase 0–3 (what is NOT done, honestly)
1. `main.py`: `app.include_router(build_admin_router(service, current_actor))`
   where `current_actor(request)` is Phase 0–3 session auth.
2. Replace reference-store ports with Phase 0–3 implementations:
   `UserStore`, `SessionRevoker` (must revoke immediately),
   `ChatReader`, `UsageReader`, `UserDataPort` (export/wipe of real
   per-user data). Service rules stay as-is.
3. Invite/reset token delivery by email = Phase 0–3 mailer; today the
   token is returned once to the admin.
4. `AdminPanel45.tsx` mount in App + CSRF cookie issuance on login.
5. Scheduler: call `run_daily_if_due(...)` daily with the backup
   passphrase from the vault/settings; alert on failure.
6. Until 1–5 land, this is a tested module, **not** a live admin panel.
