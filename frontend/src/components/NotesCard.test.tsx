import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  notes: { list: vi.fn(), get: vi.fn(), create: vi.fn() },
}));
vi.mock("../api/client", () => ({ api }));

import NotesCard from "./NotesCard";

const note = (over: object = {}) => ({
  id: 1, title: "Groceries", body: "milk", tags: "home", created_at: "", updated_at: "", ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("NotesCard (chunk 4)", () => {
  it("loading, then empty", async () => {
    api.notes.list.mockResolvedValue({ notes: [] });
    render(<NotesCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/no notes yet/i)).toBeTruthy();
  });

  it("error shows plain words and Retry reloads, no raw server text", async () => {
    api.notes.list.mockRejectedValueOnce(new Error("HTTP 500 /home/x/db.sqlite"));
    render(<NotesCard />);
    expect(await screen.findByText(/could not load notes/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    api.notes.list.mockResolvedValue({ notes: [note()] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("Groceries")).toBeTruthy();
  });

  it("note text is text, never HTML", async () => {
    api.notes.list.mockResolvedValue({ notes: [note({ title: "<img src=x onerror=alert(1)>" })] });
    render(<NotesCard />);
    await screen.findByText(/onerror/);
    expect(document.querySelector("img")).toBeNull();
  });

  it("search calls the API with the word and saves it on the card", async () => {
    api.notes.list.mockResolvedValue({ notes: [] });
    const onStateChange = vi.fn();
    render(<NotesCard onStateChange={onStateChange} />);
    await screen.findByText(/no notes yet/i);
    fireEvent.change(screen.getByLabelText(/search notes/i), { target: { value: "milk" } });
    fireEvent.click(screen.getByRole("button", { name: /^search$/i }));
    await waitFor(() => expect(api.notes.list).toHaveBeenLastCalledWith("milk"));
    expect(onStateChange).toHaveBeenCalledWith({ q: "milk" });
  });

  it("a reloaded card starts from its saved search word", async () => {
    api.notes.list.mockResolvedValue({ notes: [] });
    render(<NotesCard initialQuery="tea" />);
    await waitFor(() => expect(api.notes.list).toHaveBeenCalledWith("tea"));
    expect((screen.getByLabelText(/search notes/i) as HTMLInputElement).value).toBe("tea");
  });

  it("opening a note shows its body as text", async () => {
    api.notes.list.mockResolvedValue({ notes: [note()] });
    api.notes.get.mockResolvedValue({ note: note({ body: "<b>milk</b> and eggs" }) });
    render(<NotesCard />);
    fireEvent.click(await screen.findByRole("button", { name: /open groceries/i }));
    expect(await screen.findByText("<b>milk</b> and eggs")).toBeTruthy();
    expect(document.querySelector("b")).toBeNull();
  });

  it("adds a note once, even on a double click, then refreshes", async () => {
    api.notes.list.mockResolvedValue({ notes: [] });
    let release!: (v: unknown) => void;
    api.notes.create.mockReturnValue(new Promise((r) => (release = r)));
    render(<NotesCard />);
    await screen.findByText(/no notes yet/i);
    fireEvent.change(screen.getByLabelText(/^title$/i), { target: { value: "Ideas" } });
    fireEvent.change(screen.getByLabelText(/^note$/i), { target: { value: "ship it" } });
    const b = screen.getByRole("button", { name: /add note/i });
    fireEvent.click(b);
    fireEvent.click(b);
    expect(api.notes.create).toHaveBeenCalledTimes(1);
    expect(api.notes.create).toHaveBeenCalledWith("Ideas", "ship it", "");
    api.notes.list.mockResolvedValue({ notes: [note({ title: "Ideas" })] });
    release({ ok: true });
    expect(await screen.findByText("Ideas")).toBeTruthy();
  });

  it("an empty title is refused before any call", async () => {
    api.notes.list.mockResolvedValue({ notes: [] });
    render(<NotesCard />);
    await screen.findByText(/no notes yet/i);
    fireEvent.click(screen.getByRole("button", { name: /add note/i }));
    expect(api.notes.create).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toMatch(/title/i);
  });
});
