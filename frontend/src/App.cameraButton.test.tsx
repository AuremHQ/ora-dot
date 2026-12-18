import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji 2026-12-18 14:06: remove the camera button beside the chat
// input. The camera feature itself stays (plus menu entry).

describe("camera button removed from composer (Teji 2026-12-18 14:06)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    installHealthyFetch();
  });
  afterEach(() => cleanup());

  it("no camera button beside the chat input", async () => {
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    expect(screen.queryByRole("button", { name: "Open camera" })).toBeNull();
  });
});
