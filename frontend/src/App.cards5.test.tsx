import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Sidebar v3 chunk 5: Ctrl+K opens the Plugins / Media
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

async function palette(label: RegExp) {
  await act(async () => {
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  });
  const box = await screen.findByPlaceholderText(/type a command/i);
  fireEvent.change(box, { target: { value: label.source.replace(/\\/g, "") } });
  fireEvent.click(await screen.findByText(label));
}

const openReply = (kind: string, line: string) => ({
  ok: true,
  conversation_id: "c5",
  message: { id: 9, role: "assistant", content: line, cards: [{ id: 3, kind, v: 1, state: {}, stale: false }] },
});

describe("App chat cards (chunk 5)", () => {
  it("Ctrl+K has an Open command for Plugins and Media", async () => {
    install();
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const box = await screen.findByPlaceholderText(/type a command/i);
    for (const t of ["Open Plugins card", "Open Media card"]) {
      fireEvent.change(box, { target: { value: t } });
      expect(await screen.findByText(t)).toBeTruthy();
    }
  });

  it("Open Plugins card shows the list with the scan score", async () => {
    install({
      "/api/cards/open": openReply("plugins", "Your plugins."),
      "/api/plugins": {
        plugins: [{ name: "cinematic", source: "built-in", path: "x", enabled: true, score: 92, severity: null, installed_at: "" }],
        refused: [],
      },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Plugins card/);
    expect(await screen.findByText("cinematic")).toBeTruthy();
    expect(screen.getByText(/score 92/i)).toBeTruthy();
  });

  it("Open Media card lists files, and Use in chat adds a message to the chat", async () => {
    const calls = install({
      "/api/cards/open": openReply("media", "Your media."),
      "/api/media/files": { ok: true, files: [{ name: "a.png", kind: "image", size: 10, modified: "" }] },
      "/api/media/use-in-chat": { ok: true, content: "Use this image file: a.png" },
    });
    render(<App />);
    await screen.findByText("ORA Dot");
    await palette(/Open Media card/);
    expect(await screen.findByText("a.png")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /use in chat/i }));
    await waitFor(() =>
      expect(calls.some((c) => c.path === "/api/media/use-in-chat" && c.body.name === "a.png" && c.body.conversation_id === "c5")).toBe(true),
    );
    expect(await screen.findByText(/Use this image file: a\.png/)).toBeTruthy();
  });
});
