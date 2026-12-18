// Bot roster tests (Phase 1 — multi-bot).
//
// The roster is pure UI over callbacks: selecting, creating,
// editing and deleting are all asserted through the props the
// parent passes in. The server behaviour (validation, moving chats
// on delete) is covered by tests/test_bots.py.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import BotRoster from "./BotRoster";
import type { Bot, ModelInfo, Skill } from "../api/client";

// No global setup file unmounts between tests — each render in this
// file must clean up after itself, or later tests see earlier rows.
afterEach(() => cleanup());

const BOTS: Bot[] = [
  {
    id: "main",
    name: "Dot",
    job: "General assistant",
    instructions: "",
    model: "",
    voice: "",
    skills: [],
    custom_skills: [],
    created_at: "2026-12-10T00:00:00Z",
    updated_at: "2026-12-10T00:00:00Z",
  },
  {
    id: "coder",
    name: "Coder",
    job: "Code: write it, fix it, review it.",
    instructions: "You are the coding bot.",
    model: "qwen3:8b",
    voice: "en_GB-alan-medium",
    skills: ["code-write", "general-assistant"],
    custom_skills: [],
    created_at: "2026-12-10T00:00:00Z",
    updated_at: "2026-12-10T00:00:00Z",
  },
  {
    id: "researcher",
    name: "Researcher",
    job: "Public web research.",
    instructions: "",
    model: "",
    voice: "",
    skills: [],
    custom_skills: [],
    created_at: "2026-12-10T00:00:00Z",
    updated_at: "2026-12-10T00:00:00Z",
  },
];

const MODELS: ModelInfo[] = [
  { name: "qwen3:8b", capabilities: ["completion"] },
  { name: "nomic-embed-text", capabilities: ["embedding"] },
];

const SKILLS: Skill[] = [
  { name: "code-write", description: "Write code.", tools: [] },
  { name: "general-assistant", description: "General chat.", tools: [] },
];

function renderRoster(props: Partial<Parameters<typeof BotRoster>[0]> = {}) {
  const handlers = {
    onSelect: vi.fn(),
    onCreate: vi.fn().mockResolvedValue({ ok: true }),
    onUpdate: vi.fn().mockResolvedValue({ ok: true }),
    onRemove: vi.fn().mockResolvedValue({ ok: true }),
  };
  render(
    <BotRoster
      bots={BOTS}
      activeBotId="coder"
      collapsed={false}
      models={MODELS}
      defaultModel="qwen3:8b"
      skills={SKILLS}
      {...handlers}
      {...props}
    />,
  );
  return handlers;
}

describe("BotRoster", () => {
  it("lists the bots and marks the active one", () => {
    renderRoster();
    expect(screen.getByText("Coder")).toBeTruthy();
    expect(screen.getByText("Researcher")).toBeTruthy();
    expect(screen.getByText("Code: write it, fix it, review it.")).toBeTruthy();
    // The active row is the one with aria-current.
    const active = screen.getByLabelText("Chat with Coder");
    expect(active.getAttribute("aria-current")).toBe("page");
    // The main bot and Researcher both run the default model.
    expect(screen.getAllByText("Default")).toHaveLength(2);
  });

  it("selects a bot when its row is clicked", () => {
    const { onSelect } = renderRoster();
    fireEvent.click(screen.getByLabelText("Chat with Researcher"));
    expect(onSelect).toHaveBeenCalledWith("researcher");
  });

  it("opens the editor prefilled and saves the edit", () => {
    const { onUpdate } = renderRoster();
    fireEvent.click(screen.getByLabelText("Edit Coder"));
    const name = screen.getByLabelText("Name") as HTMLInputElement;
    expect(name.value).toBe("Coder");
    fireEvent.change(name, { target: { value: "Coder 2" } });
    fireEvent.click(screen.getByText("Save"));
    expect(onUpdate).toHaveBeenCalledWith(
      "coder",
      expect.objectContaining({ name: "Coder 2" }),
    );
  });

  it("creates a new bot from the + New bot form", () => {
    const { onCreate } = renderRoster();
    fireEvent.click(screen.getByText("+ New bot"));
    const name = screen.getByPlaceholderText("Coder") as HTMLInputElement;
    fireEvent.change(name, { target: { value: "Helper" } });
    fireEvent.click(screen.getByText("Create bot"));
    expect(onCreate).toHaveBeenCalledWith(
      expect.objectContaining({ name: "Helper" }),
    );
  });

  it("never lists an embedding-only model in the picker", () => {
    renderRoster();
    fireEvent.click(screen.getByText("+ New bot"));
    const select = screen.getByLabelText(
      /Model/,
    ) as HTMLSelectElement;
    const options = Array.from(select.options).map((o) => o.value);
    expect(options).toContain("qwen3:8b");
    expect(options).not.toContain("nomic-embed-text");
  });

  it("needs two clicks to delete a bot, and never offers delete for Dot", () => {
    const { onRemove } = renderRoster();
    fireEvent.click(screen.getByLabelText("Edit Researcher"));
    fireEvent.click(screen.getByText("Delete"));
    expect(onRemove).not.toHaveBeenCalled();
    expect(screen.getByText("Really delete?")).toBeTruthy();
    fireEvent.click(screen.getByText("Really delete?"));
    expect(onRemove).toHaveBeenCalledWith("researcher");
    // The main bot has no delete button at all.
    fireEvent.click(screen.getByLabelText("Edit Dot"));
    expect(screen.queryByText("Delete")).toBeNull();
  });

  it("collapsed renders only the initial tiles", () => {
    renderRoster({ collapsed: true });
    expect(screen.queryByText("Coder")).toBeNull();
    expect(screen.getByLabelText("Coder")).toBeTruthy();
    expect(screen.getByLabelText("Researcher")).toBeTruthy();
  });

  it("shows the bot voice and offers downloaded Piper voices (Phase 6)", () => {
    renderRoster({ voices: ["en_GB-alan-medium", "en_US-lessac-medium"] });
    // Coder's own voice is visible in the roster row.
    expect(screen.getByText("en_GB-alan-medium")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Edit Coder"));
    const select = screen.getByLabelText(
      /Voice/,
    ) as HTMLSelectElement;
    expect(select.value).toBe("en_GB-alan-medium");
    const options = Array.from(select.options).map((o) => o.value);
    expect(options).toContain("");
    expect(options).toContain("en_US-lessac-medium");
  });

  it("playbook import previews first and applies only on Apply (Phase 6)", async () => {
    const onPlaybookPreview = vi.fn().mockResolvedValue({
      ok: true,
      plan_hash: "abc123",
      plan: {
        bots: [{ name: "Narrator", action: "create" }],
        skills: [],
        automations: [{ name: "Brief", action: "create" }],
        warnings: ["Imported automations land DISABLED."],
      },
    });
    const onPlaybookApply = vi.fn().mockResolvedValue({
      ok: true,
      created: { bots: ["Narrator"], automations: ["Brief"] },
      conflicts: [],
      webhook_secrets: [],
    });
    renderRoster({
      onPlaybookExport: vi.fn().mockResolvedValue({ ok: true }),
      onPlaybookPreview,
      onPlaybookApply,
    });
    const input = screen.getByLabelText("Playbook file");
    const file = new File(["# Dot playbook"], "dot-playbook.md", {
      type: "text/markdown",
    });
    fireEvent.change(input, { target: { files: [file] } });
    expect(await screen.findByText(/Import preview/)).toBeTruthy();
    expect(onPlaybookApply).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Apply import"));
    expect(onPlaybookApply).toHaveBeenCalledWith(
      "# Dot playbook",
      "abc123",
    );
    expect(await screen.findByText(/Imported:/)).toBeTruthy();
  });

  it("adds a skill file to this bot only in the editor (Dec 16)", async () => {
    const { onCreate } = renderRoster();
    fireEvent.click(screen.getByText("+ New bot"));
    const name = screen.getByPlaceholderText("Coder") as HTMLInputElement;
    fireEvent.change(name, { target: { value: "Refiner" } });
    expect(screen.getByText("+ Add skill / plugin file")).toBeTruthy();
    const input = screen.getByLabelText(
      "Skill or plugin file for this bot",
    );
    const file = new File(
      ["# PROOFCHAIN\nGive proof for every claim."],
      "PROOFCHAIN.md",
      { type: "text/markdown" },
    );
    fireEvent.change(input, { target: { files: [file] } });
    expect(await screen.findByText(/proofchain \(PROOFCHAIN\.md\)/))
      .toBeTruthy();
    fireEvent.click(screen.getByText("Create bot"));
    expect(onCreate).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "Refiner",
        custom_skills: [
          expect.objectContaining({
            name: "proofchain",
            filename: "PROOFCHAIN.md",
          }),
        ],
      }),
    );
  });
});
