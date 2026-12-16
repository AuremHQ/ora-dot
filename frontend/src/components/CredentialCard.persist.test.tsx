import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ vault: { cardCredential: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import CredentialCard from "./CredentialCard";

const SECRET = "github_pat_PERSISTCANARY0123456789abcdefXYZ";

let writes: string[] = [];
function spyStorage() {
  const real = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, k: string, v: string) {
    writes.push(`${k}=${v}`);
    return real.call(this, k, v);
  });
}

function everywhere(): string {
  const stores: string[] = [];
  for (const s of [window.localStorage, window.sessionStorage]) {
    for (let i = 0; i < s.length; i++) {
      const k = s.key(i) as string;
      stores.push(`${k}=${s.getItem(k)}`);
    }
  }
  return [
    document.body.innerHTML,
    document.body.textContent ?? "",
    document.cookie,
    window.location.href,
    JSON.stringify(window.history.state),
    ...stores,
    ...writes,
  ].join("\n");
}

beforeEach(() => {
  vi.clearAllMocks();
  writes = [];
  window.localStorage.clear();
  window.sessionStorage.clear();
  spyStorage();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function type(v: string) {
  fireEvent.change(screen.getByLabelText(/token or key/i), { target: { value: v } });
}

describe("CredentialCard never keeps the secret (CV-4)", () => {
  it("typing alone writes nothing to storage, cookies, URL or history", () => {
    render(<CredentialCard service="github" kind="pat" />);
    type(SECRET);
    // the secret exists only as the live value of the password box
    expect((screen.getByLabelText(/token or key/i) as HTMLInputElement).value).toBe(SECRET);
    const dump = everywhere().replace(/value="[^"]*"/g, "");
    expect(dump).not.toContain(SECRET);
    expect(writes.join("\n")).not.toContain(SECRET);
  });

  it("leaving the card mid-typing leaves nothing behind", () => {
    const { unmount } = render(<CredentialCard service="github" kind="pat" />);
    type(SECRET);
    unmount();
    expect(everywhere()).not.toContain(SECRET);
  });

  it("after a good save the box is gone and the secret is nowhere", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: {}, test: { status: "works", message: "Token works ✓" } });
    render(<CredentialCard service="github" kind="pat" />);
    type(SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
    expect(screen.queryByLabelText(/token or key/i)).toBeNull();
    expect(everywhere()).not.toContain(SECRET);
  });

  it("after a FAILED save the secret is not echoed into the page text or storage", async () => {
    api.vault.cardCredential.mockRejectedValue(new Error(`HTTP 422 {"credential":"${SECRET}"}`));
    render(<CredentialCard service="github" kind="pat" />);
    type(SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await screen.findByRole("alert");
    const dump = everywhere().replace(/value="[^"]*"/g, "");
    expect(dump).not.toContain(SECRET);
  });

  it("a server error body that contains the secret is never shown", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: false, error: `bad ${SECRET}` });
    render(<CredentialCard service="github" kind="pat" />);
    type(SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await screen.findByRole("alert");
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it("a server test message that echoes the secret is not shown as-is", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: {}, test: { status: "works", message: `ok ${SECRET}` } });
    render(<CredentialCard service="github" kind="pat" />);
    type(SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it("reload: a saved card shows 'Token saved ✓' with an empty, absent secret box", () => {
    render(<CredentialCard service="github" kind="pat" saved />);
    expect(screen.getByRole("status").textContent).toMatch(/Token saved ✓/);
    expect(screen.queryByLabelText(/token or key/i)).toBeNull();
    expect(everywhere()).not.toContain(SECRET);
  });

  it("the saved card state sent to the server never carries the secret", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: {} });
    const onSaved = vi.fn();
    render(<CredentialCard service="github" kind="pat" onSaved={onSaved} />);
    type(SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(JSON.stringify(onSaved.mock.calls)).not.toContain(SECRET);
  });
});
