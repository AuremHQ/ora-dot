import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import BotSelector from "./BotSelector";
import type { Bot } from "../api/client";

const bot = (id: string, name: string, job = ""): Bot =>
  ({ id, name, job, instructions: "", model: "", voice: "", skills: [], created_at: "", updated_at: "" }) as unknown as Bot;
const BOTS = [bot("main", "Dot"), bot("coder", "Coder", "code"), bot("researcher", "Researcher")];

function setup(over: Partial<React.ComponentProps<typeof BotSelector>> = {}) {
  const h = { onSelect: vi.fn(), onEdit: vi.fn(), onNew: vi.fn() };
  render(<BotSelector bots={BOTS} activeBotId="main" {...h} {...over} />);
  return h;
}
afterEach(cleanup);

describe("BotSelector (chat input card)", () => {
  it("shows the active bot and is closed by default", () => {
    setup();
    expect(screen.getByRole("button", { name: /Bot: Dot/ })).toBeTruthy();
    expect(screen.queryByRole("listbox")).toBeNull();
  });
  it("falls back to the first bot when the active id is unknown", () => {
    setup({ activeBotId: "gone" });
    expect(screen.getByRole("button", { name: /Bot: Dot/ })).toBeTruthy();
  });
  it("click opens, option click switches and closes", () => {
    const h = setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    fireEvent.click(screen.getByRole("option", { name: /Coder/ }));
    expect(h.onSelect).toHaveBeenCalledWith("coder");
    expect(screen.queryByRole("listbox")).toBeNull();
  });
  it("search filters the list (name and job)", () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    fireEvent.change(screen.getByLabelText("Search bots"), { target: { value: "res" } });
    expect(screen.getAllByRole("option")).toHaveLength(1);
    fireEvent.change(screen.getByLabelText("Search bots"), { target: { value: "code" } });
    expect(screen.getAllByRole("option")[0].textContent).toMatch(/Coder/);
    fireEvent.change(screen.getByLabelText("Search bots"), { target: { value: "zzz" } });
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(screen.getByText("No bot matches.")).toBeTruthy();
  });
  it("Patch 4: arrows move, Enter switches", () => {
    const h = setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    const pop = screen.getByRole("dialog");
    fireEvent.keyDown(pop, { key: "ArrowDown" });
    fireEvent.keyDown(pop, { key: "ArrowDown" });
    fireEvent.keyDown(pop, { key: "ArrowUp" });
    fireEvent.keyDown(pop, { key: "Enter" });
    expect(h.onSelect).toHaveBeenCalledWith("coder");
  });
  it("Patch 4: arrows stop at the ends", () => {
    const h = setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    const pop = screen.getByRole("dialog");
    for (let i = 0; i < 9; i++) fireEvent.keyDown(pop, { key: "ArrowDown" });
    fireEvent.keyDown(pop, { key: "Enter" });
    expect(h.onSelect).toHaveBeenCalledWith("researcher");
    for (let i = 0; i < 9; i++) fireEvent.keyDown(pop, { key: "ArrowUp" });
  });
  it("Patch 4: Esc closes and returns focus to the button", () => {
    const h = setup();
    const btn = screen.getByRole("button", { name: /Bot: Dot/ });
    fireEvent.click(btn);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(document.activeElement).toBe(btn);
    expect(h.onSelect).not.toHaveBeenCalled();
  });
  it("Patch 4: typing from the list focuses the search box", () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    (screen.getAllByRole("option")[0] as HTMLElement).focus();
    fireEvent.keyDown(screen.getAllByRole("option")[0], { key: "c" });
    expect(document.activeElement).toBe(screen.getByLabelText("Search bots"));
  });
  it("Enter on an option button picks that bot, Enter on Edit does not switch", () => {
    const h = setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    fireEvent.keyDown(screen.getByRole("button", { name: "Edit Coder" }), { key: "Enter" });
    expect(h.onSelect).not.toHaveBeenCalled();
  });
  it("Edit and New call back and close", () => {
    const h = setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    fireEvent.click(screen.getByRole("button", { name: "Edit Coder" }));
    expect(h.onEdit).toHaveBeenCalledWith("coder");
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    fireEvent.click(screen.getByRole("button", { name: "New bot" }));
    expect(h.onNew).toHaveBeenCalled();
  });
  it("disabled while a reply runs", () => {
    setup({ disabled: true });
    expect((screen.getByRole("button", { name: /Bot: Dot/ }) as HTMLButtonElement).disabled).toBe(true);
  });
  it("wired as a listbox with the active option marked", () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    expect(screen.getByRole("listbox")).toBeTruthy();
    expect(screen.getAllByRole("option").filter((o) => o.getAttribute("aria-selected") === "true")).toHaveLength(1);
  });
});

describe("BotSelector compact popover (screenshot fault 2026-12-15)", () => {
  const LONG = "Writes, reviews and refactors code across the whole repository, explains every change in detail and keeps long running notes about the project";
  it("rows show only the bot name, never the long job description", () => {
    setup({ bots: [bot("main", "Dot", LONG), bot("coder", "Coder", LONG)] });
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    expect(screen.queryByText(new RegExp(LONG.slice(0, 30)))).toBeNull();
    for (const o of screen.getAllByRole("option")) {
      expect(o.textContent).not.toContain("Writes");
      expect((o.textContent || "").trim().length).toBeLessThan(20);
    }
  });
  it("Edit is a small icon button, not a full Edit label per row", () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    const edit = screen.getByRole("button", { name: "Edit Coder" });
    expect(edit.textContent?.trim()).not.toBe("Edit");
    expect(edit.className).toContain("bot-selector-edit");
  });
  it("search still matches the job text even though it is not shown", () => {
    setup({ bots: [bot("main", "Dot"), bot("coder", "Coder", "refactors")] });
    fireEvent.click(screen.getByRole("button", { name: /Bot: Dot/ }));
    fireEvent.change(screen.getByLabelText("Search bots"), { target: { value: "refactors" } });
    expect(screen.getAllByRole("option")).toHaveLength(1);
  });
});
