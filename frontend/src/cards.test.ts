import { describe, expect, it } from "vitest";
import type { ChatMessage, PersistedCard } from "./api/client";
import { applyCards, browserCardPatch } from "./cards";

function card(over: Partial<PersistedCard>): PersistedCard {
  return {
    id: 1,
    kind: "browser",
    v: 1,
    state: {},
    stale: false,
    updated_at: "2026-12-15T00:00:00+00:00",
    ...over,
  };
}

function msg(cards?: PersistedCard[]): ChatMessage {
  return { id: 5, role: "assistant", content: "ok", cards };
}

describe("applyCards (reload brings the cards back)", () => {
  it("leaves a message without cards exactly as it was", () => {
    const m = msg();
    expect(applyCards(m)).toBe(m);
    expect(applyCards(msg([]))).toEqual(msg([]));
  });

  it("restores a started browser run with its task and card id", () => {
    const out = applyCards(
      msg([card({ id: 9, state: { run_id: 7, task: "find prices" } })]),
    );
    expect(out.browser_agent_run_id).toBe(7);
    expect(out.browser_agent_task).toBe("find prices");
    expect(out.browser_card_id).toBe(9);
    expect(out.browser_card_stale).toBe(false);
  });

  it("restores an offer (no run yet) as the Start card", () => {
    const out = applyCards(
      msg([card({ state: { offered: true, task: "open example.com" } })]),
    );
    expect(out.browser_agent_offer).toEqual({ task: "open example.com" });
    expect(out.browser_agent_run_id).toBeUndefined();
  });

  it("flags a stale running card so it re-checks instead of looking live", () => {
    const out = applyCards(
      msg([
        card({
          stale: true,
          state: { run_id: 2, status: "interrupted", last_status: "running" },
        }),
      ]),
    );
    expect(out.browser_card_stale).toBe(true);
    expect(out.browser_agent_run_id).toBe(2);
  });

  it("restores a failure card with the fields the UI renders", () => {
    const failure = {
      kind: "ollama_down",
      title: "Ollama is not answering",
      detail: "refused",
      safe: "Nothing was changed.",
    };
    const out = applyCards(
      msg([card({ kind: "failure", state: { failure } })]),
    );
    expect(out.failure).toEqual(failure);
  });

  it("restores setup buttons", () => {
    const items = [{ service: "gmail", section: "connectors", label: "Connect Gmail" }];
    const out = applyCards(
      msg([card({ kind: "needs_setup", state: { items } })]),
    );
    expect(out.needs_setup).toEqual(items);
  });

  it("keeps a vault card as names only and renders nothing from it", () => {
    const out = applyCards(
      msg([card({ kind: "vault", state: { names: ["github"] } })]),
    );
    expect(out.cards?.[0].state).toEqual({ names: ["github"] });
    expect(out.browser_agent_run_id).toBeUndefined();
    expect(out.failure).toBeUndefined();
  });

  it("ignores junk state without throwing", () => {
    const junk = [
      card({ state: { run_id: "x" as unknown as number } }),
      card({ kind: "failure", state: { failure: "no" } }),
      card({ kind: "needs_setup", state: { items: "no" } }),
    ];
    expect(() => applyCards(msg(junk))).not.toThrow();
  });

  it("does not change the original message object", () => {
    const m = msg([card({ state: { run_id: 3, task: "t" } })]);
    applyCards(m);
    expect(m.browser_agent_run_id).toBeUndefined();
  });
});

describe("browserCardPatch", () => {
  it("keeps only the small fields", () => {
    const p = browserCardPatch({
      status: "running",
      summary: "x".repeat(900),
      turn: 3,
      tool: "browser_open",
      what: "opened",
    });
    expect(p.status).toBe("running");
    expect((p.summary as string).length).toBe(500);
    expect(p.last_step).toEqual({ turn: 3, tool: "browser_open", what: "opened" });
  });

  it("is empty when there is nothing to save", () => {
    expect(browserCardPatch({})).toEqual({});
  });
});
