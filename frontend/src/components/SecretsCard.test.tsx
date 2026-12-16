import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ vault: { names: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import SecretsCard from "./SecretsCard";

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

const data = (names: object[] = []) => ({
  names,
  services: [
    { id: "github", name: "GitHub", hint: "", kind: "pat", testable: true },
    { id: "custom", name: "Other", hint: "", kind: "token", testable: false },
  ],
});

describe("SecretsCard (chunk 4)", () => {
  it("loading, then empty", async () => {
    api.vault.names.mockResolvedValue(data());
    render(<SecretsCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/nothing saved in your vault yet/i)).toBeTruthy();
  });

  it("lists service and name only, with a line that values are never shown", async () => {
    api.vault.names.mockResolvedValue(data([{ service: "github.com", name: "org-pat" }]));
    render(<SecretsCard />);
    expect(await screen.findByText("github.com")).toBeTruthy();
    expect(screen.getByText("org-pat")).toBeTruthy();
    expect(screen.getByText(/values are never shown/i)).toBeTruthy();
    expect(screen.queryByText(/\*{3,}|•{3,}/)).toBeNull();
  });

  it("shows the platform picker data as plain names", async () => {
    api.vault.names.mockResolvedValue(data());
    render(<SecretsCard />);
    await screen.findByText(/nothing saved/i);
    expect(screen.getByText(/GitHub/)).toBeTruthy();
  });

  it("a locked vault says so in plain words", async () => {
    api.vault.names.mockResolvedValue({ locked: true, error: "vault locked" });
    render(<SecretsCard />);
    expect(await screen.findByText(/vault is locked/i)).toBeTruthy();
  });

  it("error shows plain words, no raw text, and Retry reloads", async () => {
    api.vault.names.mockRejectedValueOnce(new Error("HTTP 500 /home/x/vault.db"));
    render(<SecretsCard />);
    expect(await screen.findByText(/could not load/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    api.vault.names.mockResolvedValue(data([{ service: "a.com", name: "me" }]));
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("a.com")).toBeTruthy();
  });

  it("names are text, never HTML", async () => {
    api.vault.names.mockResolvedValue(data([{ service: "<img src=x onerror=1>", name: "n" }]));
    render(<SecretsCard />);
    await screen.findByText(/onerror/);
    expect(document.querySelector("img")).toBeNull();
  });

  it("Add a token calls the handler", async () => {
    api.vault.names.mockResolvedValue(data());
    const onAdd = vi.fn();
    render(<SecretsCard onAddToken={onAdd} />);
    fireEvent.click(await screen.findByRole("button", { name: /add a token or key/i }));
    expect(onAdd).toHaveBeenCalledTimes(1);
  });
});
