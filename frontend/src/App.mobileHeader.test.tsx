import { readFileSync } from "node:fs";
import { join } from "node:path";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji 2026-12-18 14:59 (mobile screenshot, red circle): the header
// took four rows on the phone — Menu, Window 1 / + New window, the
// model dropdown, New chat, each on its own line. On mobile it must
// be ONE compact line, nothing off-screen, no feature lost (every
// control keeps its full accessible name). The logo background was
// still a white box — the sidebar logo must be the transparent one.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");

describe("mobile header one line + transparent logo (Teji 2026-12-18 14:59)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    installHealthyFetch();
  });
  afterEach(() => cleanup());

  it("every header control keeps its full name", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    const header = document.querySelector("header.top") as HTMLElement;
    expect(within(header).getByRole("button", { name: "Open navigation" })).toBeTruthy();
    expect(within(header).getByRole("tab", { name: /Window 1/ })).toBeTruthy();
    expect(within(header).getByRole("button", { name: "+ New window" })).toBeTruthy();
    const sel = header.querySelector("select");
    if (sel) expect(sel.getAttribute("aria-label")).toBe("Model for this window");
    expect(within(header).getByRole("button", { name: "New chat" })).toBeTruthy();
  });

  it("mobile CSS keeps the header on one line, labels shrink to icons", () => {
    const mobile = css.slice(css.indexOf("@media (max-width: 767px)"));
    // One line: no wrap anywhere in the header row.
    expect(mobile).toMatch(/header\.top\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(mobile).toMatch(/\.window-controls\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(mobile).toMatch(/\.header-actions\s*\{[^}]*flex-wrap:\s*nowrap/);
    // Long labels hide on mobile (aria-labels above keep the names).
    expect(mobile).toMatch(/\.hdr-label\s*\{[^}]*display:\s*none/);
    // The model dropdown shrinks instead of pushing things off-screen.
    expect(mobile).toMatch(/\.window-controls select\s*\{[^}]*min-width:\s*0/);
  });

  it("sidebar logo is the transparent logo, not the white-box PWA icon", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    const logo = document.querySelector(".brand-logo");
    expect(logo?.getAttribute("src")).toBe("/logo-transparent.png");
  });
});
