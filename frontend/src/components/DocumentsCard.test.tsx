import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  documents: { list: vi.fn(), upload: vi.fn() },
}));
vi.mock("../api/client", () => ({ api }));

import DocumentsCard from "./DocumentsCard";

const doc = (over: object = {}) => ({
  id: 1, title: "Plan", path: "/d/1.md", managed: 1, created_at: "", updated_at: "", ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("DocumentsCard (chunk 3)", () => {
  it("loading, then empty", async () => {
    api.documents.list.mockResolvedValue({ documents: [] });
    render(<DocumentsCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/no documents yet/i)).toBeTruthy();
  });

  it("error with Retry, no raw detail", async () => {
    api.documents.list.mockRejectedValueOnce(new Error("HTTP 500 /secret/path"));
    render(<DocumentsCard />);
    expect(await screen.findByText(/could not load documents/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/secret/path");
    api.documents.list.mockResolvedValue({ documents: [doc()] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("Plan")).toBeTruthy();
  });

  it("search calls list with the query and saves it as card state", async () => {
    api.documents.list.mockResolvedValue({ documents: [doc()] });
    const onState = vi.fn();
    render(<DocumentsCard onStateChange={onState} />);
    await screen.findByText("Plan");
    fireEvent.change(screen.getByLabelText(/search documents/i), { target: { value: "tea" } });
    fireEvent.click(screen.getByRole("button", { name: /^search$/i }));
    await waitFor(() => expect(api.documents.list).toHaveBeenLastCalledWith("tea"));
    expect(onState).toHaveBeenCalledWith({ q: "tea" });
  });

  it("restores the saved search word", async () => {
    api.documents.list.mockResolvedValue({ documents: [] });
    render(<DocumentsCard initialQuery="tea" />);
    await waitFor(() => expect(api.documents.list).toHaveBeenCalledWith("tea"));
  });

  it("upload sends the file and refreshes the list", async () => {
    api.documents.list.mockResolvedValue({ documents: [] });
    api.documents.upload.mockResolvedValue({ ok: true, document: doc() });
    render(<DocumentsCard />);
    await screen.findByText(/no documents yet/i);
    const file = new File(["hello"], "a.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText(/add a file/i), { target: { files: [file] } });
    await waitFor(() => expect(api.documents.upload).toHaveBeenCalledWith(file));
    await waitFor(() => expect(api.documents.list.mock.calls.length).toBeGreaterThan(1));
  });

  it("a refused upload shows the server's reason", async () => {
    api.documents.list.mockResolvedValue({ documents: [] });
    api.documents.upload.mockResolvedValue({ ok: false, error: "file type not allowed — use .txt" });
    render(<DocumentsCard />);
    await screen.findByText(/no documents yet/i);
    const file = new File(["x"], "a.exe");
    fireEvent.change(screen.getByLabelText(/add a file/i), { target: { files: [file] } });
    expect(await screen.findByText(/file type not allowed/i)).toBeTruthy();
  });

  it("a file over 10 MB is stopped in the browser, no request", async () => {
    api.documents.list.mockResolvedValue({ documents: [] });
    render(<DocumentsCard />);
    await screen.findByText(/no documents yet/i);
    const big = new File([new Uint8Array(10 * 1024 * 1024 + 1)], "big.txt");
    fireEvent.change(screen.getByLabelText(/add a file/i), { target: { files: [big] } });
    expect((await screen.findByRole("status")).textContent).toMatch(/over 10 MB/);
    expect(api.documents.upload).not.toHaveBeenCalled();
  });

  it("title, one line, source footer; titles render as text", async () => {
    api.documents.list.mockResolvedValue({ documents: [doc({ title: "<b>x</b>" })] });
    render(<DocumentsCard />);
    expect(screen.getByRole("heading", { name: /documents/i })).toBeTruthy();
    expect(screen.getByText(/source: documents/i)).toBeTruthy();
    await screen.findByText("<b>x</b>");
    expect(document.querySelector("b")).toBeNull();
  });
});
