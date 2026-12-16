import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  plugins: { list: vi.fn(), enable: vi.fn(), disable: vi.fn() },
}));
vi.mock("../api/client", () => ({ api }));

import PluginsCard from "./PluginsCard";

const plug = (over: object = {}) => ({
  name: "cinematic", source: "built-in", path: "C:/x", enabled: true,
  score: 92, severity: "low", installed_at: "", ...over,
});
const refusal = (over: object = {}) => ({
  name: "evil", source: "C:/dl/evil", score: 12, severity: "critical",
  reason: "SkillSpector found critical issues", findings: [], at: "", ...over,
});

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

describe("PluginsCard (chunk 5)", () => {
  it("loading, then empty", async () => {
    api.plugins.list.mockResolvedValue({ plugins: [], refused: [] });
    render(<PluginsCard />);
    expect(screen.getByText(/loading/i)).toBeTruthy();
    expect(await screen.findByText(/no plugins installed yet/i)).toBeTruthy();
  });

  it("shows the scan score and the refused list with its reason; text only", async () => {
    api.plugins.list.mockResolvedValue({
      plugins: [plug({ name: "<img src=x onerror=1>" })],
      refused: [refusal()],
    });
    render(<PluginsCard />);
    expect(await screen.findByText(/onerror/)).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/score 92/i)).toBeTruthy();
    expect(screen.getByText("evil")).toBeTruthy();
    expect(screen.getByText(/found critical issues/i)).toBeTruthy();
  });

  it("says where to install: the Skills page, behind the scan", async () => {
    api.plugins.list.mockResolvedValue({ plugins: [plug()], refused: [] });
    render(<PluginsCard />);
    expect(await screen.findByText(/scanned by skillspector/i)).toBeTruthy();
  });

  it("error: plain words and Retry", async () => {
    api.plugins.list.mockRejectedValueOnce(new Error("HTTP 500 /home/x"));
    render(<PluginsCard />);
    expect(await screen.findByText(/could not load plugins/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain("/home/x");
    api.plugins.list.mockResolvedValue({ plugins: [plug()], refused: [] });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("cinematic")).toBeTruthy();
  });

  it("Turn off calls disable once even on a double click", async () => {
    api.plugins.list.mockResolvedValue({ plugins: [plug()], refused: [] });
    let release: (v: unknown) => void = () => undefined;
    api.plugins.disable.mockReturnValue(new Promise((r) => (release = r)));
    render(<PluginsCard />);
    const b = await screen.findByRole("button", { name: /turn off/i });
    fireEvent.click(b);
    fireEvent.click(b);
    expect(api.plugins.disable).toHaveBeenCalledTimes(1);
    api.plugins.list.mockResolvedValue({ plugins: [plug({ enabled: false })], refused: [] });
    release({ ok: true });
    expect(await screen.findByRole("button", { name: /turn on/i })).toBeTruthy();
  });

  it("a failed change says so in plain words", async () => {
    api.plugins.list.mockResolvedValue({ plugins: [plug({ enabled: false })], refused: [] });
    api.plugins.enable.mockResolvedValue({ ok: false, error: "C:/secret/path boom" });
    render(<PluginsCard />);
    fireEvent.click(await screen.findByRole("button", { name: /turn on/i }));
    await waitFor(() => expect(screen.getByText(/could not change that/i)).toBeTruthy());
    expect(document.body.textContent).not.toContain("C:/secret");
  });
});
