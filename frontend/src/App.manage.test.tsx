import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// CV-3: Ctrl+K has "Manage tokens" and it opens the Secrets pane, where
// the saved credentials are listed.

type Json = Record<string, unknown>;
function install(extra: Record<string, Json>) {
  installHealthyFetch();
  const base = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const hit = extra[raw.split("?")[0]];
    if (hit) return { ok: true, status: 200, clone() { return this; }, json: async () => hit } as Response;
    return base(input, init);
  }) as typeof fetch;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
});
afterEach(() => cleanup());

describe("Ctrl+K Manage tokens (CV-3)", () => {
  it("lists the command and opens the Secrets pane with the credential rows", async () => {
    install({
      "/api/vault/totp": { totp: [] },
      "/api/vault/notes": { notes: [] },
      "/api/vault": { logins: [], accounts: [{ id: 4, platform: "github", account_id: "org-pat", site: "github.com", password_masked: "••••••••", created_at: "2026-12-16T00:00:00Z" }] },
      "/api/vault/credentials": { credentials: [{ id: 4, service: "github.com", name: "org-pat", kind: "pat", status: "expired", test_message: "", checked_at: null, last_used_at: null, created_at: "2026-12-16T00:00:00Z" }] },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const box = await screen.findByPlaceholderText(/type a command/i);
    fireEvent.change(box, { target: { value: "Manage tokens" } });
    fireEvent.click(await screen.findByText("Manage tokens"));
    expect(await screen.findByText("org-pat")).toBeTruthy();
    expect(await screen.findByText("Status: expired")).toBeTruthy();
  });
});
