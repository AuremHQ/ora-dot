import { useCallback, useEffect, useRef, useState } from "react";
import { api, type DotNotification } from "../api/client";

/** In-app toasts (Dot v2 lane H, item 7.8, presentation guide spec 6
 * + spec 22, Week 3, G35) — the delivery that always works, on
 * every OS. The OS (WinRT) toast is the second delivery, and only
 * when Dot is in the background — never the browser Notification
 * API (G35: Dot is a desktop app, not a web page).
 *
 * The guide's rules, as built here:
 * - Toast = low-priority confirm of something just done. Never an
 *   error, never a decision — the backend refuses those kinds, and
 *   approval-waits never render here at all (the card is already on
 *   screen; they are OS-only rows).
 * - Bottom edge, ONE at a time, ONE line. A queue holds the rest.
 * - 4 s auto-dismiss; 10 s when the toast has buttons (the
 *   permission ask). Pause on hover. A "Working…" toast has NO
 *   timer — it stays until the job finishes, and the timer starts
 *   when it mutates to "Done" ("button appears → timer goes").
 * - One toast mutated in place: rows sharing a job_key replace the
 *   toast in its slot instead of stacking a second one.
 * - Batch = one summary, not three: several new rows in one poll
 *   become a single "N things finished" toast.
 * - Quiet hours: held rows stay hidden until they end.
 * - Permission ask (spec 22): after the FIRST long job finishes,
 *   one ask toast — "Dot can notify you when a job finishes.
 *   [Allow] [Not now]" — never at launch, never twice. Allow turns
 *   on OS toasts; Not now records "denied" (re-allowable in
 *   Settings). The ask is the guide's one sanctioned decision in a
 *   toast; every product decision still stays out of toasts.
 * - OS toast trigger: on each poll, an unread OS-eligible row fires
 *   the WinRT toast ONLY when this tab is hidden (document.hidden)
 *   and the permission is "allowed". The backend re-checks
 *   permission, quiet hours and eligibility before firing.
 *
 * Plain replies only: no footer, no export, no source banner — just
 * the one line and the dismiss button. */
type ToastItem = {
  key: string;
  ids: number[];
  title: string;
  body: string;
  jobKey: string;
  jobState: string;
  isAsk: boolean;
  isSummary: boolean;
};

const POLL_MS = 15000;
const DISMISS_MS = 4000;
const ASK_DISMISS_MS = 10000;

function itemFor(n: DotNotification): ToastItem {
  return {
    key: `n${n.id}`,
    ids: [n.id],
    title: n.title,
    body: n.body,
    jobKey: n.job_key,
    jobState: n.job_state,
    isAsk: false,
    isSummary: false,
  };
}

export default function ToastCenter() {
  const [queue, setQueue] = useState<ToastItem[]>([]);
  const seenRef = useRef<Set<number>>(new Set());
  const osFiredRef = useRef<Set<number>>(new Set());
  const askMarkedRef = useRef(false);
  const timerRef = useRef<number | null>(null);
  const deadlineRef = useRef(0);
  const remainingRef = useRef(0);

  const current = queue[0] ?? null;
  const queueRef = useRef<ToastItem[]>([]);
  queueRef.current = queue;

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const dismissCurrent = useCallback(async () => {
    const first = queueRef.current[0];
    if (!first) return;
    if (!first.isAsk) {
      const ids = first.ids;
      void Promise.all(
        ids.map((id) =>
          api.notifications.markRead(id).catch(() => {
            /* already hidden locally; the row stays unread */
          }),
        ),
      );
    }
    setQueue((prev) => prev.slice(1));
  }, []);

  const startTimer = useCallback(
    (ms: number) => {
      clearTimer();
      if (ms === Infinity) return; // a Working toast has no timer
      remainingRef.current = ms;
      deadlineRef.current = Date.now() + ms;
      timerRef.current = window.setTimeout(() => void dismissCurrent(), ms);
    },
    [clearTimer, dismissCurrent],
  );

  // Timer follows the current toast: 4 s, 10 s for the ask (it has
  // buttons), none while a job is still Working. A mutation
  // restarts the timer from the new state.
  useEffect(() => {
    if (!current) {
      clearTimer();
      return;
    }
    if (current.jobState === "working") {
      clearTimer();
      return;
    }
    startTimer(current.isAsk ? ASK_DISMISS_MS : DISMISS_MS);
    return clearTimer;
  }, [current, clearTimer, startTimer]);

  useEffect(() => () => clearTimer(), [clearTimer]);

  function pauseTimer() {
    if (timerRef.current === null) return;
    remainingRef.current = Math.max(
      0,
      deadlineRef.current - Date.now(),
    );
    clearTimer();
  }

  function resumeTimer() {
    if (!current || current.jobState === "working") return;
    if (remainingRef.current <= 0) {
      void dismissCurrent();
      return;
    }
    deadlineRef.current = Date.now() + remainingRef.current;
    timerRef.current = window.setTimeout(
      () => void dismissCurrent(),
      remainingRef.current,
    );
  }

  const poll = useCallback(async () => {
    let r: Awaited<ReturnType<typeof api.notifications.list>>;
    try {
      r = await api.notifications.list(true);
    } catch {
      // A failed poll is silent: toasts are a courtesy, and a red
      // error box for the toast system itself would be noise.
      return;
    }
    // Approval-waits are OS-only rows — never an in-app toast.
    // Held rows stay hidden while quiet hours are active.
    const visible = r.notifications.filter(
      (n) =>
        n.kind !== "approval" &&
        !(r.quiet_hours_active && n.delivered_via === "held"),
    );
    const visibleIds = new Set(visible.map((n) => n.id));

    // OS toast (WinRT, G35): only when this tab is hidden — Dot in
    // the background — and the permission is allowed. The backend
    // re-checks permission, quiet hours and eligibility.
    if (document.hidden && r.settings.permission === "allowed") {
      for (const n of visible) {
        if (n.os_eligible && !osFiredRef.current.has(n.id)) {
          osFiredRef.current.add(n.id);
          void api.notifications.osNotify(n.id).catch(() => {
            /* a failed OS toast leaves the in-app toast as delivery */
          });
        }
      }
    }

    setQueue((prev) => {
      // Reconcile: drop toasts whose rows are no longer unread (a
      // retracted "Working…" toast, or one read elsewhere).
      let next = prev.filter(
        (item) =>
          item.isAsk ||
          item.ids.some((id) => visibleIds.has(id)),
      );
      // New rows: ones this tab has never seen.
      const fresh = visible.filter((n) => !seenRef.current.has(n.id));
      for (const n of visible) seenRef.current.add(n.id);
      // Nothing new and nothing dropped: keep the same queue so the
      // dismiss timer is not restarted by the poll.
      if (fresh.length === 0 && next.length === prev.length) return prev;
      if (fresh.length === 0) return next;

      // Mutation in place: a row sharing a job_key with a queued
      // toast replaces it in its slot (same toast, new text).
      const created: ToastItem[] = [];
      for (const n of fresh) {
        if (n.job_key) {
          const at = next.findIndex(
            (item) => item.jobKey === n.job_key && !item.isSummary,
          );
          if (at >= 0) {
            const old = next[at];
            next = [
              ...next.slice(0, at),
              {
                ...old,
                title: n.title,
                body: n.body,
                jobState: n.job_state,
                ids: Array.from(new Set([...old.ids, n.id])),
              },
              ...next.slice(at + 1),
            ];
            continue;
          }
        }
        created.push(itemFor(n));
      }
      // Batch: several new toasts in one poll become ONE summary.
      if (created.length > 1) {
        const summary: ToastItem = {
          key: `summary-${created[0].ids[0]}`,
          ids: created.flatMap((c) => c.ids),
          title: `${created.length} things finished`,
          body: created.map((c) => c.title).join(" · "),
          jobKey: "",
          jobState: "done",
          isAsk: false,
          isSummary: true,
        };
        next = [...next, summary];
      } else {
        next = [...next, ...created];
      }

      // Permission ask (spec 22): after the first long job, once.
      // The ask follows the job's toast in the queue; the backend
      // flag makes sure it is never shown twice.
      const longDone = fresh.some((n) => n.long_task);
      if (
        longDone &&
        r.settings.permission_ask_due &&
        !askMarkedRef.current &&
        !next.some((item) => item.isAsk)
      ) {
        askMarkedRef.current = true;
        void api.notifications.permissionAsked().catch(() => {
          /* the ask still shows; the flag just retries next poll */
          askMarkedRef.current = false;
        });
        next = [
          ...next,
          {
            key: "permission-ask",
            ids: [],
            title: "Dot can notify you when a job finishes.",
            body: "",
            jobKey: "",
            jobState: "done",
            isAsk: true,
            isSummary: false,
          },
        ];
      }
      return next;
    });
  }, []);

  useEffect(() => {
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [poll]);

  async function answerAsk(allow: boolean) {
    try {
      await api.notifications.setPermission(
        allow ? "allowed" : "denied",
      );
    } catch {
      // The answer is still honoured locally — the toast goes away
      // either way; Settings shows the stored value.
    }
    setQueue((prev) => prev.filter((item) => !item.isAsk));
  }

  if (!current) return null;

  return (
    <div
      className="toast-stack"
      role="status"
      aria-live="polite"
      onMouseEnter={pauseTimer}
      onMouseLeave={resumeTimer}
    >
      <div className="toast" key={current.key}>
        <div className="toast-body" title={current.body || current.title}>
          <span className="toast-line">
            <b>{current.title}</b>
            {current.body && <span> — {current.body}</span>}
          </span>
        </div>
        {current.isAsk ? (
          <span className="toast-actions">
            <button type="button" onClick={() => void answerAsk(true)}>
              Allow
            </button>
            <button type="button" onClick={() => void answerAsk(false)}>
              Not now
            </button>
          </span>
        ) : (
          <button
            type="button"
            className="toast-dismiss"
            aria-label="Dismiss notification"
            onClick={() => void dismissCurrent()}
          >
            ×
          </button>
        )}
      </div>
    </div>
  );
}
