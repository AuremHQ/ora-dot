import { useEffect, useMemo, useRef, useState } from "react";

/** One command in the Ctrl/Cmd+K palette (v2 item 1.18).
 *
 * Only real commands are listed — a command that cannot run right
 * now is shown disabled with its reason, never as a fake working
 * entry. Groups keep the list scannable: Chat, Go to, View. */

export interface PaletteCommand {
  id: string;
  label: string;
  hint?: string;
  group: string;
  run: () => void;
  disabled?: boolean;
  disabledReason?: string;
}

interface Props {
  open: boolean;
  commands: PaletteCommand[];
  onClose: () => void;
  /** Optional line under the list — App passes the live global
   * summon hotkey here so users discover Alt+Space. */
  footerNote?: string;
  /** Opened by typing "/" in the composer: Backspace on an empty
   * search then closes the palette, like deleting the "/" would. A
   * Ctrl+K palette ignores Backspace. Esc always closes. */
  closeOnEmptyBackspace?: boolean;
}

export default function CommandPalette({
  open,
  commands,
  onClose,
  footerNote,
  closeOnEmptyBackspace = false,
}: Props) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands;
    return commands.filter(
      (c) =>
        c.label.toLowerCase().includes(q) ||
        c.group.toLowerCase().includes(q),
    );
  }, [commands, query]);

  // A new query resets the selection; a closed palette forgets it.
  useEffect(() => {
    setSelected(0);
  }, [query]);
  useEffect(() => {
    if (open) {
      setQuery("");
      setSelected(0);
      inputRef.current?.focus();
    }
  }, [open ]);

  if (!open) return null;

  const runSelected = () => {
    const cmd = filtered[selected];
    if (!cmd || cmd.disabled) return;
    onClose();
    cmd.run();
  };

  // Group headers, in first-seen order.
  const groups: string[] = [];
  for (const c of filtered) {
    if (!groups.includes(c.group)) groups.push(c.group);
  }
  let flatIndex = -1;

  return (
    <div
      className="palette-backdrop"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="palette"
        role="dialog"
        aria-label="Command palette"
        onClick={(e) => e.stopPropagation()}
      >
        <input
          ref={inputRef}
          className="palette-input"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setSelected((s) => Math.min(s + 1, filtered.length - 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setSelected((s) => Math.max(s - 1, 0));
            } else if (e.key === "Enter") {
              e.preventDefault();
              runSelected();
            } else if (
              e.key === "Backspace" &&
              closeOnEmptyBackspace &&
              query === ""
            ) {
              e.preventDefault();
              onClose();
            } else if (e.key === "Escape") {
              e.preventDefault();
              onClose();
            }
          }}
          placeholder="Type a command or search…"
          aria-label="Search commands"
        />
        <div className="palette-list" role="listbox">
          {filtered.length === 0 && (
            <p className="palette-empty">No matching command.</p>
          )}
          {groups.map((group) => (
            <div key={group}>
              <div className="palette-group">{group}</div>
              {filtered
                .filter((c) => c.group === group)
                .map((c) => {
                  flatIndex += 1;
                  const idx = flatIndex;
                  return (
                    <button
                      key={c.id}
                      type="button"
                      role="option"
                      aria-selected={idx === selected}
                      className={`palette-item${
                        idx === selected ? " selected" : ""
                      }${c.disabled ? " disabled" : ""}`}
                      disabled={c.disabled}
                      title={c.disabled ? c.disabledReason : undefined}
                      onMouseEnter={() => setSelected(idx)}
                      onClick={() => {
                        if (c.disabled) return;
                        onClose();
                        c.run();
                      }}
                    >
                      <span>{c.label}</span>
                      {c.disabled && c.disabledReason ? (
                        <span className="palette-hint">
                          {c.disabledReason}
                        </span>
                      ) : c.hint ? (
                        <span className="palette-hint">{c.hint}</span>
                      ) : null}
                    </button>
                  );
                })}
            </div>
          ))}
        </div>
        <div className="palette-footer">
          ↑↓ to move · Enter to run · Esc to close
          {footerNote ? (
            <>
              <br />
              {footerNote}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
