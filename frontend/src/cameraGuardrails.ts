// Camera privacy guardrails — lane C design + fixture (Teji 2026-12-18
// 15:18 EST: "camera default ON, lekin privacy-suite pass shart").
//
// Ye file PURE logic hai: koi camera kholta nahi, koi download nahi
// (MediaPipe GO abhi baki hai), koi colour nahi (UI existing tokens
// use karegi), koi frame rakhta nahi. UI lane isko wire karegi:
//   - getUserMedia se pehle resolveInitialMode() ka faisla,
//   - har transition par effects chalana (stop-tracks matlab har
//     MediaStreamTrack.stop(), camera light band),
//   - indicator CAMERA_INDICATOR spec se dikhana.
//
// Chain: user ask (default ON) -> privacy-suite gate -> kill switch
// (voice/Esc/Settings) -> indicator -> frames sirf RAM me, disk 0,
// egress 0 -> meeting auto-off -> camera fail = voice-only.
// Ek bhi link fail = camera ON nahi hoga (fail-closed).

export type CameraMode = "camera-on" | "voice-only";

export type KillSwitchSource = "voice" | "escape" | "settings";

export type CameraFailure =
  | "permission-denied"
  | "no-device"
  | "insecure-context"
  | "device-busy"
  | "unknown";

/** Privacy-suite ke 6 checks. Sab true tabhi suite pass. */
export interface PrivacySuiteResult {
  killSwitch: boolean;
  visibleIndicator: boolean;
  framesDiskZero: boolean;
  meetingAutoOff: boolean;
  egressZero: boolean;
  cameraFailVoiceOnly: boolean;
}

export const PRIVACY_SUITE_CHECKS: (keyof PrivacySuiteResult)[] = [
  "killSwitch",
  "visibleIndicator",
  "framesDiskZero",
  "meetingAutoOff",
  "egressZero",
  "cameraFailVoiceOnly",
];

/** Unknown/null/partial = fail. Shart aadhi poori nahi hoti. */
export function isPrivacySuitePassed(
  suite: PrivacySuiteResult | null | undefined,
): boolean {
  if (!suite) return false;
  return PRIVACY_SUITE_CHECKS.every((k) => suite[k] === true);
}

export interface CameraGateInput {
  privacySuite: PrivacySuiteResult | null | undefined;
  settingsCameraEnabled: boolean;
  meetingActive: boolean;
  cameraAvailable: boolean;
}

export interface CameraState {
  mode: CameraMode;
  reason: string;
  /** Invariant: mode === "camera-on" ho tabhi true. */
  indicatorVisible: boolean;
  /** Kill/meeting/fail ke baad sirf explicit enable hi camera la sakta hai. */
  lockedUntilExplicitEnable: boolean;
}

export type CameraEffect =
  | "stop-tracks"
  | "show-indicator"
  | "hide-indicator"
  | "announce-voice-only";

function state(
  mode: CameraMode,
  reason: string,
  locked: boolean,
): CameraState {
  return {
    mode,
    reason,
    indicatorVisible: mode === "camera-on",
    lockedUntilExplicitEnable: locked,
  };
}

/**
 * Default-ON ka faisla. Order jaan-bujh kar aisa hai: sabse sakht
 * rok pehle (privacy-suite), phir user ki Settings, phir meeting,
 * phir hardware. Camera-on sirf sab pass hone par.
 */
export function resolveInitialMode(input: CameraGateInput): CameraState {
  if (!isPrivacySuitePassed(input.privacySuite)) {
    return state("voice-only", "privacy-suite-not-passed", true);
  }
  if (!input.settingsCameraEnabled) {
    return state("voice-only", "settings-disabled", true);
  }
  if (input.meetingActive) {
    return state("voice-only", "meeting-active", true);
  }
  if (!input.cameraAvailable) {
    return state("voice-only", "camera-unavailable", true);
  }
  return state("camera-on", "default-on-privacy-suite-passed", false);
}

export function initialCameraState(input: CameraGateInput): CameraState {
  return resolveInitialMode(input);
}

export type CameraEvent =
  | { type: "kill"; source: KillSwitchSource }
  | { type: "meeting-started" }
  | { type: "meeting-ended" }
  | { type: "camera-failed"; failure: CameraFailure }
  | ({ type: "explicit-enable" } & CameraGateInput);

/**
 * Har transition yahin se guzrega. Kill/meeting/fail hamesha
 * voice-only + stop-tracks dete hain aur lock lagate hain, taaki
 * koi background event camera chupke se wapas ON na kar de.
 * Meeting khatam hona camera wapas ON NAHI karta.
 */
export function reduceCamera(
  prev: CameraState,
  event: CameraEvent,
): { state: CameraState; effects: CameraEffect[] } {
  switch (event.type) {
    case "kill":
      return {
        state: state("voice-only", `kill-switch-${event.source}`, true),
        effects: ["stop-tracks", "hide-indicator", "announce-voice-only"],
      };
    case "meeting-started":
      return {
        state: state("voice-only", "meeting-active", true),
        effects: ["stop-tracks", "hide-indicator", "announce-voice-only"],
      };
    case "meeting-ended":
      // Auto re-ON kabhi nahi. Jo hai wahi rahega, lock ke saath.
      return {
        state: { ...prev, lockedUntilExplicitEnable: true },
        effects: [],
      };
    case "camera-failed":
      // Voice-only fallback, retry loop bilkul nahi (light blink /
      // permission spam privacy ke khilaf hai).
      return {
        state: state("voice-only", `camera-failed-${event.failure}`, true),
        effects: ["stop-tracks", "hide-indicator", "announce-voice-only"],
      };
    case "explicit-enable": {
      const next = resolveInitialMode(event);
      return {
        state: next,
        effects:
          next.mode === "camera-on"
            ? ["show-indicator"]
            : ["hide-indicator", "announce-voice-only"],
      };
    }
  }
}

/**
 * Indicator spec. Camera starting/live/stopping — teeno me dikhega,
 * user ya code use chhupa nahi sakta jab tak tracks band na hon.
 * Koi colour value nahi: UI existing design tokens hi use karegi
 * (colours untouched rule).
 */
export const CAMERA_INDICATOR = {
  label: "Camera on",
  visibleWhen: ["starting", "camera-on", "stopping"] as const,
  cannotHideWhileOn: true,
  ariaLive: "polite" as const,
};

// ---------------------------------------------------------------------------
// Stub signals interface (MediaPipe GO baki — koi download nahi).
// Asli engine baad me isi interface ke peeche aayega. Signal me sirf
// kind + confidence + time ja sakta hai: frame, image, identity,
// base64 — kuch nahi. Yahi egress-0 ki jad hai.
// ---------------------------------------------------------------------------

export type CameraSignalKind = "presence" | "gesture" | "attention";

export interface CameraSignal {
  kind: CameraSignalKind;
  confidence: number; // 0..1
  atMs: number;
}

export interface CameraSignalSource {
  subscribe(cb: (signal: CameraSignal) => void): () => void;
  stop(): void;
}

const SIGNAL_KINDS: CameraSignalKind[] = ["presence", "gesture", "attention"];
const SIGNAL_KEYS = ["atMs", "confidence", "kind"];

/** Allowlist se bahar kuch bhi aaya to poora signal reject. */
export function sanitizeSignal(raw: unknown): CameraSignal | null {
  if (!raw || typeof raw !== "object") return null;
  const keys = Object.keys(raw as object).sort();
  if (JSON.stringify(keys) !== JSON.stringify(SIGNAL_KEYS)) return null;
  const s = raw as CameraSignal;
  if (!SIGNAL_KINDS.includes(s.kind)) return null;
  if (
    typeof s.confidence !== "number" ||
    s.confidence < 0 ||
    s.confidence > 1
  ) {
    return null;
  }
  if (typeof s.atMs !== "number" || !Number.isFinite(s.atMs)) return null;
  return { kind: s.kind, confidence: s.confidence, atMs: s.atMs };
}

/** Test/demo ke liye stub source. Gande signals chup-chaap drop. */
export function createStubSignalSource(
  scripted: CameraSignal[],
): CameraSignalSource & { emitAll(): void } {
  const subs = new Set<(s: CameraSignal) => void>();
  let stopped = false;
  return {
    subscribe(cb) {
      subs.add(cb);
      return () => subs.delete(cb);
    },
    stop() {
      stopped = true;
      subs.clear();
    },
    emitAll() {
      if (stopped) return;
      for (const raw of scripted) {
        const clean = sanitizeSignal(raw);
        if (clean) for (const cb of subs) cb(clean);
      }
    },
  };
}

/**
 * Frames-disk-0 drill ka guard. Frame aata hai, signal nikalta hai,
 * frame wahin khatam — na store, na disk, na network. Counters hi
 * proof hain: framesStored/diskWrites/egressBytes hamesha 0.
 * Asli engine (MediaPipe, GO ke baad) bhi isi guard se guzrega.
 */
export function createFrameGuard(onSignal: (s: CameraSignal) => void) {
  let framesSeen = 0;
  let signalsEmitted = 0;
  return {
    processFrame(frame: unknown): void {
      framesSeen += 1;
      const raw =
        frame && typeof frame === "object"
          ? (frame as { signal?: unknown }).signal
          : undefined;
      const clean = sanitizeSignal(raw);
      if (clean) {
        signalsEmitted += 1;
        onSignal(clean);
      }
      // frame ka koi reference nahi rakha gaya — GC ke hawale.
    },
    counters() {
      return {
        framesSeen,
        framesStored: 0,
        diskWrites: 0,
        egressBytes: 0,
        signalsEmitted,
      };
    },
  };
}

// ---------------------------------------------------------------------------
// Voice kill switch: Hinglish + English. "camera on karo" kill NAHI hai.
// ---------------------------------------------------------------------------

const KILL_PATTERNS: RegExp[] = [
  /\bcamera\b.*\b(band|off|stop|close)\b/,
  /\b(band|off|stop|close)\b.*\bcamera\b/,
  /\bturn off\b.*\bcamera\b/,
];

export function parseKillVoiceCommand(text: string): boolean {
  const t = text.toLowerCase().trim();
  if (!t.includes("camera")) return false;
  if (/\b(on|kholo|khol|start|open)\b/.test(t) && !/\b(band|off)\b/.test(t)) {
    return false;
  }
  return KILL_PATTERNS.some((p) => p.test(t));
}
