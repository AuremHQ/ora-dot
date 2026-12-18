import { useEffect, useRef, useState } from "react";
import { TEDDY_STILL_SRC, TEDDY_WALK_SRC } from "./teddyAssets";

// Teji 2026-12-18 01:10 (preview approved): asal healthy bear
// Generating dock me dheere-dheere asal chal se left se right
// jata hai. Neeche line/dots/labels NAHI. Nakli % kabhi nahi —
// bear asal stage ke floor par aage badhta hai, lambi task me
// dheere creep karta hai, aur Done se pehle end par nahi
// pahunchta. Done par bear end par rukta hai (still) aur phool
// barste hain; fail/cancel par phool nahi.

const FLOORS: Record<string, number> = {
  queued: 4,
  reading: 28,
  generating: 52,
  verifying: 76,
};
export const TEDDY_END = 92;
// Done se pehle bear isse aage kabhi nahi — end sirf asal Done ka.
const CREEP_CAP = 88;
// Asal chal ki speed: ~2.2%/second. Bhagna/jump nahi, pairon ki
// animation se match (preview me Teji ne yahi approve kiya).
const CREEP_PER_TICK = 1.1;
const TICK_MS = 500;

export function stageFloor(stage: string): number {
  return FLOORS[stage] ?? FLOORS.generating;
}

const PETALS = ["🌸", "🌼", "🌺", "✨", "🌸", "🌼"];
// Deterministic positions — har render par naye random nahi.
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

  // Stage aaya to floor aage — bear peeche kabhi nahi jata.
  useEffect(() => {
    if (done) {
      setPos(TEDDY_END);
      return;
    }
    const floor = stageFloor(stage);
    if (posRef.current < floor) setPos(floor);
  }, [stage, done]);

  // Lambi task: dheere creep, cap tak. Atka hua nahi lagta,
  // aur end ka jhootha vaada bhi nahi karta.
  useEffect(() => {
    if (done || reduced) return;
    const t = setInterval(() => {
      setPos((p) => Math.min(CREEP_CAP, p + CREEP_PER_TICK));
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
        src={still ? TEDDY_STILL_SRC : TEDDY_WALK_SRC}
        alt=""
        style={{ left: `${pos}%` }}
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
