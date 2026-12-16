import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-15 (screenshot): the bottom input was stuck on
// "Old chat — read-only" and no text could be typed. The read-only
// state of an old per-bot chat leaked into the main chat: Clear did
// not reset it, opening a normal chat from Past chats did not reset
// it, and a reload restored the old chat as the trapped main view
// with the only Back button at the top of a long thread.
//
// Rules pinned here:
// 1. Viewing an old chat is read-only, with a clear Back button at
//    the composer (always visible), and Back makes the main input
//    writable again.
// 2. Clear from the composer menu leaves read-only behind — the
//    empty main chat input is writable.
// 3. An old chat is never restored as the trapped main view: its id
//    is not kept as the last conversation, so a reload opens a
//    writable main chat.

const OLD_CHAT = {
  id: "old1",
  title: "Old bot chat",
  bot_id: "coder",
  read_only: true,
  messages: [
    { id: 1, role: "user", content: "purana sawal" },
    { id: 2, role: "assistant", content: "purana jawab" },
  ],
};

function installOldChatFetch() {
  installHealthyFetch();
  const healthy = globalThis.fetch;
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const raw =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.pathname
          : input.url;
    if (raw.split("?")[0] === "/api/conversations/old1") {
      return {
        ok: true,
        status: 200,
        clone() {
          return this;
        },
        json: async () => OLD_CHAT,
      } as Response;
    }
    return healthy(input as never, init as never);
  };
}

async function renderInOldChat() {
  window.localStorage.setItem("ora-dot-conversation-id", "old1");
  installOldChatFetch();
  render(<App />);
  const input = (await screen.findByLabelText(
    "Ask Dot",
  )) as HTMLTextAreaElement;
  await waitFor(() => expect(input.disabled).toBe(true));
  expect(input.placeholder).toContain("read-only");
  return input;
}

describe("chat input stays writable (old-chat read-only does not leak)", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });
  afterEach(() => cleanup());

  it("old chat: composer Back button returns a writable main input", async () => {
    const input = await renderInOldChat();
    const back = screen.getByTestId("read-only-back");
    fireEvent.click(back);
    await waitFor(() => expect(input.disabled).toBe(false));
    fireEvent.change(input, { target: { value: "hello Dot" } });
    expect(input.value).toBe("hello Dot");
  });

  it("Clear from the composer menu leaves read-only behind", async () => {
    const input = await renderInOldChat();
    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(input.disabled).toBe(false));
    fireEvent.change(input, { target: { value: "naya sawal" } });
    expect(input.value).toBe("naya sawal");
  });

  it("old chat id is not kept as the last conversation (no reload trap)", async () => {
    await renderInOldChat();
    await waitFor(() =>
      expect(window.localStorage.getItem("ora-dot-conversation-id")).toBeNull(),
    );
  });
});
