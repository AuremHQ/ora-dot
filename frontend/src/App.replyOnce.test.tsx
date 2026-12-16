import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Teji, 2026-12-16 (phone screenshot, dot.auremcto.com): one reply
// printed TWICE on screen; after a refresh only one remained — the
// server stored one, the screen appended it twice.
//
// Root cause pinned here: the run poll fires every 700 ms and a
// poll fetch slower than that (phone, through the public link)
// overlaps the next one. Both in-flight polls can see the terminal
// "done" state, and each appends the reply to the thread.
//
// Rule: a finished run's reply is printed exactly once, however
// many polls observe the finish.

const REPLY = "Nice, congrats on starting it!";

function runBody(status: string) {
  return {
    run_id: "r1",
    conversation_id: "c1",
    status,
    stage: status,
    stage_label: status,
    created_at: "2026-12-16T16:35:00Z",
    stage_at: {},
    partial_reply: "",
    ttft_ms: 100,
    total_ms: 200,
    first_token_at: null,
    context_usage: null,
    result:
      status === "done"
        ? {
            reply: REPLY,
            conversation_id: "c1",
            actions: [],
            skill: "general-assistant",
            structured: null,
            status: "ok",
            citations: [],
            bot_id: "main",
            bot_name: "Ora Dot",
          }
        : null,
  };
}

function mockResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    clone: () => mockResponse(body),
    json: async () => body,
  } as Response;
}

describe("a finished reply prints exactly once", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => cleanup());

  it("overlapping slow polls that both see done append one reply", async () => {
    installHealthyFetch();
    const healthy = globalThis.fetch;
    let polls = 0;
    globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
      const raw =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.pathname
            : input.url;
      const path = raw.split("?")[0];
      if (path === "/api/chat") return mockResponse(runBody("running"));
      if (path === "/api/chat/runs/r1") {
        polls += 1;
        // Every poll is slower than the 700 ms poll interval, so
        // several are in flight at once — the phone-over-the-link
        // case from the screenshot. All of them see "done".
        await new Promise((r) => setTimeout(r, 900));
        return mockResponse(runBody("done"));
      }
      if (path === "/api/conversations/c1") {
        return mockResponse({
          id: "c1",
          title: "t",
          read_only: false,
          messages: [
            { id: 1, role: "user", content: "testing my link" },
            { id: 2, role: "assistant", content: REPLY, bot_name: "Ora Dot" },
          ],
          context: null,
          summary: null,
        });
      }
      return healthy(input as never, init as never);
    };

    render(<App />);
    const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "testing my link" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(
      () => expect(screen.getAllByText(REPLY).length).toBeGreaterThan(0),
      { timeout: 8000 },
    );
    // Let every overlapping poll land, then count.
    await new Promise((r) => setTimeout(r, 2500));
    expect(polls).toBeGreaterThan(1);
    expect(screen.getAllByText(REPLY)).toHaveLength(1);
  }, 20000);
});
