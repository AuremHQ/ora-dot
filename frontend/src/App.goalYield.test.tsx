import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// AUTONOMY A2 yield chat wire (Teji "continue" 2026-12-18):
// while a goal is running and Teji sends a chat message —
// 1. POST /api/goals/message pauses the goal (yield), note in this chat.
// 2. The answer lands in this chat window (normal chat run), user msg once.
// 3. After the answer the goal resumes, "running again" note exactly once.
// "rok do"/"stop" = halt+save, no chat run. On a paused goal,
// "aage chalao"/"continue" = resume, no chat run. No goal = normal send.

type Call = { path: string; method: string; body: Record<string, unknown> };

function resp(body: unknown) {
  return {
    ok: true,
    status: 200,
    clone() {
      return this;
    },
    json: async () => body,
  } as Response;
}

function installGoalFetch(opts: {
  active: string | null;
  action?: string;
  pausedGoal?: string | null;
}) {
  installHealthyFetch();
  const healthy = globalThis.fetch;
  const calls: Call[] = [];
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const path = raw.split("?")[0];
    const method = (init?.method ?? "GET").toUpperCase();
    let body: Record<string, unknown> = {};
    try {
      body = init?.body ? JSON.parse(String(init.body)) : {};
    } catch {
      body = {};
    }
    if (path.startsWith("/api/goals") || path === "/api/chat" || path.startsWith("/api/chat/runs/")) {
      calls.push({ path, method, body });
    }
    if (path === "/api/goals/active") {
      return resp({ active: opts.active, state: opts.active ? { status: "running" } : null });
    }
    if (path === "/api/goals/message") {
      return resp({ ok: true, action: opts.action ?? "yield" });
    }
    if (path === "/api/goals/resume") return resp({ ok: true });
    if (path === "/api/goals") {
      return resp({
        goals: opts.pausedGoal
          ? [{ goal_id: opts.pausedGoal, title: "t", status: "paused", current_step: 1, steps_total: 3, budget: {}, budget_used: {}, paused_reason: "yield", question: null, fail_reason: null, active: false, interrupted: false, updated_at: "" }]
          : [],
      });
    }
    if (path === "/api/chat") {
      return resp({ run_id: "run-yield-1", status: "running", conversation_id: "tmp-c1" });
    }
    if (path === "/api/chat/runs/run-yield-1") {
      return resp({
        run_id: "run-yield-1",
        status: "done",
        result: { reply: "This is the yield answer.", conversation_id: "tmp-c1" },
      });
    }
    return healthy(input as never, init as never);
  };
  return calls;
}

async function sendText(text: string) {
  const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  return input;
}

describe("A2 yield chat wire", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => cleanup());

  it("goal active + message: pause note, answer in this chat, then resume note — each exactly once", async () => {
    const calls = installGoalFetch({ active: "g1", action: "yield" });
    render(<App />);
    await sendText("mera sawal suno");
    await waitFor(
      () => expect(calls.some((c) => c.path === "/api/goals/resume")).toBe(true),
      { timeout: 5000 },
    );
    const msg = calls.find((c) => c.path === "/api/goals/message")!;
    expect(msg.body.text).toBe("mera sawal suno");
    // Order: message (pause) first, chat answer in the middle, resume last.
    const order = calls.map((c) => c.path);
    expect(order.indexOf("/api/goals/message")).toBeLessThan(order.indexOf("/api/chat"));
    expect(order.indexOf("/api/chat")).toBeLessThan(order.indexOf("/api/goals/resume"));
    expect(calls.find((c) => c.path === "/api/goals/resume")!.body.goal_id).toBe("g1");
    expect(calls.filter((c) => c.path === "/api/goals/resume")).toHaveLength(1);
    expect(await screen.findByText(/This is the yield answer/)).toBeTruthy();
    expect(screen.getAllByText(/mera sawal suno/)).toHaveLength(1);
    expect(screen.getAllByText(/Goal paused/)).toHaveLength(1);
    expect(screen.getAllByText(/Goal is running again/)).toHaveLength(1);
  });

  it("'rok do': halt note, no chat run, no resume", async () => {
    const calls = installGoalFetch({ active: "g1", action: "kill" });
    render(<App />);
    const input = await sendText("rok do");
    expect(await screen.findByText(/Goal stopped/)).toBeTruthy();
    expect(calls.some((c) => c.path === "/api/chat")).toBe(false);
    expect(calls.some((c) => c.path === "/api/goals/resume")).toBe(false);
    await waitFor(() => expect(input.value).toBe(""));
  });

  it("paused goal + 'aage chalao': resume note, no chat run", async () => {
    const calls = installGoalFetch({ active: null, pausedGoal: "g9" });
    render(<App />);
    await sendText("aage chalao");
    expect(await screen.findByText(/Goal is running again/)).toBeTruthy();
    expect(calls.find((c) => c.path === "/api/goals/resume")!.body.goal_id).toBe("g9");
    expect(calls.some((c) => c.path === "/api/chat")).toBe(false);
  });

  it("'stop': halt note, no chat run, no resume", async () => {
    const calls = installGoalFetch({ active: "g1", action: "kill" });
    render(<App />);
    const input = await sendText("stop");
    expect(await screen.findByText(/Goal stopped/)).toBeTruthy();
    expect(
      calls.find((c) => c.path === "/api/goals/message")!.body.text,
    ).toBe("stop");
    expect(calls.some((c) => c.path === "/api/chat")).toBe(false);
    expect(calls.some((c) => c.path === "/api/goals/resume")).toBe(false);
    await waitFor(() => expect(input.value).toBe(""));
  });

  it("paused goal + 'continue': resume note, no chat run", async () => {
    const calls = installGoalFetch({ active: null, pausedGoal: "g9" });
    render(<App />);
    await sendText("continue");
    expect(await screen.findByText(/Goal is running again/)).toBeTruthy();
    expect(calls.find((c) => c.path === "/api/goals/resume")!.body.goal_id).toBe("g9");
    expect(calls.some((c) => c.path === "/api/chat")).toBe(false);
  });

  it("no goal: normal send, nothing goes to goals/message", async () => {
    const calls = installGoalFetch({ active: null });
    render(<App />);
    await sendText("normal sawal");
    await waitFor(() => expect(calls.some((c) => c.path === "/api/chat")).toBe(true));
    expect(calls.some((c) => c.path === "/api/goals/message")).toBe(false);
    expect(calls.some((c) => c.path === "/api/goals/resume")).toBe(false);
  });
});
