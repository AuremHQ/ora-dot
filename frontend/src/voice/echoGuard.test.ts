/** VOICE V1 ECHO + BARGE-IN (Teji GO 2026-12-18): RED fixture first.
 *
 * Synthetic/fixture numbers ONLY — no real mic was used. G7 real-mic
 * proof is Teji's later step. Barge-in must stay OFF until the
 * 10-minute music/TV soak shows zero false stops (fail-safe). */
import { describe, expect, it } from "vitest";
import {
  BargeInGate,
  EchoGuard,
  runEchoSoak,
  verifyEchoCancellation,
} from "./echoGuard";

function tone(freq: number, seconds: number, amp: number, rate = 16000) {
  const out = new Float32Array(Math.round(seconds * rate));
  for (let i = 0; i < out.length; i += 1) {
    out[i] = amp * Math.sin((2 * Math.PI * freq * i) / rate);
  }
  return out;
}

describe("browser echoCancellation proof (getSettings)", () => {
  it("proven only when the track settings say echoCancellation=true", () => {
    const proof = verifyEchoCancellation({
      getSettings: () => ({ echoCancellation: true, noiseSuppression: true }),
    });
    expect(proof.requested).toBe(true);
    expect(proof.actual).toBe(true);
    expect(proof.proven).toBe(true);
  });

  it("fail-safe: false / missing / throwing settings = not proven", () => {
    expect(
      verifyEchoCancellation({ getSettings: () => ({ echoCancellation: false }) })
        .proven,
    ).toBe(false);
    expect(verifyEchoCancellation({ getSettings: () => ({}) }).proven).toBe(false);
    expect(verifyEchoCancellation({}).proven).toBe(false);
    expect(
      verifyEchoCancellation({
        getSettings: () => {
          throw new Error("nope");
        },
      }).proven,
    ).toBe(false);
  });
});

describe("reference-correlation second stage (no model, no download)", () => {
  it("suppresses mic audio that is Dot's own delayed, quieter voice", () => {
    const guard = new EchoGuard();
    const reference = tone(220, 1, 0.4);
    guard.feedReference(reference);
    // Mic hears the same voice 90 ms later at -14 dB (speaker leak).
    const delay = Math.round(0.09 * 16000);
    const mic = new Float32Array(320);
    for (let i = 0; i < 320; i += 1) {
      mic[i] = (reference[8000 - delay + i] ?? 0) * 0.2;
    }
    const verdict = guard.processFrame(mic, { dotSpeaking: true, atSample: 8000 });
    expect(verdict.correlation).toBeGreaterThan(0.8);
    expect(verdict.isEcho).toBe(true);
    expect(verdict.bargeCandidate).toBe(false);
  });

  it("does not suppress a loud voice that is not in the reference", () => {
    const guard = new EchoGuard();
    guard.feedReference(tone(220, 1, 0.4));
    const mic = tone(520, 0.02, 0.35);
    const verdict = guard.processFrame(mic, { dotSpeaking: true, atSample: 8000 });
    expect(verdict.isEcho).toBe(false);
    expect(verdict.bargeCandidate).toBe(true);
  });

  it("fail-safe: no reference = pass through, never suppress, never barge", () => {
    const guard = new EchoGuard();
    const verdict = guard.processFrame(tone(520, 0.02, 0.35), {
      dotSpeaking: true,
      atSample: 0,
    });
    expect(verdict.isEcho).toBe(false);
    expect(verdict.bargeCandidate).toBe(false);
    expect(verdict.reason).toContain("no reference");
  });
});

describe("barge-in gate: OFF until soak false-stops = 0 (fail-safe)", () => {
  it("is OFF by default and with any failed/short/missing soak", () => {
    expect(new BargeInGate().enabled).toBe(false);
    expect(new BargeInGate(null).enabled).toBe(false);
    expect(
      new BargeInGate({ minutes: 10, falseStops: 1, userBurstsDetected: 1 })
        .enabled,
    ).toBe(false);
    expect(
      new BargeInGate({ minutes: 2, falseStops: 0, userBurstsDetected: 1 })
        .enabled,
    ).toBe(false);
    expect(
      new BargeInGate({ minutes: 10, falseStops: 0, userBurstsDetected: 0 })
        .enabled,
    ).toBe(false);
  });

  it("enables only on a full 10-minute soak, 0 false stops, user heard", () => {
    const gate = new BargeInGate({
      minutes: 10,
      falseStops: 0,
      userBurstsDetected: 1,
    });
    expect(gate.enabled).toBe(true);
  });

  it("OFF gate never stops Dot, even on a loud candidate run", () => {
    const gate = new BargeInGate();
    for (let i = 0; i < 50; i += 1) {
      expect(gate.observe(true)).toBe(false);
    }
  });
});

describe("10-minute music/TV soak fixture (synthetic only)", () => {
  it("zero false stops with music + TV + Dot echo, no user speech", () => {
    const soak = runEchoSoak({ minutes: 10, seed: 42, withUserBurst: false });
    expect(soak.frames).toBe(10 * 60 * 50); // 20 ms frames
    expect(soak.falseStops).toBe(0);
  }, 60000);

  it("positive control: a real user burst over Dot is detected", () => {
    const soak = runEchoSoak({ minutes: 1, seed: 42, withUserBurst: true });
    expect(soak.userBurstsDetected).toBeGreaterThanOrEqual(1);
    expect(soak.falseStops).toBe(0);
  }, 60000);
});
