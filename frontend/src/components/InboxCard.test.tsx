import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  dropInbox: { status: vi.fn(), list: vi.fn(), draft: vi.fn() },
}));
vi.mock("../api/client", () => ({ api }));

import InboxCard from "./InboxCard";

const it1 = (over: object = {}) => ({
  id: 5, filename: "invoice.txt", size_bytes: 1200, mtime_ns: 0, sha256: "x",
  state: "new", noticed_at: "", created_at: "", ...over,
});
const status = (over: object = {}) => ({ configured: true, enabled: true, new_count: 1, ...over });

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("InboxCard (chunk 3)", () => {
  it("loading, then empty when nothing arrived", async () => {
    api.dropInbox.status.mockResolvedValue(status({ new_count: 0 }));
    api.dropInbox.list.mockResolvedValue({ items: [] });
    render(<InboxCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/no files waiting/i)).toBeTruthy();
  });

  it("not configured: says so plainly, no list call", async () => {
    api.dropInbox.status.mockResolvedValue(status({ configured: false }));
    render(<InboxCard />);
    expect(await screen.findByText(/no folder chosen/i)).toBeTruthy();
    expect(api.dropInbox.list).not.toHaveBeenCalled();
  });

  it("error with Retry, no raw detail", async () => {
    api.dropInbox.status.mockRejectedValueOnce(new Error("HTTP 500 /x/y"));
    render(<InboxCard />);
    expect(await screen.findByText(/could not load the drop inbox/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/x/y");
    api.dropInbox.status.mockResolvedValue(status());
    api.dropInbox.list.mockResolvedValue({ items: [it1()] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("invoice.txt")).toBeTruthy();
  });

  it("Draft sends the instruction and shows the score and cited claims", async () => {
    api.dropInbox.status.mockResolvedValue(status());
    api.dropInbox.list.mockResolvedValue({ items: [it1()] });
    api.dropInbox.draft.mockResolvedValue({
      ok: true,
      draft: { draft_id: "d1", draft: "Thanks, paying Friday.", claims: [{ text: "a", passage: "p1" }], missing: ["due date"], conflicts: [] },
      score: { score: 80, passed: 4, failed: 1, pending: 0, blocked: false, checks: [] },
    });
    render(<InboxCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^draft$/i }));
    await waitFor(() => expect(api.dropInbox.draft).toHaveBeenCalledWith(5, expect.stringMatching(/\S/)));
    expect(await screen.findByText(/thanks, paying friday/i)).toBeTruthy();
    expect(screen.getByText(/80/)).toBeTruthy();
    expect(screen.getByText(/due date/i)).toBeTruthy();
    // approve / export are NOT here: they stay in Drop Inbox
    expect(screen.queryByRole("button", { name: /approve|export/i })).toBeNull();
    expect(screen.getByText(/open drop inbox to approve/i)).toBeTruthy();
  });

  it("Draft once per click even on a double click", async () => {
    api.dropInbox.status.mockResolvedValue(status());
    api.dropInbox.list.mockResolvedValue({ items: [it1()] });
    api.dropInbox.draft.mockReturnValue(new Promise(() => undefined));
    render(<InboxCard />);
    const b = await screen.findByRole("button", { name: /^draft$/i });
    fireEvent.click(b);
    fireEvent.click(b);
    expect(api.dropInbox.draft).toHaveBeenCalledTimes(1);
  });

  it("a failed draft shows the plain reason and the file stays", async () => {
    api.dropInbox.status.mockResolvedValue(status());
    api.dropInbox.list.mockResolvedValue({ items: [it1()] });
    api.dropInbox.draft.mockResolvedValue({ ok: false, error: "the model could not be reached" });
    render(<InboxCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^draft$/i }));
    expect(await screen.findByText(/model could not be reached/i)).toBeTruthy();
    expect(screen.getByText("invoice.txt")).toBeTruthy();
  });

  it("title, one line, source footer; file names render as text", async () => {
    api.dropInbox.status.mockResolvedValue(status());
    api.dropInbox.list.mockResolvedValue({ items: [it1({ filename: "<i>a</i>.txt" })] });
    render(<InboxCard />);
    expect(screen.getByRole("heading", { name: /drop inbox/i })).toBeTruthy();
    expect(screen.getByText(/source: drop inbox/i)).toBeTruthy();
    await screen.findByText("<i>a</i>.txt");
    expect(document.querySelector("i")).toBeNull();
  });
});
