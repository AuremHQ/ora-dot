import { useEffect, useRef, useState } from "react";
import { TEDDY_STILL_SRC, TEDDY_WALK_SRC } from "./teddyAssets";

// Teji 2026-12-18 01:10 (preview approved): the real healthy bear
// walks slowly with a real gait from left to right in the
// Generating dock. NO line/dots/labels underneath. Never a fake %
// — the bear moves forward on the real stage floor, creeps slowly
// on a long task, and does not reach the end before Done. On Done
// the bear stops at the end (still) and flowers rain down; no
// flowers on fail/cancel.

const FLOORS: Record<string, number> = {
  queued: 4,
  reading: 28,
  generating: 52,
  verifying: 76,
};
export const TEDDY_END = 92;
// Before Done the bear never goes past this — the end is only for real Done.
const CREEP_CAP = 88;
// Real gait speed: Teji 01:28 — even slower, ~1%/second (before
// it was ~2.2%/second, halved). No running/jumping, growth at
// this same slow speed too. Ye mobile speed hai, waisi hi rehti
// hai. Teji 2026-12-18 18:20: desktop par bear slow karo —
// desktop dock chat column jitna wide hai, wahi %/second wahan
// dugne pixel/second lagta tha aur bear bina kuch hue 50% tak
// aa jata tha. Desktop (>=768px, wahi breakpoint jahan mobile
// layout khatm hota hai) par creep 0.4%/second.
export const TEDDY_SPEED_PER_SEC = 1;
export const TEDDY_DESKTOP_SPEED_PER_SEC = 0.4;
export function teddySpeedPerSec(desktop: boolean): number {
  return desktop ? TEDDY_DESKTOP_SPEED_PER_SEC : TEDDY_SPEED_PER_SEC;
}
function isDesktopViewport(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(min-width: 768px)").matches
  );
}
// Teji 01:14: start size as small as the Generating text height
// (bear width 38px ~ 21px tall), about 3x bigger at the end.
// Growth smooth with pos — along with the gait, no jump.
export const TEDDY_START_W = 38;
export const TEDDY_END_W = 114;
export function teddyWidth(pos: number): number {
  const t = Math.min(1, Math.max(0, (pos - 4) / (TEDDY_END - 4)));
  return Math.round(TEDDY_START_W + t * (TEDDY_END_W - TEDDY_START_W));
}
const TICK_MS = 500;

export function stageFloor(stage: string): number {
  return FLOORS[stage] ?? FLOORS.generating;
}

const PETALS = ["🌸", "🌼", "🌺", "✨", "🌸", "🌼"];
// Deterministic positions — no new random on every render.
const PETAL_SPOTS = Array.from({ length: 36 }, (_, i) => ({
  left: (i * 37) % 97,
  delay: ((i * 13) % 10) / 14,
  duration: 1.5 + ((i * 7) % 10) / 7,
  size: 12 + ((i * 11) % 10),
}));

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

export default function TeddyWalk({
  stage,
  done = false,
}: {
  stage: string;
  done?: boolean;
}) {
  const [reduced] = useState(prefersReducedMotion);
  const [pos, setPos] = useState(() =>
    done ? TEDDY_END : stageFloor(stage),
  );
  const posRef = useRef(pos);
  posRef.current = pos;

  // Teji 01:15: no jump even when a stage arrives — position and
  // size both grow slowly, spread over the whole journey. The
  // stage floor is only the destination; the bear reaches it with
  // its real gait and never goes backwards.
  useEffect(() => {
    if (done) {
      setPos(TEDDY_END);
      return;
    }
    if (reduced) setPos(stageFloor(stage));
  }, [stage, done, reduced]);

  useEffect(() => {
    if (done || reduced) return;
    const t = setInterval(() => {
      // Har tick par viewport dekho — resize/rotate par bhi sahi
      // speed mile, bear kabhi peeche nahi jata.
      const step = (teddySpeedPerSec(isDesktopViewport()) * TICK_MS) / 1000;
      setPos((p) => Math.min(CREEP_CAP, p + step));
    }, TICK_MS);
    return () => clearInterval(t);
  }, [done, reduced]);

  const still = done || reduced || stage === "error" || stage === "cancelled";
  return (
    <div className="teddy-walk" aria-hidden="true">
      <img
        className="teddy-walk-bear"
        data-testid="teddy-walk-bear"
        data-pos={pos}
        data-still={still ? "true" : "false"}
        data-size={teddyWidth(pos)}
        src={still ? TEDDY_STILL_SRC : TEDDY_WALK_SRC}
        alt=""
        style={{
          left: `${pos}%`,
          width: teddyWidth(pos),
          // On Done a smooth gait to the end too, not suddenly big.
          transitionDuration: done ? "3.6s, 3.6s" : undefined,
        }}
        draggable={false}
      />
      {done && !reduced && (
        <div className="teddy-shower" data-testid="flower-shower">
          {PETAL_SPOTS.map((s, i) => (
            <span
              key={i}
              className="teddy-petal"
              style={{
                left: `${s.left}%`,
                animationDelay: `${s.delay}s`,
                animationDuration: `${s.duration}s`,
                fontSize: s.size,
              }}
            >
              {PETALS[i % PETALS.length]}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
