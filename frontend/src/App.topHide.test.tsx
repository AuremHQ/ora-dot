import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-16 (phone screenshot, circled): the top Project /
// New project / Old chats controls take the screen. Once the chat
// has started they must hide automatically; on a fresh empty chat
// they are back. The New chat button itself stays.

const STARTED_CHAT = {
  id: "started1",
  title: "Started chat",
  bot_id: "main",
  read_only: false,
  messages: [
    { id: 1, role: "user", content: "pehla sawal" },
    { id: 2, role: "assistant", content: "pehla jawab" },
  ],
};

function installStartedChatFetch() {
  installHealthyFetch();
  const healthy = globalThis.fetch;
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const raw =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.pathname
          : input.url;
    if (raw.split("?")[0] === "/api/conversations/started1") {
      return {
        ok: true,
        status: 200,
        clone() {
          return this;
        },
        json: async () => STARTED_CHAT,
      } as Response;
    }
    return healthy(input as never, init as never);
  };
}

describe("top project/old-chats controls hide once chat starts", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });
  afterEach(() => cleanup());

  it("empty chat: Project, New project and Old chats are visible", async () => {
    installHealthyFetch();
    render(<App />);
    expect(await screen.findByLabelText("New project name")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Old chats" })).toBeTruthy();
  });

  it("started chat: they hide automatically, New chat stays, and return on New chat", async () => {
    window.localStorage.setItem("ora-dot-conversation-id", "started1");
    installStartedChatFetch();
    render(<App />);
    await screen.findByText("pehla jawab");
    await waitFor(() =>
      expect(screen.queryByLabelText("New project name")).toBeNull(),
    );
    expect(screen.queryByRole("button", { name: "Old chats" })).toBeNull();
    const newChat = screen.getByRole("button", { name: "New chat" });
    fireEvent.click(newChat);
    expect(await screen.findByLabelText("New project name")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Old chats" })).toBeTruthy();
  });

  it("no bot selector beside the input; bot is picked from the sidebar", async () => {
    installHealthyFetch();
    render(<App />);
    await screen.findByLabelText("Ask Dot");
    // Bottom selector gone, so the flex:1 textarea takes its width.
    expect(screen.queryByTestId("bot-selector")).toBeNull();
    // Sidebar roster still offers the bot for selection.
    expect(
      await screen.findByRole("button", { name: "Dot" }),
    ).toBeTruthy();
  });
});
