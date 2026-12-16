import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Sidebar v3 chunk 6: Ctrl+K opens the palette
// cards in the chat, and a reloaded chat shows them again.

type Json = Record<string, unknown>;
function install(extra: Record<string, Json | ((body: Json) => Json)> = {}) {
  installHealthyFetch();
  const base = globalThis.fetch;
  const calls: { path: string; method: string; body: Json }[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    const body = init?.body ? (JSON.parse(String(init.body)) as Json) : {};
    calls.push({ path, method: (init?.method ?? "GET").toUpperCase(), body });
    const hit = extra[path];
    if (hit) {
      const out = typeof hit === "function" ? hit(body) : hit;
      return { ok: true, status: 200, clone() { return this; }, json: async () => out } as Response;
    }
    return base(input, init);
  }) as typeof fetch;
  return calls;
}

beforeEach(() => {
  Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
});
afterEach(() => {
  cleanup();
  window.localStorage.removeItem("ora-dot-conversation-id");
});

const WANT = [
  "Open Documents card", "Open Notes card", "Open Memory card", "Open Secrets card",
  "Open Triggers card", "Open Plugins card", "Open Media card", "Go to Voice",
  "Go to Settings", "Go to Bots & Playbook", "Go to Goals",
];

async function boot() {
  install();
  render(<App />);
  await screen.findByText("ORA Dot");
}

describe("palette entry points (chunk 6)", () => {
  it("every place in the spec has a Ctrl+K command", async () => {
    await boot();
    await act(async () => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const box = await screen.findByPlaceholderText(/type a command/i);
    for (const t of WANT) {
      fireEvent.change(box, { target: { value: t } });
      expect(await screen.findByText(t)).toBeTruthy();
    }
  });

  it("/ as the first character of an empty composer opens the palette and types nothing", async () => {
    await boot();
    const composer = screen.getByLabelText("Ask Dot") as HTMLTextAreaElement;
    composer.focus();
    fireEvent.keyDown(composer, { key: "/" });
    expect(await screen.findByPlaceholderText(/type a command/i)).toBeTruthy();
    expect(composer.value).toBe("");
  });

  it("/ inside a message is just a slash", async () => {
    await boot();
    const composer = screen.getByLabelText("Ask Dot") as HTMLTextAreaElement;
    fireEvent.change(composer, { target: { value: "a" } });
    fireEvent.keyDown(composer, { key: "/" });
    expect(screen.queryByPlaceholderText(/type a command/i)).toBeNull();
  });

  it("/ with Ctrl or Alt held does not open the palette", async () => {
    await boot();
    const composer = screen.getByLabelText("Ask Dot");
    fireEvent.keyDown(composer, { key: "/", altKey: true });
    fireEvent.keyDown(composer, { key: "/", ctrlKey: true });
    expect(screen.queryByPlaceholderText(/type a command/i)).toBeNull();
  });

  it("Backspace on an empty box closes a / palette and returns to the composer; Esc also closes", async () => {
    await boot();
    const composer = screen.getByLabelText("Ask Dot");
    fireEvent.keyDown(composer, { key: "/" });
    const box = await screen.findByPlaceholderText(/type a command/i);
    fireEvent.change(box, { target: { value: "no" } });
    fireEvent.keyDown(box, { key: "Backspace" });
    expect(screen.queryByPlaceholderText(/type a command/i)).toBeTruthy();
    fireEvent.change(box, { target: { value: "" } });
    fireEvent.keyDown(box, { key: "Backspace" });
    await waitFor(() => expect(screen.queryByPlaceholderText(/type a command/i)).toBeNull());
    expect(document.activeElement).toBe(composer);
    fireEvent.keyDown(composer, { key: "/" });
    fireEvent.keyDown(await screen.findByPlaceholderText(/type a command/i), { key: "Escape" });
    await waitFor(() => expect(screen.queryByPlaceholderText(/type a command/i)).toBeNull());
  });

  it("Backspace on an empty box does NOT close a Ctrl+K palette", async () => {
    await boot();
    await act(async () => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    fireEvent.keyDown(await screen.findByPlaceholderText(/type a command/i), { key: "Backspace" });
    expect(screen.queryByPlaceholderText(/type a command/i)).toBeTruthy();
  });

  it("the empty chat tells the user how to find commands", async () => {
    await boot();
    expect(screen.getByText(/type \/ or ctrl\+k for commands/i)).toBeTruthy();
  });
});
