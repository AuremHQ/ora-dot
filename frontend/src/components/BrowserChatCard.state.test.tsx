// Sidebar v3 chunk 0: the browser card reports its state so a reload
// restores it (running step, pending/approved button, stale note).
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ get: vi.fn(), resume: vi.fn() }));

vi.mock("../api/client", () => ({
  formatBytes: (n: number) => `${n} B`,
  api: {
    browserAgent: {
      start: vi.fn(), get: mocks.get, resume: mocks.resume,
      stop: vi.fn(), takeControl: vi.fn(), secret: vi.fn(),
    },
    browser: {
      watch: vi.fn(), screenshot: vi.fn(),
      status: vi.fn(async () => ({ headed: false })),
    },
    files: { info: vi.fn(async () => ({ size_bytes: 0 })) },
  },
}));

import BrowserChatCard from "./BrowserChatCard";

function run(over: Record<string, unknown> = {}) {
  return {
    id: 7, task: "Search GitHub", driver: "chromium", status: "running",
    conversation_id: null, pending_approval_id: null, pending_approval: null,
    steps: [{ turn: 3, tool: "browser_open", what: "Opened GitHub", args: {} }],
    summary: "", confirmation: "", downloads: [], outstanding: [],
    approvals_granted: 0, approvals_denied: 0,
    started_at: "2026-12-13T00:00:00Z", finished_at: null, seconds: 3,
    detail: "", turn: 3, current_url: "", progress: "", error: null,
    screenshot_url: null, ...over,
  };
}

const approval = {
  id: 42, kind: "change", tool: "browser_click", args: {},
  what: "Click the first result", why: "task step", files: [],
  status: "pending", confirmations: 0, confirmations_required: 1,
  source: "browser-agent", run_id: "browser-agent-7",
  conversation_id: null, undo_until: null, undoable: false,
  created_at: "2026-12-13T00:00:00Z",
};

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
  mocks.resume.mockResolvedValue(run());
});
afterEach(cleanup);

describe("browser card state saving", () => {
  it("reports the last live step once, not on every identical poll", async () => {
    mocks.get.mockResolvedValue(run());
    const onStateChange = vi.fn();
    const { rerender } = render(
      <BrowserChatCard initialRunId={7} task="t" onStateChange={onStateChange} {...handlers} />,
    );
    await waitFor(() => expect(onStateChange).toHaveBeenCalled());
    const first = onStateChange.mock.calls[0][0];
    expect(first).toMatchObject({
      run_id: 7, status: "running",
      last_step: { turn: 3, tool: "browser_open", what: "Opened GitHub" },
    });
    rerender(<BrowserChatCard initialRunId={7} task="t" onStateChange={onStateChange} {...handlers} />);
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(onStateChange).toHaveBeenCalledTimes(1);
  });

  it("saves a pending approval, then approved after the tap", async () => {
    mocks.get.mockResolvedValue(
      run({ status: "awaiting_approval", pending_approval_id: 42, pending_approval: approval }),
    );
    const onStateChange = vi.fn();
    render(<BrowserChatCard initialRunId={7} task="t" onStateChange={onStateChange} {...handlers} />);
    const approve = await screen.findByRole("button", { name: /^Approve$/ });
    await waitFor(() =>
      expect(onStateChange).toHaveBeenCalledWith(
        expect.objectContaining({ approval: { id: 42, state: "pending" } }),
      ),
    );
    await act(async () => { await new Promise((r) => setTimeout(r, 350)); });
    fireEvent.click(approve);
    await waitFor(() =>
      expect(onStateChange).toHaveBeenCalledWith({ approval: { id: 42, state: "approved" } }),
    );
  });

  it("a refused approval does not save 'approved'", async () => {
    handlers.onApprove.mockResolvedValue(false);
    mocks.get.mockResolvedValue(
      run({ status: "awaiting_approval", pending_approval_id: 42, pending_approval: approval }),
    );
    const onStateChange = vi.fn();
    render(<BrowserChatCard initialRunId={7} task="t" onStateChange={onStateChange} {...handlers} />);
    const approve = await screen.findByRole("button", { name: /^Approve$/ });
    await act(async () => { await new Promise((r) => setTimeout(r, 350)); });
    fireEvent.click(approve);
    await waitFor(() => expect(handlers.onApprove).toHaveBeenCalled());
    expect(onStateChange).not.toHaveBeenCalledWith({ approval: { id: 42, state: "approved" } });
  });

  it("works without onStateChange (older callers)", async () => {
    mocks.get.mockResolvedValue(run());
    render(<BrowserChatCard initialRunId={7} task="t" {...handlers} />);
    await waitFor(() => expect(mocks.get).toHaveBeenCalled());
  });

  it("a stale stored card says interrupted until the run is read", async () => {
    mocks.get.mockImplementation(() => new Promise(() => undefined));
    render(<BrowserChatCard initialRunId={7} task="t" initialStale {...handlers} />);
    expect(screen.getByTestId("card-interrupted")).toBeTruthy();
  });

  it("a fresh card has no interrupted note", async () => {
    mocks.get.mockImplementation(() => new Promise(() => undefined));
    render(<BrowserChatCard initialRunId={7} task="t" {...handlers} />);
    expect(screen.queryByTestId("card-interrupted")).toBeNull();
  });
});
