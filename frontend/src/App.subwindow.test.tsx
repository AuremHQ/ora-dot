import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { installHealthyFetch } from "./test/mockFetch";

// Second chat window (Teji 2026-12-18 11:45): a task runs in one
// window, the user opens a fresh second window and works there.
// The first task keeps running (backend queue is serial — the
// second answer honestly shows Queued), each window keeps its own
// draft/chat, and switching back shows the first window as it was.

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

function installChatFetch() {
  installHealthyFetch();
  const healthy = globalThis.fetch;
  const calls: { path: string; method: string; body: Record<string, unknown> }[] = [];
  let runSeq = 0;
  const runStatus: Record<string, string> = {};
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
    if (path === "/api/models") {
      return resp({ models: [
        { name: "orcarouter/Qwen4-35B-A3B-abliterated:mix-31g" },
        { name: "qwen3:4b-instruct" },
        { name: "qwen3:8b" },
      ] });
    }
    if (path === "/api/goals/active") return resp({ active: null, state: null });
    if (path === "/api/chat" && method === "POST") {
      runSeq += 1;
      const runId = `run-${runSeq}`;
      // First run generates, second honestly queues behind it.
      runStatus[runId] = "running";
      calls.push({ path, method, body });
      return resp({
        run_id: runId,
        status: runStatus[runId],
        stage: runStatus[runId] === "queued" ? "queued" : "generating",
        stage_label: runStatus[runId] === "queued" ? "Queued" : "Generating",
        conversation_id: `conv-${runSeq}`,
      });
    }
    const m = path.match(/^\/api\/chat\/runs\/(run-\d+)$/);
    if (m) {
      const st = runStatus[m[1]] ?? "running";
      return resp({
        run_id: m[1],
        status: st,
        stage: st === "queued" ? "queued" : "generating",
        stage_label: st === "queued" ? "Queued" : "Generating",
      });
    }
    if (path.startsWith("/api/conversations/")) {
      return resp({ conversation: { id: "x" }, messages: [], context: null });
    }
    return healthy(input as never, init as never);
  };
  return { calls, runStatus };
}

async function sendText(text: string) {
  const input = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: text } });
  fireEvent.keyDown(input, { key: "Enter" });
}

describe("second chat window", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });
  afterEach(() => cleanup());

  it("opens a fresh window while the first task keeps running, drafts stay per window", async () => {
    installChatFetch();
    render(<App />);
    await sendText("first task please");
    await screen.findByText("first task please");

    // Open the second window: fresh chat, first task not stopped.
    fireEvent.click(await screen.findByRole("button", { name: /new window/i }));
    await waitFor(() =>
      expect(screen.queryByText("first task please")).toBeNull(),
    );
    // First window tab shows it is still working.
    expect(
      screen.getByRole("tab", { name: /window 1.*working/i }),
    ).toBeTruthy();

    // Draft in window 2, switch back: window 1 chat intact.
    const input2 = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    fireEvent.change(input2, { target: { value: "second draft" } });
    fireEvent.click(screen.getByRole("tab", { name: /window 1/i }));
    await screen.findByText("first task please");

    // Back to window 2: its draft survived the switch.
    fireEvent.click(screen.getByRole("tab", { name: /window 2/i }));
    const input2b = (await screen.findByLabelText("Ask Dot")) as HTMLTextAreaElement;
    await waitFor(() => expect(input2b.value).toBe("second draft"));
  });

  it("second window send runs in parallel on the fast model, no queue", async () => {
    const { calls } = installChatFetch();
    render(<App />);
    await sendText("first task please");
    await screen.findByText("first task please");
    fireEvent.click(await screen.findByRole("button", { name: /new window/i }));
    await sendText("second task please");
    await screen.findByText("second task please");
    // Both sends reached the backend and BOTH generate at once:
    // window 2 runs on the fast CPU model so nothing queues.
    await waitFor(() =>
      expect(calls.filter((c) => c.path === "/api/chat")).toHaveLength(2),
    );
    const second = calls.filter((c) => c.path === "/api/chat")[1];
    expect(second.body.model).toBe("qwen3:4b-instruct");
    expect(second.body.num_gpu).toBe(0);
    expect(screen.queryByText(/queued/i)).toBeNull();
    expect(
      screen.getByRole("tab", { name: /window 1.*working/i }),
    ).toBeTruthy();
  });
});
