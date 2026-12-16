import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ tasks: { list: vi.fn(), update: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import TriggersCard from "./TriggersCard";

const task = (over: object = {}) => ({
  id: 1, name: "Morning digest", instruction: "x", schedule_kind: "daily",
  schedule_value: "09:00", task_type: "task", enabled: true, created_at: "",
  updated_at: "", last_run_at: null, last_status: null, last_detail: "",
  trigger_kind: "schedule", bot_id: "", event_match: {}, has_webhook_secret: false,
  next_run_at: "2026-12-17T09:00:00Z", ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("TriggersCard (chunk 4)", () => {
  it("loading, then empty", async () => {
    api.tasks.list.mockResolvedValue({ tasks: [] });
    render(<TriggersCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/no triggers or scheduled tasks yet/i)).toBeTruthy();
  });

  it("lists name, kind and next run; text only", async () => {
    api.tasks.list.mockResolvedValue({
      tasks: [task(), task({ id: 2, name: "<img src=x onerror=1>", trigger_kind: "gmail" })],
    });
    render(<TriggersCard />);
    expect(await screen.findByText("Morning digest")).toBeTruthy();
    expect(screen.getByText(/onerror/)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/gmail/i)).toBeTruthy();
  });

  it("error: plain words and Retry", async () => {
    api.tasks.list.mockRejectedValueOnce(new Error("HTTP 500 /home/x"));
    render(<TriggersCard />);
    expect(await screen.findByText(/could not load triggers/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    api.tasks.list.mockResolvedValue({ tasks: [task()] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("Morning digest")).toBeTruthy();
  });

  it("Pause sends enabled:false once, even on a double click, then shows Resume", async () => {
    api.tasks.list.mockResolvedValue({ tasks: [task()] });
    let release!: (v: unknown) => void;
    api.tasks.update.mockReturnValue(new Promise((r) => (release = r)));
    render(<TriggersCard />);
    const b = await screen.findByRole("button", { name: /^pause$/i });
    fireEvent.click(b);
    fireEvent.click(b);
    expect(api.tasks.update).toHaveBeenCalledTimes(1);
    expect(api.tasks.update).toHaveBeenCalledWith(1, { enabled: false });
    api.tasks.list.mockResolvedValue({ tasks: [task({ enabled: false })] });
    release({ ok: true });
    expect(await screen.findByRole("button", { name: /^resume$/i })).toBeTruthy();
    expect(screen.getByText(/paused/i)).toBeTruthy();
  });

  it("Resume sends enabled:true", async () => {
    api.tasks.list.mockResolvedValue({ tasks: [task({ enabled: false })] });
    api.tasks.update.mockResolvedValue({ ok: true });
    render(<TriggersCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^resume$/i }));
    await waitFor(() => expect(api.tasks.update).toHaveBeenCalledWith(1, { enabled: true }));
  });

  it("a failed pause shows plain words and keeps the list", async () => {
    api.tasks.list.mockResolvedValue({ tasks: [task()] });
    api.tasks.update.mockRejectedValue(new Error("HTTP 500 /home/x"));
    render(<TriggersCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^pause$/i }));
    expect(await screen.findByText(/could not change that/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    expect(screen.getByText("Morning digest")).toBeTruthy();
  });

  it("there is no Delete and no Run button on the card", async () => {
    api.tasks.list.mockResolvedValue({ tasks: [task()] });
    render(<TriggersCard />);
    await screen.findByText("Morning digest");
    expect(screen.queryByRole("button", { name: /delete|remove|run/i })).toBeNull();
  });
});
