import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Header clean-up 2026-12-18: the autonomy pill left the header;
// Sections are opened from the sidebar now (Approvals here;
// Permissions lives in Settings).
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
    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
    expect(window.history.length).toBe(before + 1);
    expect(window.history.state?.dotSection).toBe("approvals");
    expect(document.querySelector("textarea")).toBeNull();
  });

  it("Back (popstate) returns to the previous section instead of leaving", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    expect(document.querySelector("textarea")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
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
    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
    const n = window.history.length;
    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
    expect(window.history.length).toBe(n);
  });

  it("an unknown or missing state on Back falls back to chat", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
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
