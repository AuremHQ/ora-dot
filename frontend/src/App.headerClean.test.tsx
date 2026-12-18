import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji 2026-12-18 13:46 (screenshot, red lines): Dot now does
// everything itself, so the top header is cleaned up.
// 1. Skill / Local / Approvals / Ask before acting / Commands /
//    Pin are removed from the header (the features stay reachable
//    from the sidebar, Ctrl+K and the command palette).
// 2. Window tabs + New window + window model + New chat move into
//    the header, compact.
// 3. Stop status row me; bear neeche input line par (17:02).
// 4. Connection status is only a light (no Online/Offline text),
//    next to "Chat" in the top-left.

describe("header clean-up (Teji 2026-12-18 13:46)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    installHealthyFetch();
  });
  afterEach(() => cleanup());

  it("header has none of the removed buttons", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    const header = document.querySelector("header.top") as HTMLElement;
    expect(header).toBeTruthy();
    expect(within(header).queryByRole("button", { name: /Skill/ })).toBeNull();
    expect(within(header).queryByLabelText("Skill")).toBeNull();
    expect(within(header).queryByText("Local")).toBeNull();
    expect(within(header).queryByRole("button", { name: /Approvals/ })).toBeNull();
    expect(header.querySelector(".pill-mode")).toBeNull();
    expect(within(header).queryByRole("button", { name: /command palette/i })).toBeNull();
    expect(within(header).queryByRole("button", { name: /Pin Dot/ })).toBeNull();
  });

  it("window controls and New chat live compact in the header", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    const header = document.querySelector("header.top") as HTMLElement;
    expect(within(header).getByRole("tab", { name: /Window 1/ })).toBeTruthy();
    expect(within(header).getByRole("button", { name: "+ New window" })).toBeTruthy();
    expect(within(header).getByRole("button", { name: "New chat" })).toBeTruthy();
    expect(header.querySelector(".window-controls")).toBeTruthy();
  });

  it("connection is only a light next to Chat, no Online text anywhere", async () => {
    render(<App />);
    await screen.findByText("ORA Dot");
    const header = document.querySelector("header.top") as HTMLElement;
    const light = within(header).getByRole("status");
    expect(light.getAttribute("aria-label")).toMatch(/^Connection: /);
    expect(light.textContent?.trim()).toBe("");
    expect((light as HTMLElement).style.position).not.toBe("fixed");
    // The light sits next to the Chat title in the header.
    const title = header.querySelector("h1") as HTMLElement;
    expect(title).toBeTruthy();
    expect(
      light.compareDocumentPosition(title) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(screen.queryByText("Online")).toBeNull();
    expect(screen.queryByText("Offline")).toBeNull();
  });

  it("Stop in status row, bear below on the input line (17:02)", async () => {
    const healthy = globalThis.fetch;
    globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
      const raw =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.pathname
            : input.url;
      const path = raw.split("?")[0];
      if (path === "/api/chat" || path === "/api/chat/runs/r1") {
        return {
          ok: true,
          status: 200,
          clone() {
            return this;
          },
          json: async () => ({
            run_id: "r1",
            conversation_id: "c1",
            status: "running",
            stage: "generating",
            stage_label: "Generating",
            partial_reply: "",
            result: null,
          }),
        } as Response;
      }
      return healthy(input as never, init as never);
    };
    render(<App />);
    const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "go" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    const dock = await screen.findByTestId("generating-dock");
    const top = dock.querySelector(".generating-top") as HTMLElement;
    const head = dock.querySelector(".generating-head") as HTMLElement;
    const stop = within(head).getByRole("button", { name: "Stop" });
    const walk = top.querySelector(".teddy-walk") as HTMLElement;
    expect(walk).toBeTruthy();
    // Bear status row ke neeche, input card ki line par.
    expect(
      stop.compareDocumentPosition(walk) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });
});
