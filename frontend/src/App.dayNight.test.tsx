import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-18 00:24: reel jaisa animated Day/Night switcher —
// pill track, sun se moon morph/slide knob, asal theme badle aur
// choice yaad rahe. Theme system pehle se hai (data-theme +
// localStorage "ora-dot-theme", dark default); switcher usi se wired.

describe("Day/Night switcher (Teji 2026-12-18)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    installHealthyFetch();
  });
  afterEach(() => cleanup());

  it("switch render hota hai, click par theme badalta + persist, dobara click wapas", async () => {
    render(<App />);
    const sw = await screen.findByRole("switch", {
      name: /switch to light theme/i,
    });
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

    fireEvent.click(sw);
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(window.localStorage.getItem("ora-dot-theme")).toBe("light");
    expect(sw.getAttribute("aria-checked")).toBe("true");
    expect(sw.getAttribute("aria-label")).toMatch(/switch to dark theme/i);

    fireEvent.click(sw);
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(window.localStorage.getItem("ora-dot-theme")).toBe("dark");
    expect(sw.getAttribute("aria-checked")).toBe("false");
  });

  it("saved light choice par switch day state me khulta hai", async () => {
    window.localStorage.setItem("ora-dot-theme", "light");
    render(<App />);
    const sw = await screen.findByRole("switch", {
      name: /switch to dark theme/i,
    });
    expect(sw.getAttribute("aria-checked")).toBe("true");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("CSS: pill/knob animation + reduced-motion band", () => {
    const css = readFileSync("src/styles.css", "utf8");
    expect(css).toContain(".daynight-switch");
    expect(css).toContain(".daynight-knob");
    expect(css).toMatch(/\.daynight-switch\[aria-checked="true"\]/);
    const reduced = css.slice(css.indexOf("prefers-reduced-motion"));
    expect(reduced).toContain(".daynight-knob");
  });
});
