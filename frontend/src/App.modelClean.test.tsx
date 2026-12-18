import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import BotRoster from "./components/BotRoster";
import { installHealthyFetch } from "./test/mockFetch";

// Teji 2026-12-18 14:36: model saaf karo — global model header se
// Settings me, GPU pill gone, bot model under Advanced, window
// dropdown stays with a clear name + CPU truth, reply names model.

function withModels() {
  const healthy = globalThis.fetch;
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    const json = (body: unknown) =>
      ({ ok: true, status: 200, clone() { return this; }, json: async () => body }) as Response;
    if (path === "/api/models")
      return json({ models: [{ name: "qwen3:8b", capabilities: ["completion"] }, { name: "qwen3:4b-instruct", capabilities: ["completion"] }] });
    if (path === "/api/system/gpu" || path.includes("gpu"))
      return json({ ollama_available: true, busy: false, vram_bytes: 4993700000, models_loaded: [] });
    return healthy(input as never, init as never);
  };
}

describe("model clean-up (Teji 2026-12-18 14:36)", () => {
  beforeEach(() => { window.localStorage.clear(); installHealthyFetch(); withModels(); });
  afterEach(() => cleanup());

  it("header has no global model picker and no GPU pill", async () => {
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    const header = document.querySelector("header.top") as HTMLElement;
    expect(header.querySelector(".gpu-pill")).toBeNull();
    expect(within(header).queryByText(/GPU (free|busy)/)).toBeNull();
    // Only the window dropdown remains in the header.
    const selects = header.querySelectorAll("select");
    expect(selects.length).toBe(1);
    expect(selects[0].getAttribute("aria-label")).toMatch(/window/i);
  });

  it("window dropdown has a clear name and the CPU truth", async () => {
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    const sel = screen.getByLabelText(/this window/i) as HTMLSelectElement;
    expect(sel.title).toMatch(/CPU/);
    expect(sel.options[0].textContent).toMatch(/Main model/);
  });

  it("bot model sits under Advanced in the bot editor", async () => {
    render(
      <BotRoster
        bots={[{ id: "coder", name: "Coder", job: "Code", instructions: "", model: "qwen3:8b", voice: "", skills: [], custom_skills: [], created_at: "", updated_at: "" }]}
        activeBotId="coder" collapsed={false}
        models={[{ name: "qwen3:8b", capabilities: ["completion"] }]}
        defaultModel="qwen3:8b" skills={[]}
        onSelect={vi.fn()} onCreate={vi.fn()} onUpdate={vi.fn()} onRemove={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /edit/i }));
    const advanced = await screen.findByText(/Advanced/);
    const details = advanced.closest("details");
    expect(details).toBeTruthy();
    expect(within(details as HTMLElement).getByLabelText(/Model/)).toBeTruthy();
  });
});
