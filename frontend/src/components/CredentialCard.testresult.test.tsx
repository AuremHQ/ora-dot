import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ vault: { cardCredential: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import CredentialCard from "./CredentialCard";

const SECRET = "github_pat_STUBSECRET0123456789";

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

async function saveWith(test: unknown) {
  api.vault.cardCredential.mockResolvedValue({ ok: true, account: {}, test });
  render(<CredentialCard service="github" kind="pat" />);
  fireEvent.change(screen.getByLabelText(/token or key/i), { target: { value: SECRET } });
  fireEvent.click(screen.getByRole("button", { name: /save/i }));
  await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
  return screen.getByRole("status").textContent ?? "";
}

describe("CredentialCard test-on-save (CV-1)", () => {
  it("works: says the token works", async () => {
    const t = await saveWith({ status: "works", message: "Token works ✓", flagged: false });
    expect(t).toMatch(/Token works/);
    expect(t).toMatch(/saved/i);
  });

  it("expired: says expired and does NOT say Dot can use it", async () => {
    const t = await saveWith({
      status: "expired",
      message: "Expired ✗ — the service rejected this token (401). Make a new one and save it again.",
      flagged: true,
    });
    expect(t).toMatch(/Expired/);
    expect(t).toMatch(/saved/i);
    expect(t).not.toMatch(/Dot can use it now/);
  });

  it("insufficient: shows the permission message", async () => {
    const t = await saveWith({
      status: "insufficient",
      message: "Permission insufficient — the service refused (403). Give the token Contents = Read.",
      flagged: true,
    });
    expect(t).toMatch(/Permission insufficient/);
    expect(t).not.toMatch(/Dot can use it now/);
  });

  it("network: saved, not tested, token is not called bad", async () => {
    const t = await saveWith({
      status: "network",
      message: "Network ✗ — could not reach the service just now. The token is saved; it was not tested.",
      flagged: false,
    });
    expect(t).toMatch(/Network/);
    expect(t).not.toMatch(/Expired/);
  });

  it("untested service: plain saved line", async () => {
    const t = await saveWith({ status: "untested", message: "Saved — no automatic test exists for this service yet.", flagged: false });
    expect(t).toMatch(/saved/i);
  });

  it("no test field (older server): still the plain saved line", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: {} });
    render(<CredentialCard service="github" kind="pat" />);
    fireEvent.change(screen.getByLabelText(/token or key/i), { target: { value: SECRET } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
    expect(screen.getByRole("status").textContent).toMatch(/Dot can use it now/);
  });

  it("a hostile message is text, and the secret is never on screen", async () => {
    const t = await saveWith({ status: "works", message: "<img src=x onerror=alert(1)>", flagged: false });
    expect(t).toContain("<img");
    expect(document.querySelector("img")).toBeNull();
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it("a non-string message falls back to a safe line", async () => {
    const t = await saveWith({ status: "works", message: { x: 1 }, flagged: false });
    expect(t).not.toContain("[object");
  });
});
