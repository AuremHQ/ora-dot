import { useCallback, useEffect, useState } from "react";

/** Compact sidebar state (approved design system, Nov 2026).
 *
 * - Expanded 224px / collapsed 60px icon rail, toggled by the
 *   sidebar button or Ctrl+B (ignored while typing in a field).
 * - The user's choice is remembered in localStorage
 *   ("ora-dot-sidebar-collapsed"); with no stored choice the rail
 *   auto-collapses below 1180px and expands above it. The stored
 *   choice always wins over the auto rule once the user has toggled.
 * - Mobile (<768px) is separate: the sidebar becomes a slide-over
 *   drawer owned by App's sideOpen state, not this hook. The rail
 *   never applies below 768px: the drawer always renders expanded,
 *   even with a persisted collapsed choice, and its collapse toggle
 *   is hidden (see styles.css). */

const STORAGE_KEY = "ora-dot-sidebar-collapsed";
const AUTO_COLLAPSE_WIDTH = 1180;
const MOBILE_WIDTH = 768;

function readPref(): boolean | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === null) return null;
    return raw === "true";
  } catch {
    return null;
  }
}

export function useCompactSidebar() {
  const [pref, setPref] = useState<boolean | null>(readPref);
  const [narrow, setNarrow] = useState<boolean>(
    () => window.innerWidth < AUTO_COLLAPSE_WIDTH,
  );
  const [mobile, setMobile] = useState<boolean>(
    () => window.innerWidth < MOBILE_WIDTH,
  );

  useEffect(() => {
    const onResize = () => {
      setNarrow(window.innerWidth < AUTO_COLLAPSE_WIDTH);
      setMobile(window.innerWidth < MOBILE_WIDTH);
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const collapsed = mobile ? false : (pref ?? narrow);

  const toggle = useCallback(() => {
    setPref((prev) => {
      const next = !(prev ?? narrow);
      try {
        window.localStorage.setItem(STORAGE_KEY, String(next));
      } catch {
        // Storage unavailable (private mode) — the toggle still works
        // for this session.
      }
      return next;
    });
  }, [narrow]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "b") return;
      const t = e.target as HTMLElement | null;
      if (
        t &&
        (t.tagName === "INPUT" ||
          t.tagName === "TEXTAREA" ||
          t.tagName === "SELECT" ||
          t.isContentEditable)
      ) {
        return;
      }
      e.preventDefault();
      toggle();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [toggle]);

  return { collapsed, toggle };
}
