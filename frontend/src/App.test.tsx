import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

describe("App smoke", () => {
  it("renders without crashing", async () => {
    // jsdom defaults to a 1024px viewport, which auto-collapses the
    // sidebar (brand shows "D"). A desktop viewport shows "ORA Dot".
    Object.defineProperty(window, "innerWidth", {
      value: 1280,
      configurable: true,
    });
    installHealthyFetch();
    render(<App />);
    // The sidebar brand is static: it proves the whole App tree mounted.
    await screen.findByText("ORA Dot");
    expect(document.querySelector(".app")).not.toBeNull();
    // Healthy backend: no error banner.
    expect(document.querySelector(".error")).toBeNull();
  });
});
