import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ vault: { cardCredential: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import CredentialCard from "./CredentialCard";

const SECRET = "github_pat_STUBSECRET0123456789";

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

function type(label: RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

describe("CredentialCard", () => {
  it("asked by Dot: names the service and kind, shows the reason as text", () => {
    render(
      <CredentialCard
        service="github"
        kind="pat"
        reason={'<img src=x onerror=alert(1)> read the repos'}
      />,
    );
    expect(screen.getByText(/needs a personal access token \(PAT\) for github/i)).toBeTruthy();
    expect(screen.getByText(/read the repos/)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
    expect((screen.getByLabelText(/service/i) as HTMLInputElement).readOnly).toBe(true);
  });

  it("github: tells which token to make (fine-grained, read-only)", () => {
    render(<CredentialCard service="github" kind="pat" />);
    expect(screen.getByText(/fine-grained/i)).toBeTruthy();
    expect(screen.getByText(/read/i, { selector: "p, small, li" })).toBeTruthy();
  });

  it("the secret box is a password box and never autofills", () => {
    render(<CredentialCard service="github" kind="pat" />);
    const box = screen.getByLabelText(/token or key/i) as HTMLInputElement;
    expect(box.type).toBe("password");
    expect(box.autocomplete).toBe("off");
  });

  it("save sends service, label and the value to the vault only, then clears the box", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: {} });
    const onSaved = vi.fn();
    render(<CredentialCard service="github" kind="pat" onSaved={onSaved} />);
    type(/token or key/i, SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const [platform, label, value] = api.vault.cardCredential.mock.calls[0];
    expect(platform).toBe("github");
    expect(label.length).toBeGreaterThan(0);
    expect(value).toBe(SECRET);
    expect(screen.getByRole("status").textContent).toMatch(/saved/i);
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(screen.queryByLabelText(/token or key/i)).toBeNull();
  });

  it("empty value: no call, plain message", () => {
    render(<CredentialCard service="github" kind="pat" />);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(api.vault.cardCredential).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toMatch(/type/i);
  });

  it("vault locked (423): unlock offered in-card, no raw server text, box kept", async () => {
    api.vault.cardCredential.mockRejectedValue(new Error(`HTTP 423 ${SECRET} traceback`));
    render(<CredentialCard service="github" kind="pat" />);
    type(/token or key/i, SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    // 423 is not a dead end: the card offers Windows Hello unlock
    // right here and keeps the typed token for the retry.
    expect(await screen.findByRole("button", { name: /unlock vault/i })).toBeTruthy();
    expect(document.body.textContent).not.toContain("traceback");
    expect((screen.getByLabelText(/token or key/i) as HTMLInputElement).value).toBe(SECRET);
  });

  it("a double click saves once", async () => {
    let done: (v: unknown) => void = () => undefined;
    api.vault.cardCredential.mockReturnValue(new Promise((r) => (done = r)));
    render(<CredentialCard service="github" kind="pat" />);
    type(/token or key/i, SECRET);
    const btn = screen.getByRole("button", { name: /save/i });
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(api.vault.cardCredential).toHaveBeenCalledTimes(1);
    done({ ok: true });
    await screen.findByRole("status");
  });

  it("opened by the user (no service): service is editable and required", async () => {
    render(<CredentialCard />);
    const svc = screen.getByLabelText(/service/i) as HTMLInputElement;
    expect(svc.readOnly).toBe(false);
    type(/token or key/i, SECRET);
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(api.vault.cardCredential).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toMatch(/service/i);
  });

  it("already saved (after reload): shows saved, no input box", () => {
    render(<CredentialCard service="github" kind="pat" saved />);
    expect(screen.getByRole("status").textContent).toMatch(/saved/i);
    expect(screen.queryByLabelText(/token or key/i)).toBeNull();
  });
});
