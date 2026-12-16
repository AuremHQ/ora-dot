import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-15 (phone screenshot): the bottom composer row was
// crowded — +, mic, a squeezed input, Jarvis and Send in one row.
// Mic and Send merge into ONE button: empty input shows the mic,
// typing converts it to Send, clearing brings the mic back. Jarvis
// moves to the top header.
describe("mobile composer (mic/Send merge, Jarvis on top)", () => {
  it("empty = mic, typing = Send, clear = mic; Jarvis in header", async () => {
    Object.defineProperty(window, "innerWidth", {
      value: 390,
      configurable: true,
    });
    installHealthyFetch();
    render(<App />);
    const input = await screen.findByLabelText("Ask Dot");

    // Empty input: mic shows, no Send button.
    expect(
      screen.getByRole("button", { name: /dictate/i }),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();

    // Jarvis lives in the top header, not in the composer row.
    const jarvis = screen.getByRole("button", {
      name: /jarvis/i,
    });
    expect(jarvis.closest("header.top")).not.toBeNull();
    expect(jarvis.closest(".input-row")).toBeNull();

    // Typing converts the merged button to Send; mic goes away.
    fireEvent.change(input, { target: { value: "hello" } });
    expect(screen.getByRole("button", { name: "Send" })).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: /dictate/i }),
    ).toBeNull();

    // Clearing the text brings the mic back.
    fireEvent.change(input, { target: { value: "" } });
    expect(
      screen.getByRole("button", { name: /dictate/i }),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
  });
});
