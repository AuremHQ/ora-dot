// Sidebar v3 chunk 2a: Settings as 7 groups with a search box.
// It only arranges existing panes; each pane renders unchanged
// (colours and styles untouched). General keeps the old Settings pages.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  GROUPS,
  groupOf,
  searchItems,
  type SettingsItem,
} from "../settingsGroups";

export default function SettingsHub({
  initialAnchor,
  navKey,
  render,
}: {
  initialAnchor?: string | null;
  /** Bumps on every navigation request, so asking for the same
   * anchor twice still re-opens it after the user moved away. */
  navKey?: number;
  render: (item: SettingsItem) => ReactNode;
}) {
  const [anchor, setAnchor] = useState<string>(
    initialAnchor ?? GROUPS[0].items[0].anchor,
  );
  const [q, setQ] = useState("");
  const [hi, setHi] = useState(0);
  const mainRef = useRef<HTMLDivElement>(null);
  const hits = useMemo(() => searchItems(q), [q]);

  useEffect(() => {
    if (initialAnchor) setAnchor(initialAnchor);
  }, [initialAnchor, navKey]);

  const group = groupOf(anchor) ?? GROUPS[0];
  const items = group.items;
  const open = (a: string) => {
    setAnchor(a);
    setQ("");
    setHi(0);
    setTimeout(() => mainRef.current?.focus(), 0);
  };

  return (
    <div className="settings-hub" data-testid="settings-hub">
      <div role="search" style={{ marginBottom: 8 }}>
        <input
          role="combobox"
          aria-label="Search settings"
          aria-expanded={hits.length > 0}
          aria-controls="settings-hits"
          aria-activedescendant={hits[hi] ? `hit-${hits[hi].anchor}` : undefined}
          placeholder="Search settings"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setHi(0);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown" && hits.length) {
              e.preventDefault();
              setHi((h) => (h + 1) % hits.length);
            } else if (e.key === "ArrowUp" && hits.length) {
              e.preventDefault();
              setHi((h) => (h - 1 + hits.length) % hits.length);
            } else if (e.key === "Enter" && hits[hi]) {
              e.preventDefault();
              open(hits[hi].anchor);
            } else if (e.key === "Escape") {
              setQ("");
            }
          }}
        />
        {q.trim() && (
          <ul id="settings-hits" role="listbox" aria-label="Search results">
            {hits.length === 0 && <li className="note">Nothing matches "{q.trim()}".</li>}
            {hits.map((h, i) => (
              <li
                key={h.anchor}
                id={`hit-${h.anchor}`}
                role="option"
                aria-selected={i === hi}
                onMouseDown={(e) => {
                  e.preventDefault();
                  open(h.anchor);
                }}
              >
                {h.label}
              </li>
            ))}
          </ul>
        )}
      </div>

      <nav aria-label="Settings groups" className="settings-nav">
        {GROUPS.map((g) => (
          <button
            key={g.id}
            type="button"
            className={g.id === group.id ? "tab active" : "tab"}
            aria-current={g.id === group.id ? "page" : undefined}
            onClick={() => open(g.items[0].anchor)}
          >
            {g.label}
          </button>
        ))}
      </nav>

      {items.length > 1 && (
        <nav aria-label={`${group.label} sections`} className="settings-nav">
          {items.map((i) => (
            <button
              key={i.anchor}
              type="button"
              className={i.anchor === anchor ? "tab active" : "tab"}
              aria-current={i.anchor === anchor ? "true" : undefined}
              onClick={() => open(i.anchor)}
            >
              {i.label}
            </button>
          ))}
        </nav>
      )}

      <div ref={mainRef} tabIndex={-1} id={anchor} data-testid="settings-main">
        {render(items.find((i) => i.anchor === anchor) ?? items[0])}
      </div>
    </div>
  );
}
