import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Navigation audit 2026-12-14: changing section (Chat -> Approvals ...)
// did not touch browser history, so Back (phone Back button, Alt+Left)
// left the app instead of returning to the previous section.

describe("section navigation and Back", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true });
    window.history.replaceState({}, "", "/");
    installHealthyFetch();
  });
  afterEach(() => cleanup());

  it("opening a section adds a history entry and records the section", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    const before = window.history.length;
    fireEvent.click(document.querySelector(".pill-mode") as HTMLElement);
    expect(window.history.length).toBe(before + 1);
    expect(window.history.state?.dotSection).toBe("permissions");
    expect(document.querySelector("textarea")).toBeNull();
  });

  it("Back (popstate) returns to the previous section instead of leaving", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(document.querySelector("textarea")).not.toBeNull();
    fireEvent.click(document.querySelector(".pill-mode") as HTMLElement);
    expect(document.querySelector("textarea")).toBeNull();
    await act(async () => {
      window.history.back();
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(document.querySelector("textarea")).not.toBeNull();
    expect(window.history.state?.dotSection).toBe("chat");
  });

  it("staying on the same section does not stack history entries", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    fireEvent.click(document.querySelector(".pill-mode") as HTMLElement);
    const n = window.history.length;
    fireEvent.click(document.querySelector(".pill-mode") as HTMLElement);
    expect(window.history.length).toBe(n);
  });

  it("an unknown or missing state on Back falls back to chat", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    fireEvent.click(document.querySelector(".pill-mode") as HTMLElement);
    await act(async () => {
      window.dispatchEvent(new PopStateEvent("popstate", { state: { dotSection: "nope-not-real" } }));
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(document.querySelector("textarea")).not.toBeNull();
  });

  it("Back to Settings (not in the sidebar list) restores Settings", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    await act(async () => {
      window.dispatchEvent(new PopStateEvent("popstate", { state: { dotSection: "settings" } }));
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(document.querySelector("textarea")).toBeNull();
  });
});
