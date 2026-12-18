// Camera privacy guardrails (lane C, Teji 2026-12-18 15:18 EST).
// Camera default ON hai, LEKIN sirf tab jab privacy-suite PASS ho.
// Ye suite hi woh shart hai: kill switch, indicator, frames disk 0,
// meeting auto-off, egress 0, camera fail = voice-only.
import { describe, expect, it, vi } from "vitest";
import {
  CAMERA_INDICATOR,
  createFrameGuard,
  createStubSignalSource,
  initialCameraState,
  isPrivacySuitePassed,
  parseKillVoiceCommand,
  reduceCamera,
  resolveInitialMode,
  sanitizeSignal,
  type CameraFailure,
  type CameraState,
  type PrivacySuiteResult,
} from "./cameraGuardrails";
import fixtures from "./cameraPrivacyFixtures.json";

const PASS: PrivacySuiteResult = {
  killSwitch: true,
  visibleIndicator: true,
  framesDiskZero: true,
  meetingAutoOff: true,
  egressZero: true,
  cameraFailVoiceOnly: true,
};

function onState(): CameraState {
  return initialCameraState({
    privacySuite: PASS,
    settingsCameraEnabled: true,
    meetingActive: false,
    cameraAvailable: true,
  });
}

describe("fixture scenarios: default ON sirf privacy-suite pass par", () => {
  for (const s of fixtures.scenarios) {
    it(s.id, () => {
      const r = resolveInitialMode({
        privacySuite:
          s.given.privacySuitePassed === null
            ? null
            : { ...PASS, egressZero: s.given.privacySuitePassed },
        settingsCameraEnabled: s.given.settingsCameraEnabled,
        meetingActive: s.given.meetingActive,
        cameraAvailable: s.given.cameraAvailable,
      });
      expect(r.mode).toBe(s.expectMode);
      expect(r.reason).toBe(s.expectReason);
      expect(r.indicatorVisible).toBe(s.expectIndicatorVisible);
    });
  }

  it("privacy suite: ek bhi check fail/unknown = poora suite fail (fail-closed)", () => {
    expect(isPrivacySuitePassed(PASS)).toBe(true);
    for (const k of Object.keys(PASS) as (keyof PrivacySuiteResult)[]) {
      expect(isPrivacySuitePassed({ ...PASS, [k]: false })).toBe(false);
    }
    expect(isPrivacySuitePassed(null)).toBe(false);
    expect(isPrivacySuitePassed(undefined)).toBe(false);
    expect(isPrivacySuitePassed({} as PrivacySuiteResult)).toBe(false);
  });
});

describe("kill switch: voice / Esc / Settings, teeno camera band karte hain", () => {
  it.each(["voice", "escape", "settings"] as const)(
    "%s kill -> voice-only, tracks stop, dobara khud ON nahi",
    (source) => {
      const { state, effects } = reduceCamera(onState(), {
        type: "kill",
        source,
      });
      expect(state.mode).toBe("voice-only");
      expect(state.reason).toBe(`kill-switch-${source}`);
      expect(state.indicatorVisible).toBe(false);
      expect(state.lockedUntilExplicitEnable).toBe(true);
      expect(effects).toContain("stop-tracks");
      // Meeting khatam / suite pass dobara aane se bhi khud ON nahi hoga.
      const again = reduceCamera(state, { type: "meeting-ended" });
      expect(again.state.mode).toBe("voice-only");
    },
  );

  it("sirf explicit enable hi kill ke baad camera wapas la sakta hai", () => {
    const killed = reduceCamera(onState(), {
      type: "kill",
      source: "escape",
    }).state;
    const back = reduceCamera(killed, {
      type: "explicit-enable",
      privacySuite: PASS,
      settingsCameraEnabled: true,
      meetingActive: false,
      cameraAvailable: true,
    });
    expect(back.state.mode).toBe("camera-on");
    expect(back.effects).toContain("show-indicator");
  });

  it("explicit enable bhi privacy-suite fail par camera ON nahi karta", () => {
    const killed = reduceCamera(onState(), {
      type: "kill",
      source: "voice",
    }).state;
    const back = reduceCamera(killed, {
      type: "explicit-enable",
      privacySuite: { ...PASS, framesDiskZero: false },
      settingsCameraEnabled: true,
      meetingActive: false,
      cameraAvailable: true,
    });
    expect(back.state.mode).toBe("voice-only");
    expect(back.state.reason).toBe("privacy-suite-not-passed");
  });

  it.each(fixtures.killVoiceCommands)("voice kill samjha: %s", (text) => {
    expect(parseKillVoiceCommand(text)).toBe(true);
  });
  it.each(fixtures.notKillVoiceCommands)("voice kill NAHI: %s", (text) => {
    expect(parseKillVoiceCommand(text)).toBe(false);
  });
});

describe("visible indicator: camera live hai to indicator dikhega hi", () => {
  it("indicator spec: starting/on/stopping teeno me visible, hide nahi ho sakta", () => {
    expect(CAMERA_INDICATOR.visibleWhen).toEqual([
      "starting",
      "camera-on",
      "stopping",
    ]);
    expect(CAMERA_INDICATOR.cannotHideWhileOn).toBe(true);
    expect(CAMERA_INDICATOR.label).toBe("Camera on");
    // Colours untouched: spec me koi colour value hi nahi, UI existing
    // tokens use karegi.
    expect(JSON.stringify(CAMERA_INDICATOR)).not.toMatch(/#[0-9a-f]{3,8}/i);
  });

  it("invariant: mode camera-on <=> indicatorVisible, har transition par", () => {
    const states = [
      onState(),
      reduceCamera(onState(), { type: "kill", source: "voice" }).state,
      reduceCamera(onState(), { type: "meeting-started" }).state,
      reduceCamera(onState(), {
        type: "camera-failed",
        failure: "device-busy",
      }).state,
    ];
    for (const s of states) {
      expect(s.indicatorVisible).toBe(s.mode === "camera-on");
    }
  });
});

describe("meeting auto-off", () => {
  it("meeting start -> camera band, voice chalta rahe; end par khud ON nahi", () => {
    const during = reduceCamera(onState(), { type: "meeting-started" });
    expect(during.state.mode).toBe("voice-only");
    expect(during.state.reason).toBe("meeting-active");
    expect(during.effects).toContain("stop-tracks");
    const after = reduceCamera(during.state, { type: "meeting-ended" });
    expect(after.state.mode).toBe("voice-only");
    expect(after.state.lockedUntilExplicitEnable).toBe(true);
  });
});

describe("camera fail -> voice-only, retry loop nahi", () => {
  it.each(fixtures.cameraFailures as CameraFailure[])(
    "%s -> voice-only with reason",
    (failure) => {
      const { state, effects } = reduceCamera(onState(), {
        type: "camera-failed",
        failure,
      });
      expect(state.mode).toBe("voice-only");
      expect(state.reason).toBe(`camera-failed-${failure}`);
      expect(state.indicatorVisible).toBe(false);
      expect(effects).toContain("stop-tracks");
      expect(effects).not.toContain("retry-camera");
    },
  );
});

describe("frames disk 0 + egress 0 drill (stub signals, koi download nahi)", () => {
  it("100 stub frames: disk writes 0, egress bytes 0, sirf signals bahar", () => {
    const signals: unknown[] = [];
    const guard = createFrameGuard((s) => signals.push(s));
    for (let i = 0; i < 100; i++) {
      guard.processFrame({
        // Asli frame jaisa bojh: guard ise rakhega hi nahi.
        pixels: new Uint8Array(640 * 480 * 4),
        signal: { kind: "presence", confidence: 0.9, atMs: i },
      });
    }
    expect(guard.counters()).toEqual({
      framesSeen: 100,
      framesStored: 0,
      diskWrites: 0,
      egressBytes: 0,
      signalsEmitted: 100,
    });
    for (const s of signals) {
      expect(Object.keys(s as object).sort()).toEqual([
        "atMs",
        "confidence",
        "kind",
      ]);
    }
  });

  it("frame/image/base64 wala signal reject hota hai (egress guard)", () => {
    expect(
      sanitizeSignal({ kind: "presence", confidence: 1, atMs: 0 }),
    ).not.toBeNull();
    expect(
      sanitizeSignal({
        kind: "presence",
        confidence: 1,
        atMs: 0,
        frame: "data:image/jpeg;base64,AAAA",
      }),
    ).toBeNull();
    expect(
      sanitizeSignal({ kind: "presence", confidence: 2, atMs: 0 }),
    ).toBeNull();
    expect(sanitizeSignal({ kind: "face-identity", confidence: 1, atMs: 0 })).toBeNull();
    expect(sanitizeSignal(null)).toBeNull();
  });

  it("stub signal source: subscribe/unsubscribe/stop, frame kabhi nahi deta", () => {
    const cb = vi.fn();
    const src = createStubSignalSource([
      { kind: "gesture", confidence: 0.8, atMs: 1 },
      // Ganda signal chup-chaap drop, crash nahi.
      { kind: "presence", confidence: 0.5, atMs: 2, image: "x" } as never,
    ]);
    const unsub = src.subscribe(cb);
    src.emitAll();
    expect(cb).toHaveBeenCalledTimes(1);
    expect(cb.mock.calls[0][0]).toEqual({
      kind: "gesture",
      confidence: 0.8,
      atMs: 1,
    });
    unsub();
    src.stop();
    src.emitAll();
    expect(cb).toHaveBeenCalledTimes(1);
  });
});
