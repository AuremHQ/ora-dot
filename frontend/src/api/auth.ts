// G3 — multi-user auth API (auth_v2 routes). Colours/theme untouched:
// these are only fetch helpers, the UI is in AuthGate.tsx.
//
// Token rule: invite/reset token URL fragment (#token=...) so it never reaches the server log / history sync.
// AuthGate reads it and strips it from the URL at once; the token
// is never kept in localStorage / sessionStorage — only in
// component state, cleared as soon as claim/confirm is done.

export type AuthUser = {
  id: number;
  name: string;
  role: "owner" | "member";
  status: string;
  created_at: string;
};

function csrf(): string {
  const m = document.cookie.match(/(?:^|; )od_csrf=([^;]*)/);
  return m ? decodeURIComponent(m[1]) : "";
}

async function post(path: string, body: unknown): Promise<Record<string, unknown>> {
  const r = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrf(),
    },
    body: JSON.stringify(body),
  });
  const data: Record<string, unknown> = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.error === "string" ? data.error : `HTTP ${r.status}`);
  return data;
}

export async function bootstrapStatus(): Promise<{ owner_exists: boolean }> {
  const r = await fetch("/auth/bootstrap-status");
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

export async function me(): Promise<AuthUser | null> {
  const r = await fetch("/auth/me");
  if (r.status === 401) return null;
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

export function login(name: string, password: string) {
  return post("/auth/login", { name, password });
}

export function claimInvite(token: string, name: string, password: string) {
  return post("/auth/invite/claim", { token, name, password });
}

export function confirmReset(token: string, newPassword: string) {
  return post("/auth/reset/confirm", {
    token,
    new_password: newPassword,
  });
}

export function logout() {
  return post("/auth/logout", {});
}

/** Take the invite/reset token out of the URL and clean the URL
 * at once. Fragment (#token=) first; the old ?token= also works
 * but is stripped. The token is returned to keep in memory only. */
export function takeTokenFromUrl(): string {
  const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const query = new URLSearchParams(window.location.search);
  const token = hash.get("token") || query.get("token") || "";
  if (token || window.location.hash || query.has("token")) {
    query.delete("token");
    const clean =
      window.location.pathname +
      (query.toString() ? `?${query.toString()}` : "");
    window.history.replaceState(null, "", clean);
  }
  return token;
}
