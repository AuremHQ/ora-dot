import type { ChatMessage, NeedsSetup, RunFailure } from "./api/client";

/** Sidebar v3 chunk 0: turn the cards the server stored for a message
 * back into the fields the chat renderer already reads
 * (browser_agent_offer / browser_agent_run_id / failure / needs_setup),
 * so a reloaded chat shows its cards again with their last state.
 *
 * A browser card that was still running when the app went away arrives
 * with `stale: true` and status "interrupted": the card is restored
 * with its run id, so it re-checks the real run instead of looking
 * live on its own. Vault cards carry names only and have no renderer
 * yet (chunk 4); they are kept on `cards`, nothing more. */
export function applyCards(m: ChatMessage): ChatMessage {
  const cards = m.cards;
  if (!cards || cards.length === 0) return m;
  const out: ChatMessage = { ...m };
  for (const c of cards) {
    const st = c.state ?? {};
    if (c.kind === "browser") {
      const runId = typeof st.run_id === "number" ? st.run_id : null;
      const task = typeof st.task === "string" ? st.task : "";
      out.browser_card_id = c.id;
      out.browser_card_stale = c.stale === true;
      if (runId !== null) {
        out.browser_agent_run_id = runId;
        out.browser_agent_task = task || null;
      } else if (st.offered === true) {
        out.browser_agent_offer = { task };
      }
    } else if (c.kind === "failure") {
      const f = st.failure as RunFailure | undefined;
      if (f && typeof f === "object") out.failure = f;
    } else if (c.kind === "credential") {
      // Names only. A stored card never holds a value, and nothing
      // beyond these five fields is read from it.
      out.credential_requests = [
        ...(out.credential_requests ?? []),
        {
          card_id: c.id,
          service: typeof st.service === "string" ? st.service : "",
          kind: typeof st.kind === "string" ? st.kind : "token",
          reason: typeof st.reason === "string" ? st.reason : "",
          saved: st.saved === true,
          ...(typeof st.cancelled === "number" && st.cancelled > 0
            ? { cancelled: st.cancelled }
            : {}),
          ...(st.skipped === true ? { skipped: true } : {}),
        },
      ];
    } else if (c.kind === "needs_setup") {
      const items = st.items as NeedsSetup[] | undefined;
      if (Array.isArray(items)) out.needs_setup = items;
    }
  }
  return out;
}

/** The patch to save for a browser card when its run or approval
 * changes — only the small fields the server keeps. */
export function browserCardPatch(run: {
  status?: string;
  summary?: string | null;
  turn?: number | null;
  tool?: string | null;
  what?: string | null;
}): Record<string, unknown> {
  const patch: Record<string, unknown> = {};
  if (run.status) patch.status = run.status;
  if (run.summary) patch.summary = run.summary.slice(0, 500);
  if (run.tool) {
    patch.last_step = {
      turn: run.turn ?? 0,
      tool: run.tool,
      what: (run.what ?? "").slice(0, 200),
    };
  }
  return patch;
}
