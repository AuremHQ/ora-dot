// Sidebar v3 chunk 1: "Old chats" — the home of the old per-bot
// threads. They open read-only: you can read them, but no new
// message goes into them. It sits at the top of the chat, next to
// the conversation, so nobody has to hunt for it in Settings.

import { useEffect, useState } from "react";
import { api } from "../api/client";

interface OldChat {
  id: string;
  title: string;
  bot_id?: string;
  updated_at?: string;
  message_count?: number;
}

export default function OldChats({
  onOpen,
}: {
  onOpen: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<OldChat[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setRows(null);
    setError("");
    api.conversations
      .list(null, "active", null, true)
      .then((r) => {
        if (alive) setRows(r.conversations as unknown as OldChat[]);
      })
      .catch((e) => {
        if (alive) setError(String(e));
      });
    return () => {
      alive = false;
    };
  }, [open]);

  return (
    <div className="old-chats">
      <button
        type="button"
        className="btn btn-sm"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        Old chats
      </button>
      {open && (
        <div
          className="old-chats-pop"
          role="dialog"
          aria-label="Old chats"
          onKeyDown={(e) => {
            if (e.key === "Escape") setOpen(false);
          }}
        >
          <p className="note">
            Older chats from before bots shared one thread. You can read
            them; new messages go in the main chat.
          </p>
          {error && <p className="note" role="alert">{error}</p>}
          {!error && rows === null && <p className="note">Loading…</p>}
          {rows && rows.length === 0 && (
            <p className="note">No old bot chats.</p>
          )}
          {rows && rows.length > 0 && (
            <ul>
              {rows.map((c) => (
                <li key={c.id}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setOpen(false);
                      onOpen(c.id);
                    }}
                  >
                    {c.title || "Untitled"}
                    {c.bot_id ? ` · ${c.bot_id}` : ""}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
