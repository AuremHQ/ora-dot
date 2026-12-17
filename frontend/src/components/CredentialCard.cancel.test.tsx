import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ vault: { cardCredential: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import CredentialCard from "./CredentialCard";

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("CredentialCard cancel (CV-6)", () => {
  it("has no Cancel button when the app gave no handler", () => {
    render(<CredentialCard service="github" kind="pat" />);
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  });

  it("first Cancel calls the handler once and says Dot is asking", async () => {
    const onCancel = vi.fn().mockResolvedValue({ cancels: 1, skipped: false });
    render(<CredentialCard service="github" kind="pat" onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByText(/Cancelled\. Dot is asking/i)).toBeTruthy());
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Cancel" })).toBeTruthy();
    expect(api.vault.cardCredential).not.toHaveBeenCalled();
  });

  it("second Cancel shows Skipped and hides the Cancel button", async () => {
    const onCancel = vi
      .fn()
      .mockResolvedValueOnce({ cancels: 1, skipped: false })
      .mockResolvedValueOnce({ cancels: 2, skipped: true });
    render(<CredentialCard service="github" kind="pat" onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByText(/Cancelled\. Dot is asking/i)).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByText(/Skipped — token missing/i)).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  });

  it("a reloaded card keeps its cancelled and skipped state", () => {
    const { unmount } = render(<CredentialCard service="github" cancelled={1} onCancel={vi.fn()} />);
    expect(screen.getByText(/Cancelled\. Dot is asking/i)).toBeTruthy();
    unmount();
    render(<CredentialCard service="github" cancelled={2} skipped onCancel={vi.fn()} />);
    expect(screen.getByText(/Skipped — token missing/i)).toBeTruthy();
  });

  it("a failed cancel shows a plain error and keeps the card usable", async () => {
    const onCancel = vi.fn().mockResolvedValue(null);
    render(<CredentialCard service="github" kind="pat" onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not record/i));
    expect(screen.getByRole("button", { name: "Save token" })).toBeTruthy();
  });

  it("a thrown cancel never shows the raw error text", async () => {
    const onCancel = vi.fn().mockRejectedValue(new Error("boom github_pat_LEAK123"));
    render(<CredentialCard service="github" kind="pat" onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    expect(document.body.textContent).not.toMatch(/boom|LEAK123/);
  });

  it("double click sends only one cancel", async () => {
    let release: (v: { cancels: number; skipped: boolean }) => void = () => undefined;
    const onCancel = vi.fn(() => new Promise<{ cancels: number; skipped: boolean }>((r) => (release = r)));
    render(<CredentialCard service="github" kind="pat" onCancel={onCancel} />);
    const btn = screen.getByRole("button", { name: "Cancel" });
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(onCancel).toHaveBeenCalledTimes(1);
    release({ cancels: 1, skipped: false });
    await waitFor(() => expect(screen.getByText(/Cancelled\./i)).toBeTruthy());
  });

  it("a saved card shows no Cancel and no skip text", () => {
    render(<CredentialCard service="github" saved skipped onCancel={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(screen.queryByText(/Skipped/)).toBeNull();
  });

  it("typing a token still works after a skip (turns it back on)", async () => {
    api.vault.cardCredential.mockResolvedValue({ ok: true });
    render(<CredentialCard service="github" kind="pat" cancelled={2} skipped onCancel={vi.fn()} />);
    expect(screen.queryByLabelText(/token or key/i)).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/token or key/i), { target: { value: "github_pat_X0123456789" } });
    fireEvent.click(screen.getByRole("button", { name: "Save token" }));
    await waitFor(() => expect(screen.getByText(/Saved in your vault/i)).toBeTruthy());
  });
});
