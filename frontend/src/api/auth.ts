// G3 — multi-user auth API (auth_v2 routes). Colours/theme untouched:
// ye sirf fetch helpers hain, UI AuthGate.tsx me hai.
//
// Token rule: invite/reset token URL fragment (#token=...) me aata
// hai taaki server log / history sync me na jaye. AuthGate use
// padhkar turant URL se hata deta hai; token kabhi localStorage /
// sessionStorage me nahi rakha jata — sirf component state me,
// claim/confirm hote hi saaf.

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

/** URL se invite/reset token nikalo aur URL turant saaf karo.
 * Fragment (#token=) pehle, purana ?token= bhi chalega par strip
 * hoga. Token return hota hai sirf memory me rakhne ke liye. */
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
