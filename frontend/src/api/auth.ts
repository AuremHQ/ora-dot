// G3 — multi-user auth API (auth_v2 routes). Colours/theme untouched:
// ye sirf fetch helpers hain, UI AuthGate.tsx me hai.
//
// Token rule: invite/reset token URL fragment (#token=...) me aata
// hai taaki server log / history sync me na jaye. AuthGate use
// padhkar turant URL se hata deta hai; token kabhi localStorage /
// sessionStorage me nahi rakha jata — sirf component state me,
// claim/confirm hote hi saaf.

import { fetchWithRetry, OFFLINE_MESSAGE, UPDATE_MESSAGE, GATEWAY_STATUSES } from "./connection";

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
  // POST ek hi baar — login/claim dobara bhejkar duplicate nahi.
  let r: Response;
  try {
    r = await fetchWithRetry(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrf(),
    },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error(OFFLINE_MESSAGE);
  }
  const data: Record<string, unknown> = await r.json().catch(() => ({}));
  if (GATEWAY_STATUSES.has(r.status)) throw new Error(UPDATE_MESSAGE);
  if (!r.ok) throw new Error(typeof data.error === "string" ? data.error : "Login nahi ho paya — dobara try karo.");
  return data;
}

export async function bootstrapStatus(): Promise<{ owner_exists: boolean }> {
  let r: Response;
  try {
    r = await fetchWithRetry("/auth/bootstrap-status");
  } catch {
    throw new Error(OFFLINE_MESSAGE);
  }
  if (GATEWAY_STATUSES.has(r.status)) throw new Error(UPDATE_MESSAGE);
  if (!r.ok) throw new Error("Dot se jawab nahi aaya — dobara try karo.");
  return r.json();
}

export async function me(): Promise<AuthUser | null> {
  let r: Response;
  try {
    r = await fetchWithRetry("/auth/me");
  } catch {
    throw new Error(OFFLINE_MESSAGE);
  }
  if (r.status === 401) return null;
  if (GATEWAY_STATUSES.has(r.status)) throw new Error(UPDATE_MESSAGE);
  if (!r.ok) throw new Error("Dot se jawab nahi aaya — dobara try karo.");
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
