import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  start: vi.fn(),
  get: vi.fn(),
  resume: vi.fn(),
  stop: vi.fn(),
  takeControl: vi.fn(),
  watch: vi.fn(),
  screenshot: vi.fn(),
}));

vi.mock("../api/client", () => ({
  formatBytes: (n: number) => `${n} B`,
  api: {
    browserAgent: {
      start: mocks.start,
      get: mocks.get,
      resume: mocks.resume,
      stop: mocks.stop,
      takeControl: mocks.takeControl,
      secret: vi.fn(),
    },
    browser: {
      watch: mocks.watch,
      screenshot: mocks.screenshot,
      status: vi.fn(async () => ({ headed: false })),
    },
    files: { info: vi.fn(async () => ({ size_bytes: 0 })) },
  },
}));

import BrowserChatCard from "./BrowserChatCard";

function run(over: Record<string, unknown> = {}) {
  return {
    id: 7,
    task: "Search GitHub for spg hospitality",
    driver: "chromium",
    status: "running",
    conversation_id: null,
    pending_approval_id: null,
    pending_approval: null,
    steps: [{ turn: 1, tool: "browser_open", what: "Opened GitHub search", args: { url: "https://github.com/search?q=spg+hospitality" } }],
    summary: "",
    confirmation: "",
    downloads: [],
    outstanding: [],
    approvals_granted: 0,
    approvals_denied: 0,
    started_at: "2026-12-13T00:00:00Z",
    finished_at: null,
    seconds: 3,
    detail: "",
    turn: 2,
    current_url: "https://github.com/search?q=spg+hospitality",
    progress: "Reading the search results",
    error: null,
    screenshot_url: "/api/browser/screenshots/shot.png",
    ...over,
  };
}

const handlers = {
  approvals: [],
  onApprove: vi.fn(async () => true),
  onReject: vi.fn(async () => true),
  onUndo: vi.fn(async () => {}),
  onSaveSecret: vi.fn(async () => "ok"),
};

beforeEach(() => {
  vi.clearAllMocks();
  handlers.onApprove.mockResolvedValue(true);
  handlers.onReject.mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("BrowserChatCard (inline in chat)", () => {
  it("offer: one Start press in chat starts the run directly — no Browser Agent page", async () => {
    mocks.start.mockResolvedValue(run());
    render(<BrowserChatCard task="Search GitHub for spg hospitality" {...handlers} />);
    expect(screen.getByText(/Search GitHub for spg hospitality/)).toBeTruthy();
    expect(screen.queryByText(/Open in Browser Agent/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Start$/ }));
    await waitFor(() => expect(mocks.start).toHaveBeenCalledTimes(1));
    expect(mocks.start).toHaveBeenCalledWith("Search GitHub for spg hospitality");
    // Status / turn / progress / current URL / screenshot, all inline.
    expect(await screen.findByText(/Running/)).toBeTruthy();
    expect(screen.getByText(/Turn 2/)).toBeTruthy();
    expect(screen.getByText(/Reading the search results/)).toBeTruthy();
    expect(screen.getByText(/github\.com\/search/)).toBeTruthy();
    expect(document.querySelector("img")?.getAttribute("src")).toContain("shot.png");
    // Controls inline.
    expect(screen.getByRole("button", { name: /Stop/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Take control/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Watch the browser/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Screenshot/ })).toBeTruthy();
    mocks.stop.mockResolvedValue({ ok: true, run: run({ status: "stopped", summary: "Stopped." }) });
    fireEvent.click(screen.getByRole("button", { name: /^Stop$/ }));
    await waitFor(() => expect(mocks.stop).toHaveBeenCalledWith(7));
    await waitFor(() => expect(screen.getAllByText(/Stopped/).length).toBeGreaterThan(0));
  });

  it("existing run id: loads and polls inline, approval prompt inside the card, approve resumes", async () => {
    const approval = {
      id: 42, kind: "change", tool: "browser_click", args: {},
      what: "Click the first result", why: "task step", files: [],
      status: "pending", confirmations: 0, confirmations_required: 1,
      source: "browser-agent", run_id: "browser-agent-7",
      conversation_id: null, undo_until: null, undoable: false,
      created_at: "2026-12-13T00:00:00Z",
    };
    mocks.get.mockResolvedValue(run({
      status: "awaiting_approval", pending_approval_id: 42, pending_approval: approval,
    }));
    mocks.resume.mockResolvedValue(run({ status: "running" }));
    render(<BrowserChatCard initialRunId={7} task="Search GitHub for spg hospitality" {...handlers} />);
    expect(await screen.findByText(/Waiting for approval/)).toBeTruthy();
    expect(screen.queryByText(/Open Browser Agent run/)).toBeNull();
    const approve = await screen.findByRole("button", { name: /^Approve$/ });
    // ApprovalCard input guard (300ms) — wait it out like a human tap.
    await act(async () => { await new Promise((r) => setTimeout(r, 350)); });
    fireEvent.click(approve);
    await waitFor(() => expect(handlers.onApprove).toHaveBeenCalledWith(42, false, undefined));
    await waitFor(() => expect(mocks.resume).toHaveBeenCalledWith(7));
  });

  it("start failure is an inline error with Retry that starts again in place", async () => {
    mocks.start.mockRejectedValueOnce(new Error("browser did not open"));
    mocks.start.mockResolvedValueOnce(run());
    render(<BrowserChatCard task="Open example.com" {...handlers} />);
    fireEvent.click(screen.getByRole("button", { name: /^Start$/ }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/browser did not open/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
    await waitFor(() => expect(mocks.start).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/Running/)).toBeTruthy();
  });

  it("existing run that fails to load: inline error, Retry reloads it — never starts a duplicate", async () => {
    mocks.get.mockRejectedValueOnce(new Error("run not found"));
    mocks.get.mockResolvedValueOnce(run());
    render(<BrowserChatCard initialRunId={7} task="Search GitHub" {...handlers} />);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Start$/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
    expect(await screen.findByText(/Running/)).toBeTruthy();
    expect(mocks.start).not.toHaveBeenCalled();
    expect(mocks.get).toHaveBeenCalledTimes(2);
  });

  it("polls a running run into the card and cleans the timer up on unmount", async () => {
    vi.useFakeTimers();
    mocks.get
      .mockResolvedValueOnce(run())
      .mockResolvedValue(run({ status: "done", summary: "Found 3 repositories.", progress: "Done" }));
    const { unmount } = render(
      <BrowserChatCard initialRunId={7} task="Search GitHub for spg hospitality" {...handlers} />,
    );
    await act(async () => {});
    expect(screen.getByText(/Running/)).toBeTruthy();
    await act(async () => { vi.advanceTimersByTime(2000); });
    await act(async () => {});
    expect(screen.getByText(/Found 3 repositories/)).toBeTruthy();
    const calls = mocks.get.mock.calls.length;
    unmount();
    await act(async () => { vi.advanceTimersByTime(10000); });
    expect(mocks.get.mock.calls.length).toBe(calls);
  });
});
