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
  title: "Browser fail ho gaya",
  step: "dobara try kar raha hai",
  status: "fixing",
  detail: "",
  ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("FixBotCard", () => {
  it("active: Hinglish headline + live step line", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: error pakda, fix kar raha hai"),
    ).toBeTruthy();
    expect(screen.getByText(/dobara try kar raha hai/)).toBeTruthy();
    expect(screen.getByText(/Browser fail ho gaya/)).toBeTruthy();
  });

  it("fixed: success headline", async () => {
    mockFetch([ev({ status: "fixed", step: "ho gaya" })]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: fix ho gaya ✅"),
    ).toBeTruthy();
  });

  it("could_not_fix: failure headline + detail", async () => {
    mockFetch([
      ev({ status: "could_not_fix", detail: "network band hai" }),
    ]);
    render(<FixBotCard />);
    expect(
      await screen.findByText("Fix bot: fix nahi ho paya ❌"),
    ).toBeTruthy();
    expect(screen.getByText(/network band hai/)).toBeTruthy();
  });

  it("needs_approval: approval line dikhti hai", async () => {
    mockFetch([ev({ status: "needs_approval" })]);
    render(<FixBotCard />);
    expect(
      (await screen.findAllByText(/approval chahiye/i)).length,
    ).toBeGreaterThan(0);
  });

  it("needs_approval: Approvals kholne ka button, click par callback", async () => {
    mockFetch([ev({ status: "needs_approval" })]);
    const onOpenApprovals = vi.fn();
    render(<FixBotCard onOpenApprovals={onOpenApprovals} />);
    const btn = await screen.findByRole("button", {
      name: /approvals kholo/i,
    });
    fireEvent.click(btn);
    expect(onOpenApprovals).toHaveBeenCalledTimes(1);
  });

  it("empty: renders null", async () => {
    mockFetch([]);
    const { container } = render(<FixBotCard />);
    // poll ka pehla jawab aane do
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });

  it("stale event (60s se purana) nahi dikhta", async () => {
    mockFetch([ev({ ts: Date.now() / 1000 - 3600 })]);
    const { container } = render(<FixBotCard />);
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });
});

describe("FixBotCard flicker/overlap fix", () => {
  it("forge popup ke neeche rehta hai (top overlap nahi)", async () => {
    mockFetch([ev()]);
    render(<FixBotCard />);
    const card = await screen.findByLabelText("Fix bot status");
    expect(
      parseInt((card as HTMLElement).style.top, 10),
    ).toBeGreaterThanOrEqual(140);
  });
});
