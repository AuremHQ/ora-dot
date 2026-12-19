import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import FixBotCard from "./FixBotCard";

function mockFetch(events: unknown[]) {
  globalThis.fetch = vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({ events }),
  })) as unknown as typeof fetch;
}

const ev = (over: object = {}) => ({
  id: "fb-1",
  ts: Date.now() / 1000,
  tool: "browser",
  title: "Browser failed",
  step: "trying again",
  status: "fixing",
  detail: "",
  ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("FixBotCard", () => {
  it("active: English headline + live step line", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: caught an error, fixing it"),
    ).toBeTruthy();
    expect(screen.getByText(/trying again/)).toBeTruthy();
    expect(screen.getByText(/Browser failed/)).toBeTruthy();
  });

  it("fixed: success headline", async () => {
    mockFetch([ev({ status: "fixed", step: "done" })]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: fixed ✅"),
    ).toBeTruthy();
  });

  it("could_not_fix: failure headline + detail", async () => {
    mockFetch([
      ev({ status: "could_not_fix", detail: "network is down" }),
    ]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: could not fix ❌"),
    ).toBeTruthy();
    expect(screen.getByText(/network is down/)).toBeTruthy();
  });

  it("needs_approval: approval line is shown", async () => {
    mockFetch([ev({ status: "needs_approval" })]);
    render(<FixBotCard />);
    expect(
      (await screen.findAllByText(/approval needed/i)).length,
    ).toBeGreaterThan(0);
  });

  it("needs_approval: Open Approvals button, click fires callback", async () => {
    mockFetch([ev({ status: "needs_approval" })]);
    const onOpenApprovals = vi.fn();
    render(<FixBotCard onOpenApprovals={onOpenApprovals} />);
    const btn = await screen.findByRole("button", {
      name: /open approvals/i,
    });
    fireEvent.click(btn);
    expect(onOpenApprovals).toHaveBeenCalledTimes(1);
  });

  it("empty: renders null", async () => {
    mockFetch([]);
    const { container } = render(<FixBotCard />);
    // let the first poll answer arrive
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });

  it("stale event (older than 60s) is not shown", async () => {
    mockFetch([ev({ ts: Date.now() / 1000 - 3600 })]);
    const { container } = render(<FixBotCard />);
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });
});

describe("FixBotCard flicker/overlap fix", () => {
  it("stays below the forge popup (no top overlap)", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    expect(
      parseInt((card as HTMLElement).style.top, 10),
    ).toBeGreaterThanOrEqual(140);
  });
});

describe("FixBotCard close (X) — Teji 2026-12-18 14:12", () => {
  it("X button hides the popup, backend keeps working (no cancel call)", async () => {
    mockFetch([ev()]);
    const { container } = render(<FixBotCard />);
    const x = await screen.findByRole("button", {
      name: /close.*fix bot|hide.*fix bot/i,
    });
    fireEvent.click(x);
    expect(container.firstChild).toBeNull();
    // Only the status poll may run — closing must never call a
    // cancel/stop endpoint, the fix continues in the background.
    const calls = (globalThis.fetch as ReturnType<typeof vi.fn>)
      .mock.calls.map((c: unknown[]) => String(c[0]));
    expect(calls.every((u: string) => u === "/api/fix-bot/status"))
      .toBe(true);
  });

  it("says closing only hides it, fixing continues", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    expect(
      await screen.findByText(/continues in the background/i),
    ).toBeTruthy();
  });

  it("closed popup does not come back on the next poll (same event)", async () => {
    vi.useFakeTimers();
    try {
      mockFetch([ev()]);
      const { container } = render(<FixBotCard />);
      await vi.waitFor(() =>
        expect(screen.queryByLabelText("Fix bot status")).toBeTruthy());
      fireEvent.click(screen.getByRole("button", {
        name: /close.*fix bot|hide.*fix bot/i,
      }));
      expect(container.firstChild).toBeNull();
      await vi.advanceTimersByTimeAsync(5000);
      expect(container.firstChild).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("FixBotCard live progress — Teji 2026-12-18 18:15", () => {
  it("fixing: stage line + progress bar + % from backend state", async () => {
    mockFetch([ev({
      status: "fixing", stage_index: 2, stage_total: 3,
      stage_label: "fixing", progress_percent: 33,
    })]);
    render(<FixBotCard />);
    expect(await screen.findByText(/stage 2 of 3/i)).toBeTruthy();
    expect(screen.getByText(/33%/)).toBeTruthy();
    const bar = screen.getByRole("progressbar");
    expect(bar.getAttribute("aria-valuenow")).toBe("33");
  });

  it("caught: stage 1 of 3, 0% — no invented progress", async () => {
    mockFetch([ev({ status: "caught", step: "caught" })]);
    render(<FixBotCard />);
    expect(await screen.findByText(/stage 1 of 3/i)).toBeTruthy();
    expect(screen.getByRole("progressbar")
      .getAttribute("aria-valuenow")).toBe("0");
  });

  it("retry pieces: real done/total shows in the stage line", async () => {
    mockFetch([ev({
      status: "retrying", step: "retry piece 2 of 4",
      stage_index: 2, stage_total: 3, stage_label: "retrying",
      progress_percent: 50, progress_done: 2, progress_total: 4,
    })]);
    render(<FixBotCard />);
    expect(await screen.findByText(/2 of 4 steps/)).toBeTruthy();
    expect(screen.getByRole("progressbar")
      .getAttribute("aria-valuenow")).toBe("50");
  });

  it("elapsed time is shown and ticks while fixing", async () => {
    mockFetch([ev({ ts: Date.now() / 1000 - 65 })]);
    render(<FixBotCard />);
    expect(await screen.findByText(/1m 0[5-9]s|65s|1m 5s/)).toBeTruthy();
  });

  it("active event older than 60s stays visible (long fix)", async () => {
    mockFetch([ev({ ts: Date.now() / 1000 - 600 })]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: caught an error, fixing it"),
    ).toBeTruthy();
  });

  it("fixed: stage 3 of 3, 100%", async () => {
    mockFetch([ev({ status: "fixed", step: "fixed" })]);
    render(<FixBotCard />);
    expect(await screen.findByText(/stage 3 of 3/i)).toBeTruthy();
    expect(screen.getByRole("progressbar")
      .getAttribute("aria-valuenow")).toBe("100");
  });

  it("390px mobile: popup width stays inside the viewport", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    const el = card as HTMLElement;
    expect(el.style.maxWidth).toBe("92vw");
    expect(el.style.width).toContain("92vw");
    expect(el.style.boxSizing).toBe("border-box");
  });
});

describe("FixBotCard draggable — Teji 2026-12-18 19:05", () => {
  it("header se drag karne par popup move hota hai", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    const handle = screen.getByTestId("fixbot-drag-handle");
    fireEvent.pointerDown(handle, {
      clientX: 100, clientY: 150, pointerId: 1, pointerType: "mouse",
    });
    fireEvent.pointerMove(handle, {
      clientX: 300, clientY: 350, pointerId: 1, pointerType: "mouse",
    });
    fireEvent.pointerUp(handle, { pointerId: 1 });
    const el = card as HTMLElement;
    expect(el.style.left).toBe("200px");
    expect(el.style.top).toBe("200px");
  });

  it("touch drag bhi kaam karta hai (mobile)", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    const handle = screen.getByTestId("fixbot-drag-handle");
    fireEvent.pointerDown(handle, {
      clientX: 50, clientY: 60, pointerId: 2, pointerType: "touch",
    });
    fireEvent.pointerMove(handle, {
      clientX: 90, clientY: 160, pointerId: 2, pointerType: "touch",
    });
    fireEvent.pointerUp(handle, { pointerId: 2 });
    const el = card as HTMLElement;
    expect(el.style.left).toBe("40px");
    expect(el.style.top).toBe("100px");
  });

  it("screen se bahar nahi jata — kinare par ruk jata hai", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    const handle = screen.getByTestId("fixbot-drag-handle");
    fireEvent.pointerDown(handle, {
      clientX: 100, clientY: 150, pointerId: 1,
    });
    fireEvent.pointerMove(handle, {
      clientX: 99999, clientY: 99999, pointerId: 1,
    });
    const el = card as HTMLElement;
    expect(parseInt(el.style.left, 10))
      .toBeLessThanOrEqual(window.innerWidth);
    expect(parseInt(el.style.top, 10))
      .toBeLessThanOrEqual(window.innerHeight);
    fireEvent.pointerMove(handle, {
      clientX: -99999, clientY: -99999, pointerId: 1,
    });
    fireEvent.pointerUp(handle, { pointerId: 1 });
    expect(el.style.left).toBe("0px");
    expect(el.style.top).toBe("0px");
  });

  it("X/minimize par pointerdown se drag nahi hota, click kaam karta hai", async () => {
    mockFetch([ev()]);
    const { container } = render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    const x = screen.getByRole("button", {
      name: /close.*fix bot|hide.*fix bot/i,
    });
    fireEvent.pointerDown(x, {
      clientX: 100, clientY: 150, pointerId: 1,
    });
    fireEvent.pointerMove(x, {
      clientX: 400, clientY: 450, pointerId: 1,
    });
    fireEvent.pointerUp(x, { pointerId: 1 });
    // Default jagah hi rahi (drag shuru hi nahi hua)
    expect((card as HTMLElement).style.left).toBe("0px");
    fireEvent.click(x);
    expect(container.firstChild).toBeNull();
  });

  it("minimize click drag ke baad bhi kaam karta hai, % dikhta hai", async () => {
    mockFetch([ev({ progress_percent: 33, stage_index: 2 })]);
    render(<FixBotCard />);
    await screen.findByLabelText("Fix bot status");
    const handle = screen.getByTestId("fixbot-drag-handle");
    fireEvent.pointerDown(handle, {
      clientX: 100, clientY: 150, pointerId: 1,
    });
    fireEvent.pointerMove(handle, {
      clientX: 200, clientY: 250, pointerId: 1,
    });
    fireEvent.pointerUp(handle, { pointerId: 1 });
    fireEvent.click(screen.getByRole("button", {
      name: /make the fix bot card smaller/i,
    }));
    expect(screen.getByText(/33%/)).toBeTruthy();
  });
});

describe("FixBotCard waiting sach — Teji 2026-12-18 19:22", () => {
  it("waiting: no stuck 0%, no bar, wajah dikhti hai", async () => {
    mockFetch([ev({
      status: "waiting", step: "caught — waiting",
      stage_index: 1, stage_total: 3,
      stage_label: "caught — waiting", progress_percent: 0,
      reason: "No auto-fix is running for this error yet. "
        + "Sentinel starts a fix job after the same error repeats, "
        + "and its auto-fix switch must be on.",
    })]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: caught an error"),
    ).toBeTruthy();
    expect(screen.getByText(/no auto-fix running yet/i)).toBeTruthy();
    expect(screen.getByText(/Sentinel starts a fix job/i)).toBeTruthy();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.queryByText(/0%/)).toBeNull();
    expect(screen.queryByText(/fixing it/i)).toBeNull();
  });

  it("purana latka caught (60s+ no update) waiting sach dikhata hai", async () => {
    mockFetch([ev({
      status: "caught", step: "caught",
      ts: Date.now() / 1000 - 300,
      updated_ts: Date.now() / 1000 - 300,
    })]);
    render(<FixBotCard />);
    // 60s fresh window se bahar: popup latka nahi rehta
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(screen.queryByLabelText("Fix bot status")).toBeNull();
  });

  it("fixing par 3 min se update na aaye to stuck note", async () => {
    mockFetch([ev({
      status: "fixing", stage_index: 2, stage_total: 3,
      stage_label: "fixing", progress_percent: 33,
      ts: Date.now() / 1000 - 400,
      updated_ts: Date.now() / 1000 - 400,
    })]);
    render(<FixBotCard />);
    expect(await screen.findByText(/may be stuck/i)).toBeTruthy();
    expect(screen.getByRole("progressbar")
      .getAttribute("aria-valuenow")).toBe("33");
  });
});
