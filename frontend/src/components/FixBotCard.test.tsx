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
