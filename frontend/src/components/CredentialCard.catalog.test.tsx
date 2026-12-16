import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ vault: { cardCredential: vi.fn(), services: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import CredentialCard from "./CredentialCard";

const CATALOG = [
  { id: "github", name: "GitHub", hint: "Make a fine-grained token on GitHub, read-only.", kind: "pat", testable: true },
  { id: "openai", name: "OpenAI / LLM", hint: "An API key with a spending limit.", kind: "api_key", testable: true },
  { id: "custom", name: "Other service", hint: "Paste the token exactly as the service gave it.", kind: "token", testable: false },
];

beforeEach(() => {
  vi.clearAllMocks();
  api.vault.services.mockResolvedValue({ services: CATALOG });
});
afterEach(() => cleanup());

describe("CredentialCard reads its hint from the service catalog (CV-5)", () => {
  it("shows the catalog hint for the service Dot asked about", async () => {
    render(<CredentialCard service="openai" kind="api_key" />);
    expect(await screen.findByText(/spending limit/)).toBeTruthy();
    expect(screen.queryByText(/fine-grained/i)).toBeNull();
  });

  it("an unknown service gets the generic custom hint", async () => {
    render(<CredentialCard service="my-tool" kind="token" />);
    expect(await screen.findByText(/exactly as the service gave it/)).toBeTruthy();
  });

  it("typing another service in an open card switches the hint", async () => {
    render(<CredentialCard />);
    fireEvent.change(screen.getByLabelText(/service/i), { target: { value: "openai" } });
    expect(await screen.findByText(/spending limit/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/service/i), { target: { value: "github" } });
    expect(await screen.findByText(/fine-grained/i)).toBeTruthy();
  });

  it("the catalog is asked for once, not on every keystroke", async () => {
    render(<CredentialCard />);
    const svc = screen.getByLabelText(/service/i);
    for (const v of ["g", "gi", "git", "gith"]) fireEvent.change(svc, { target: { value: v } });
    await waitFor(() => expect(api.vault.services).toHaveBeenCalled());
    expect(api.vault.services).toHaveBeenCalledTimes(1);
  });

  it("if the catalog cannot be loaded the github hint still shows and nothing crashes", async () => {
    api.vault.services.mockRejectedValue(new Error("down"));
    render(<CredentialCard service="github" kind="pat" />);
    expect(await screen.findByText(/fine-grained/i)).toBeTruthy();
  });

  it("a hostile hint from the server is plain text", async () => {
    api.vault.services.mockResolvedValue({
      services: [{ id: "github", name: "GitHub", hint: "<img src=x onerror=alert(1)>", kind: "pat", testable: true }],
    });
    render(<CredentialCard service="github" kind="pat" />);
    expect(await screen.findByText(/<img/)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("a malformed catalog answer is ignored", async () => {
    api.vault.services.mockResolvedValue({ services: "nope" });
    render(<CredentialCard service="github" kind="pat" />);
    expect(await screen.findByText(/fine-grained/i)).toBeTruthy();
  });

  it("the card still saves with the catalog loaded, sending the kind", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true, account: {} });
    render(<CredentialCard service="openai" kind="api_key" />);
    await screen.findByText(/spending limit/);
    fireEvent.change(screen.getByLabelText(/token or key/i), { target: { value: "sk-abc" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(api.vault.cardCredential).toHaveBeenCalled());
    expect(api.vault.cardCredential.mock.calls[0][0]).toBe("openai");
  });
});
