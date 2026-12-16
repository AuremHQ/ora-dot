# Auth V2 Phase 1 — users / invite / login: integration note

Status: DRAFT PR, not merged, not wired into the running app yet.
Colours/frontend untouched. This lane deliberately did NOT edit
`main.py`, `access.py`, `pairing.py`, `sessions.py`, `database.py`
or anything under `frontend/` because Phase 0 is changing those in
parallel. The only shared file touched is `requirements.txt`
(one added line: `argon2-cffi`).

## What is in this PR

- `backend/ora_dot/auth_v2/service.py` — the whole rule set:
  users table (`auth_v2_users`), one-time 128-bit invite tokens
  (SHA-256 hash only, 24 h), claim with name + password
  (argon2id, min 10), one generic error for unknown user / wrong
  password / suspended / bad invite (dummy argon2 verify for
  unknown names, so timing does not leak), session rotation on
  login, 30 min idle + 14 day absolute session limits, password
  change and reset revoke ALL sessions, one-time 30 min reset
  links, session list + revoke, suspend kills the live session on
  the next DB-verified request, 5 wrong invite/logins lock the IP
  for 15 min (same generic error during lockout).
- `backend/ora_dot/auth_v2/router.py` — FastAPI routes, cookie
  `od_user_session`: Secure, HttpOnly, SameSite=Lax, Path=/,
  Max-Age 14 days. Routes: `POST /auth/invites` (owner),
  `POST /auth/invite/claim`, `POST /auth/login`, `POST /auth/logout`,
  `GET /auth/me`, `GET /auth/users` (owner),
  `POST /auth/users/{id}/suspend|unsuspend|reset-link` (owner),
  `POST /auth/password/change`, `POST /auth/reset/request`
  (always the same answer), `POST /auth/reset/confirm`,
  `GET /auth/sessions`, `DELETE /auth/sessions/{id}`.
- `backend/ora_dot/auth_v2/cli.py` — owner recovery from the local
  console only (`recover-owner`, `create-invite`). Password via
  getpass, never argv/env. No network route to recovery exists.
- `tests/test_auth_v2_phase1.py` — 24 tests, standalone (imports
  only `ora_dot.auth_v2`, never `main`/`access`).

Tables are `auth_v2_*`, `CREATE TABLE IF NOT EXISTS`, no schema
version claimed — same pattern as `device_sessions`, so no
migration-number collision with Phase 0. The service opens its own
SQLite connections to the same DB file (WAL + busy_timeout, like
`database.py`) so invite claim / reset use are atomic
(`UPDATE ... WHERE used_at IS NULL`, rowcount checked).

## Integration steps (after Phase 0 lands)

1. In `main.py`: build one service and mount the router.

   ```python
   from .auth_v2 import AuthService
   from .auth_v2.router import make_router
   auth = AuthService(settings.db_path)
   app.include_router(make_router(auth))  # secure_cookie=True default
   ```

2. In the access middleware: treat a valid `od_user_session`
   cookie as an authenticated user. Call
   `auth.verify_session(cookie)` on EVERY request (it hits the DB;
   that is what makes suspend/revoke instant) and attach the
   returned user (id/name/role) as the actor for audit + gates.
   Exempt only `POST /auth/login`, `POST /auth/invite/claim`,
   `POST /auth/reset/request`, `POST /auth/reset/confirm` from the
   user-session requirement — and keep the existing Host/Origin
   checks on them (SameSite=Lax alone is not the CSRF defence for
   state-changing routes; the Origin allowlist in `access.py` is).
3. Client IP for rate limiting: the router uses
   `request.client.host`. Behind the tunnel that may be the proxy
   for everyone, which would make one person's 5 failures lock out
   all. Before go-live, decide the trusted-proxy rule (only honour
   `X-Forwarded-For` from the known tunnel hop) and pass the real
   client IP through. Do NOT trust `X-Forwarded-For` blindly.
4. First owner: run once on the owner's computer:
   `python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 recover-owner`
   then create invites from the UI route or the CLI. There is no
   self-signup.
5. Audit: log invite created/claimed, login success/failure,
   suspend, reset issued/used, session revoked — actor + user id
   only, never tokens or passwords (audit.py redacts, but do not
   pass secrets in the first place).
6. Frontend (separate lane, colours untouched): login page,
   invite-claim page (`?token=` from the invite link — strip the
   token from the URL after claim), sessions list, change
   password. The invite/reset token travels in the link the owner
   hands over; `POST /auth/reset/request` never returns a token,
   so a mail phase can deliver it later without changing the API.
7. Local plain-HTTP dev only: `make_router(auth, secure_cookie=False)`
   or the browser drops the Secure cookie. Production keeps True.

## Known limits, stated plainly

- Reset links are owner-issued (no email delivery yet);
  `reset/request` is enumeration-safe but delivers nothing until a
  mail phase exists.
- Rate limiting is per IP (login also per IP+name). A shared NAT
  shares the lockout; see step 3 for the tunnel IP decision.
- A taken name on invite claim returns the same generic invite
  error (no enumeration) and does not burn the invite; the person
  retries with another name.
- Existing device pairing sessions (`od_session`, 90-day) are
  untouched; how device sessions and user sessions combine is a
  Phase 0/integration decision, not changed here.
