import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  memory: { list: vi.fn(), approve: vi.fn(), remove: vi.fn() },
}));
vi.mock("../api/client", () => ({ api }));

import MemoryCard from "./MemoryCard";

const item = (over: object = {}) => ({
  id: 1, key: "likes-tea", kind: "preference", content: "User likes green tea.",
  status: "proposed", created_at: "", updated_at: "", ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("MemoryCard (chunk 3)", () => {
  it("shows loading first, then the empty state", async () => {
    api.memory.list.mockResolvedValue({ memory: [] });
    render(<MemoryCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/nothing remembered yet/i)).toBeTruthy();
  });

  it("shows an error with Retry, and Retry reloads", async () => {
    api.memory.list.mockRejectedValueOnce(new Error("HTTP 500 on /api/memory: boom /home/x"));
    render(<MemoryCard />);
    expect(await screen.findByText(/could not load memory/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    api.memory.list.mockResolvedValue({ memory: [item()] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("likes-tea")).toBeTruthy();
  });

  it("proposed items get Approve and Reject, approved get Forget", async () => {
    api.memory.list.mockResolvedValue({
      memory: [item(), item({ id: 2, key: "name", status: "approved" })],
    });
    render(<MemoryCard />);
    await screen.findByText("likes-tea");
    expect(screen.getAllByRole("button", { name: /^approve$/i })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: /^reject$/i })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: /^forget$/i })).toHaveLength(1);
  });

  it("Approve calls the API once, even on a double click", async () => {
    api.memory.list.mockResolvedValue({ memory: [item()] });
    let release!: (v: unknown) => void;
    api.memory.approve.mockReturnValue(new Promise((r) => (release = r)));
    render(<MemoryCard />);
    const b = await screen.findByRole("button", { name: /^approve$/i });
    fireEvent.click(b);
    fireEvent.click(b);
    expect(api.memory.approve).toHaveBeenCalledTimes(1);
    api.memory.list.mockResolvedValue({ memory: [item({ status: "approved" })] });
    release({ ok: true });
    await waitFor(() => expect(screen.getByRole("button", { name: /^forget$/i })).toBeTruthy());
  });

  it("Reject removes the proposal through the API", async () => {
    api.memory.list.mockResolvedValue({ memory: [item()] });
    api.memory.remove.mockResolvedValue({ ok: true });
    render(<MemoryCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^reject$/i }));
    await waitFor(() => expect(api.memory.remove).toHaveBeenCalledWith(1));
  });

  it("a failed approve shows the server's plain reason and keeps the item", async () => {
    api.memory.list.mockResolvedValue({ memory: [item()] });
    api.memory.approve.mockResolvedValue({ ok: false, error: "memory item 1 is already approved" });
    render(<MemoryCard />);
    fireEvent.click(await screen.findByRole("button", { name: /^approve$/i }));
    expect(await screen.findByText(/already approved/i)).toBeTruthy();
    expect(screen.getByText("likes-tea")).toBeTruthy();
  });

  it("has a title, one line and a source footer", async () => {
    api.memory.list.mockResolvedValue({ memory: [] });
    render(<MemoryCard />);
    expect(screen.getByRole("heading", { name: /memory/i })).toBeTruthy();
    expect(screen.getByText(/source: memory/i)).toBeTruthy();
  });

  it("renders memory text as text, never as HTML", async () => {
    api.memory.list.mockResolvedValue({
      memory: [item({ content: "<img src=x onerror=alert(1)>" })],
    });
    render(<MemoryCard />);
    await screen.findByText("likes-tea");
    expect(document.querySelector("img")).toBeNull();
  });
});
