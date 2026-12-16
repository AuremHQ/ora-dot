// Sidebar v3 chunk 1: the bot picker lives in the chat input card.
// Picking a bot only says WHO answers the next message — the chat
// window and thread never change. Popover: search, list, Edit, New.
//
// Compact rows (2026-12-15 screenshot): name only, never the long
// job description (search still matches it); Edit is a small icon.
// Keyboard (Patch 4): ArrowUp/ArrowDown move through the list, Enter
// switches, Esc closes (focus returns to the button), and typing a
// character anywhere in the popover focuses the search box.

import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { Bot } from "../api/client";

interface Props {
  bots: Bot[];
  activeBotId: string;
  disabled?: boolean;
  onSelect: (id: string) => void;
  onEdit: (id: string) => void;
  onNew: () => void;
}

export function botInitial(name: string): string {
  const t = (name || "?").trim();
  return (t[0] || "?").toUpperCase();
}

export default function BotSelector({
  bots,
  activeBotId,
  disabled = false,
  onSelect,
  onEdit,
  onNew,
}: Props) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);
  const listId = useId();
  const active = bots.find((b) => b.id === activeBotId) ?? bots[0];

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return bots;
    return bots.filter(
      (b) =>
        b.name.toLowerCase().includes(q) ||
        b.id.toLowerCase().includes(q) ||
        (b.job || "").toLowerCase().includes(q),
    );
  }, [bots, query]);

  useEffect(() => {
    if (open) {
      setQuery("");
      setIndex(Math.max(0, bots.findIndex((b) => b.id === activeBotId)));
      window.setTimeout(() => searchRef.current?.focus(), 0);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  useEffect(() => {
    setIndex((i) => Math.min(i, Math.max(0, shown.length - 1)));
  }, [shown.length]);

  function close(returnFocus = true) {
    setOpen(false);
    if (returnFocus) btnRef.current?.focus();
  }
  function choose(id: string) {
    onSelect(id);
    close();
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setIndex((i) => Math.min(i + 1, shown.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setIndex((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      const t = e.target as HTMLElement;
      // Enter on Edit / New buttons must press them, not switch.
      if (t.tagName === "BUTTON" && t.dataset.role !== "option") return;
      e.preventDefault();
      const b = shown[index];
      if (b) choose(b.id);
    } else if (
      e.key.length === 1 &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      document.activeElement !== searchRef.current
    ) {
      // Typing from the list jumps to the search box.
      searchRef.current?.focus();
    }
  }

  if (!active) return null;
  return (
    <div className="bot-selector" data-testid="bot-selector">
      <button
        ref={btnRef}
        type="button"
        className="btn btn-sm bot-selector-btn"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`Bot: ${active.name}. Change bot`}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        <span aria-hidden="true" className="bot-avatar">
          {botInitial(active.name)}
        </span>{" "}
        {active.name} ▾
      </button>
      {open && (
        <div
          className="bot-selector-pop"
          role="dialog"
          aria-label="Choose a bot"
          onKeyDown={onKeyDown}
        >
          <input
            ref={searchRef}
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search bots…"
            aria-label="Search bots"
          />
          <ul
            id={listId}
            role="listbox"
            aria-label="Bots"
            aria-activedescendant={
              shown[index] ? `${listId}-${shown[index].id}` : undefined
            }
          >
            {shown.length === 0 && (
              <li className="note" role="presentation">
                No bot matches.
              </li>
            )}
            {shown.map((b, i) => (
              <li key={b.id} role="presentation">
                <button
                  type="button"
                  id={`${listId}-${b.id}`}
                  data-role="option"
                  role="option"
                  aria-selected={i === index}
                  className={`bot-option${i === index ? " selected" : ""}`}
                  onClick={() => choose(b.id)}
                  onMouseEnter={() => setIndex(i)}
                >
                  <span aria-hidden="true" className="bot-avatar">
                    {botInitial(b.name)}
                  </span>{" "}
                  <span className="bot-selector-name">{b.name}</span>
                  {b.id === activeBotId ? " ✓" : ""}
                </button>
                <button
                  type="button"
                  className="bot-selector-edit"
                  aria-label={`Edit ${b.name}`}
                  title={`Edit ${b.name}`}
                  onClick={() => {
                    close(false);
                    onEdit(b.id);
                  }}
                >
                  <span aria-hidden="true">✎</span>
                </button>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              close(false);
              onNew();
            }}
          >
            New bot
          </button>
          <p className="note">Tip: start a message with @name to pick a bot.</p>
        </div>
      )}
    </div>
  );
}
