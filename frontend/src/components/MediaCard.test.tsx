import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ media: { files: vi.fn(), useInChat: vi.fn() } }));
vi.mock("../api/client", () => ({ api }));

import MediaCard from "./MediaCard";

const f = (name: string, kind = "image", size = 2048) => ({
  name, kind, size, modified: "2026-12-16T08:00:00Z",
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("MediaCard (chunk 5)", () => {
  it("loading, then empty", async () => {
    api.media.files.mockResolvedValue({ ok: true, files: [] });
    render(<MediaCard conversationId="c1" />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/no media files yet/i)).toBeTruthy();
  });

  it("lists files as text; no path shown", async () => {
    api.media.files.mockResolvedValue({
      ok: true,
      files: [f("a.png"), f("<img src=x onerror=1>.png"), f("b.mp4", "video")],
    });
    render(<MediaCard conversationId="c1" />);
    expect(await screen.findByText("a.png")).toBeTruthy();
    expect(screen.getByText(/onerror/)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/video/)).toBeTruthy();
  });

  it("search filters, and saves only the word", async () => {
    api.media.files.mockResolvedValue({ ok: true, files: [f("cat.png"), f("dog.png")] });
    const save = vi.fn();
    render(<MediaCard conversationId="c1" onStateChange={save} />);
    await screen.findByText("cat.png");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "cat" } });
    fireEvent.click(screen.getByRole("button", { name: /search/i }));
    expect(screen.queryByText("dog.png")).toBeNull();
    expect(save).toHaveBeenCalledWith({ q: "cat" });
  });

  it("Use in chat sends the plain name once, even on a double click", async () => {
    api.media.files.mockResolvedValue({ ok: true, files: [f("a.png")] });
    let release: (v: unknown) => void = () => undefined;
    api.media.useInChat.mockReturnValue(new Promise((r) => (release = r)));
    const used = vi.fn();
    render(<MediaCard conversationId="c1" onUsed={used} />);
    const b = await screen.findByRole("button", { name: /use in chat/i });
    fireEvent.click(b);
    fireEvent.click(b);
    expect(api.media.useInChat).toHaveBeenCalledTimes(1);
    expect(api.media.useInChat).toHaveBeenCalledWith("c1", "a.png");
    release({ ok: true, content: "Use this image file: a.png" });
    await waitFor(() => expect(used).toHaveBeenCalledWith("Use this image file: a.png"));
    expect(screen.getByText(/added to this chat/i)).toBeTruthy();
  });

  it("a failed use says so in plain words", async () => {
    api.media.files.mockResolvedValue({ ok: true, files: [f("a.png")] });
    api.media.useInChat.mockResolvedValue({ ok: false, error: "C:/x/secret failed" });
    render(<MediaCard conversationId="c1" />);
    fireEvent.click(await screen.findByRole("button", { name: /use in chat/i }));
    await waitFor(() => expect(screen.getByText(/could not use that file/i)).toBeTruthy());
    expect(document.body.textContent).not.toContain("C:/x");
  });

  it("no conversation: Use in chat is disabled", async () => {
    api.media.files.mockResolvedValue({ ok: true, files: [f("a.png")] });
    render(<MediaCard conversationId={null} />);
    const b = (await screen.findByRole("button", { name: /use in chat/i })) as HTMLButtonElement;
    expect(b.disabled).toBe(true);
  });

  it("error: plain words and Retry", async () => {
    api.media.files.mockRejectedValueOnce(new Error("HTTP 500 /home/x"));
    render(<MediaCard conversationId="c1" />);
    expect(await screen.findByText(/could not load media/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    api.media.files.mockResolvedValue({ ok: true, files: [f("a.png")] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("a.png")).toBeTruthy();
  });
});
