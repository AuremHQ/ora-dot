import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import App from "./App";
import { installFailingFetch } from "./test/mockFetch";

describe("API error", () => {
  it("shows an error state, not a blank page", async () => {
    // The api module's transport fails: every request answers HTTP 500,
    // so api.health() rejects and App puts the error in its .error UI.
    // (Mocked at the fetch layer so the real req() error path runs.)
    // Raw "HTTP 500 on /api/health" must never show (friendlyError) —
    // the banner is the plain English server-error line. Connection
    // status itself shows in one place only: the OnlineLight pill.
    installFailingFetch();
    // Desktop viewport so the sidebar brand reads "ORA Dot" (see App.test.tsx).
    Object.defineProperty(window, "innerWidth", {
      value: 1280,
      configurable: true,
    });
    render(<App />);
    await waitFor(() => {
      const el = document.querySelector(".error");
      expect(el).not.toBeNull();
      expect(el?.textContent).toMatch(/Something went wrong in the Dot server/);
      expect(el?.textContent).not.toMatch(/HTTP 500/);
    });
    // The app shell is still there — an error state, not a blank page.
    await screen.findByText("ORA Dot");
    expect(document.querySelector(".app")).not.toBeNull();
  });
});
