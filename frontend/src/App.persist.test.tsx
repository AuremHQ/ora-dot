import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// CV-4: through the real App. The secret goes to ONE request (the vault
// save). No other request body, no storage, no cookie, no URL carries it
// — and after a reload the card says "Token saved ✓" with no secret box.

const SECRET = "github_pat_PERSISTCANARY0123456789abcdefXYZ";
type Json = Record<string, unknown>;

function install(cardState: Json) {
  installHealthyFetch();
  const base = globalThis.fetch;
  const calls: { path: string; body: string }[] = [];
  const conv = {
    id: "c8", title: "GitHub", read_only: false,
    messages: [{ id: 1, role: "assistant", content: "I need a token.", cards: [{ id: 9, kind: "credential", v: 1, state: cardState, stale: false }] }],
  };
  const answers: Record<string, Json> = {
    "/api/conversations": { conversations: [{ id: "c8", title: "GitHub", updated_at: "2026-12-16T00:00:00Z", message_count: 1 }] },
    "/api/conversations/c8": conv,
    "/api/vault/card-credential": { ok: true, account: {}, test: { status: "works", message: "Token works ✓" } },
    "/api/conversations/c8/cards/9/state": { ok: true },
  };
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    calls.push({ path, body: init?.body ? String(init.body) : "" });
    const hit = answers[path];
    if (hit) return { ok: true, status: 200, clone() { return this; }, json: async () => hit } as Response;
    return base(input, init);
  }) as typeof fetch;
  return calls;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
  window.localStorage.setItem("ora-dot-conversation-id", "c8");
});
afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

function storageText() {
  const out: string[] = [];
  for (const s of [window.localStorage, window.sessionStorage]) {
    for (let i = 0; i < s.length; i++) {
      const k = s.key(i) as string;
      out.push(`${k}=${s.getItem(k)}`);
    }
  }
  return out.join("\n");
}

describe("credential secret through the real app (CV-4)", () => {
  it("only the vault call carries the secret; a reload shows 'Token saved ✓' and no box", async () => {
    const calls = install({ service: "github", kind: "pat", reason: "read repos" });
    const first = render(<App />);
    const box = (await screen.findByLabelText(/token or key/i)) as HTMLInputElement;
    fireEvent.change(box, { target: { value: SECRET } });
    fireEvent.click(screen.getByRole("button", { name: /save token/i }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/vault/card-credential")).toBe(true));
    await screen.findByText(/Token works/);

    const carrying = calls.filter((c) => c.body.includes(SECRET)).map((c) => c.path);
    expect(carrying).toEqual(["/api/vault/card-credential"]);
    expect(storageText()).not.toContain(SECRET);
    expect(document.cookie).not.toContain(SECRET);
    expect(window.location.href).not.toContain(SECRET);
    expect(document.body.textContent).not.toContain(SECRET);
    const stateCall = calls.find((c) => c.path.endsWith("/cards/9/state"));
    expect(stateCall?.body ?? "").not.toContain(SECRET);

    // "reload": a brand-new App, the server now says the card is saved
    first.unmount();
    cleanup();
    install({ service: "github", kind: "pat", reason: "read repos", saved: true });
    render(<App />);
    expect(await screen.findByText(/Token saved ✓/)).toBeTruthy();
    expect(screen.queryByLabelText(/token or key/i)).toBeNull();
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(storageText()).not.toContain(SECRET);
  });
});
