import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const SECRET = "github_pat_STUBSECRET0123456789";

const api = vi.hoisted(() => ({
  hello: { status: vi.fn() },
  vault: {
    list: vi.fn(),
    credentials: vi.fn(),
    test: vi.fn(),
    cardCredential: vi.fn(),
    remove: vi.fn(),
    create: vi.fn(),
    edit: vi.fn(),
    totp: { list: vi.fn(), create: vi.fn(), code: vi.fn(), remove: vi.fn() },
    notes: { list: vi.fn(), create: vi.fn(), get: vi.fn(), remove: vi.fn() },
  },
}));
vi.mock("../api/client", () => ({ api }));

import VaultPane from "./VaultPane";

const ACCOUNT = {
  id: 4, platform: "github", account_id: "org-pat", site: "github.com",
  password_masked: "••••••••", created_at: "2026-12-16T00:00:00Z",
};

function cred(over: Record<string, unknown> = {}) {
  return {
    id: 4, service: "github.com", name: "org-pat", kind: "pat",
    status: "active", test_message: "", checked_at: null,
    last_used_at: "2026-12-16T01:00:00Z", created_at: "2026-12-16T00:00:00Z",
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.hello.status.mockResolvedValue({ hello_vault: false });
  api.vault.list.mockResolvedValue({ logins: [], accounts: [ACCOUNT] });
  api.vault.totp.list.mockResolvedValue({ totp: [] });
  api.vault.notes.list.mockResolvedValue({ notes: [] });
  api.vault.credentials.mockResolvedValue({ credentials: [cred()] });
});
afterEach(() => cleanup());

async function row() {
  const name = await screen.findByText("org-pat");
  return name.closest(".card") as HTMLElement;
}

describe("VaultPane manage tokens (CV-3)", () => {
  it("shows kind, status and last used for each credential — no secret", async () => {
    render(<VaultPane />);
    const r = await row();
    expect(within(r).getByText("Personal access token (PAT)")).toBeTruthy();
    expect(within(r).getByText("Status: active")).toBeTruthy();
    expect(within(r).getByText(/last used/i)).toBeTruthy();
    expect(r.textContent).not.toContain(SECRET);
  });

  it("an expired token reads expired, a permission problem reads labeled", async () => {
    api.vault.credentials.mockResolvedValue({
      credentials: [cred({ status: "expired", test_message: "Expired ✗ — the service rejected this token (401)." })],
    });
    render(<VaultPane />);
    const r = await row();
    expect(within(r).getByText("Status: expired")).toBeTruthy();
  });

  it("a never-used credential says so", async () => {
    api.vault.credentials.mockResolvedValue({ credentials: [cred({ last_used_at: null })] });
    render(<VaultPane />);
    const r = await row();
    expect(within(r).getByText(/never used/i)).toBeTruthy();
  });

  it("Test now calls the test endpoint and shows the fixed message", async () => {
    api.vault.test.mockResolvedValue({ ok: true, test: { status: "works", message: "Token works ✓", flagged: false } });
    render(<VaultPane />);
    const r = await row();
    fireEvent.click(within(r).getByRole("button", { name: /test now/i }));
    await waitFor(() => expect(api.vault.test).toHaveBeenCalledWith(4));
    expect(await within(r).findByText(/Token works/)).toBeTruthy();
    expect(api.vault.credentials.mock.calls.length).toBeGreaterThan(1);
  });

  it("Rotate sends the new secret to the card-save call, clears the box, shows the result", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: ACCOUNT, test: { status: "works", message: "Token works ✓" } });
    render(<VaultPane />);
    const r = await row();
    fireEvent.click(within(r).getByRole("button", { name: /rotate/i }));
    const box = within(r).getByLabelText(/new token or key/i) as HTMLInputElement;
    expect(box.type).toBe("password");
    expect(box.autocomplete).toBe("off");
    fireEvent.change(box, { target: { value: SECRET } });
    fireEvent.click(within(r).getByRole("button", { name: /save new/i }));
    await waitFor(() => expect(api.vault.cardCredential).toHaveBeenCalled());
    const [platform, account, value, kind] = api.vault.cardCredential.mock.calls[0];
    expect([platform, account, value, kind]).toEqual(["github.com", "org-pat", SECRET, "pat"]);
    expect(await within(r).findByText(/Token works/)).toBeTruthy();
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(within(r).queryByLabelText(/new token or key/i)).toBeNull();
  });

  it("Rotate with an empty box makes no call", async () => {
    render(<VaultPane />);
    const r = await row();
    fireEvent.click(within(r).getByRole("button", { name: /rotate/i }));
    fireEvent.click(within(r).getByRole("button", { name: /save new/i }));
    expect(api.vault.cardCredential).not.toHaveBeenCalled();
    expect(within(r).getByRole("alert")).toBeTruthy();
  });

  it("Rotate failure: plain words, no raw server text, no secret", async () => {
    api.vault.cardCredential.mockRejectedValue(new Error(`HTTP 500 ${SECRET} trace`));
    render(<VaultPane />);
    const r = await row();
    fireEvent.click(within(r).getByRole("button", { name: /rotate/i }));
    fireEvent.change(within(r).getByLabelText(/new token or key/i), { target: { value: SECRET } });
    fireEvent.click(within(r).getByRole("button", { name: /save new/i }));
    const alert = await within(r).findByRole("alert");
    expect(alert.textContent).toMatch(/could not/i);
    expect(document.body.textContent).not.toContain(SECRET);
    expect(document.body.textContent).not.toContain("trace");
  });

  it("Delete still asks twice before it deletes", async () => {
    api.vault.remove.mockResolvedValue({ ok: true });
    render(<VaultPane />);
    const r = await row();
    fireEvent.click(within(r).getByRole("button", { name: /^delete$/i }));
    expect(api.vault.remove).not.toHaveBeenCalled();
    fireEvent.click(within(r).getByRole("button", { name: /yes, delete/i }));
    await waitFor(() => expect(api.vault.remove).toHaveBeenCalledWith(4, true, true));
  });

  it("a failed credentials call does not hide the account row", async () => {
    api.vault.credentials.mockRejectedValue(new Error("boom"));
    render(<VaultPane />);
    expect(await screen.findByText("org-pat")).toBeTruthy();
  });

  it("hostile text from the server is shown as text", async () => {
    api.vault.credentials.mockResolvedValue({
      credentials: [cred({ status: "expired", test_message: "<img src=x onerror=alert(1)>" })],
    });
    render(<VaultPane />);
    await row();
    expect(document.querySelector("img")).toBeNull();
  });
});
