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
