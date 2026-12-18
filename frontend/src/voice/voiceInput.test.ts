import { describe, expect, it, vi } from "vitest";
import {
  LOUDNESS_TARGETS,
  VOICE_PIPELINE_ORDER,
  VoiceAgc,
  buildMicrophoneConstraints,
  listMicrophones,
  loudnessVerdict,
  measureLevel,
  micWorkletSource,
  openMicrophone,
  processVoiceUtterance,
  resolveMicrophoneSelection,
} from "./voiceInput";

/** Deterministic sine fixture: RMS = amplitude / sqrt(2). */
function sine(amplitude: number, samples: number, rate = 48000): Float32Array {
  const out = new Float32Array(samples);
  for (let i = 0; i < samples; i += 1) {
    out[i] = amplitude * Math.sin((2 * Math.PI * 440 * i) / rate);
  }
  return out;
}

function rmsOfPcm16(pcm: Int16Array): number {
  let sum = 0;
  for (const v of pcm) sum += (v / 32768) ** 2;
  return Math.sqrt(sum / Math.max(1, pcm.length));
}

describe("voice input order contract (VOICE V0)", () => {
  it("stage order is AEC -> denoise stub -> AGC -> normalize -> 16k mono -> VAD -> STT", () => {
    expect([...VOICE_PIPELINE_ORDER]).toEqual([
      "aec",
      "denoise",
      "agc",
      "normalize",
      "resample-16k-mono",
      "vad",
      "stt",
    ]);
  });

  it("loudness targets are explicit numbers, no model download", () => {
    expect(LOUDNESS_TARGETS.targetRmsDbfs).toBe(-20);
    expect(LOUDNESS_TARGETS.peakCeilingDbfs).toBe(-1);
    expect(LOUDNESS_TARGETS.maxGainDb).toBe(24);
    expect(LOUDNESS_TARGETS.silenceFloorDbfs).toBe(-50);
    // Backend energy-VAD floor (local_voice min_rms) the taps must cross.
    expect(LOUDNESS_TARGETS.vadMinRms).toBe(0.005);
  });

  it("capture asks the browser for AEC + noise suppression, not browser AGC", () => {
    const c = buildMicrophoneConstraints("mic-2");
    expect(c.audio).toMatchObject({
      deviceId: { exact: "mic-2" },
      echoCancellation: { ideal: true },
      noiseSuppression: { ideal: true },
      // Our own AGC stage below is measured + capped; browser AGC
      // pumping on top of it would fight the loudness target.
      autoGainControl: { ideal: false },
      channelCount: { ideal: 1 },
    });
    const fallback = buildMicrophoneConstraints("");
    expect(fallback.audio).not.toHaveProperty("deviceId");
  });

  it("weak voice is amplified to the loudness target and crosses the VAD tap", () => {
    // Amplitude 0.01414 -> RMS 0.01 = -40 dBFS: a quiet talker, far
    // below the -20 dBFS target but above the silence floor.
    const weak = sine(0.01414, 48000);
    expect(measureLevel(weak).rmsDbfs).toBeCloseTo(-40, 0);
    const result = processVoiceUtterance([weak], 48000);
    expect(result.taps.map((t) => t.stage)).toEqual([
      ...VOICE_PIPELINE_ORDER,
    ]);
    expect(result.sampleRate).toBe(16000);
    expect(result.pcm16.length).toBe(16000);
    const outRms = rmsOfPcm16(result.pcm16);
    // -20 dBFS target = RMS 0.1, allow AGC ramp-in slack.
    expect(outRms).toBeGreaterThan(0.07);
    expect(outRms).toBeLessThan(0.13);
    expect(result.speechLikely).toBe(true);
    expect(outRms).toBeGreaterThan(LOUDNESS_TARGETS.vadMinRms);
    const stt = result.taps[result.taps.length - 1];
    expect(stt.stage).toBe("stt");
    expect(stt.peakDbfs).toBeLessThanOrEqual(
      LOUDNESS_TARGETS.peakCeilingDbfs + 0.1,
    );
  });

  it("silence is NOT amplified into a false VAD trigger", () => {
    const quiet = sine(0.0007, 48000); // RMS ~0.0005 = -66 dBFS
    const result = processVoiceUtterance([quiet], 48000);
    expect(result.speechLikely).toBe(false);
    expect(rmsOfPcm16(result.pcm16)).toBeLessThan(
      LOUDNESS_TARGETS.vadMinRms,
    );
    const agc = result.taps.find((t) => t.stage === "agc");
    expect(agc?.gainDb ?? 99).toBeLessThanOrEqual(0.5);
  });

  it("loud voice is pulled down and never clips past the ceiling", () => {
    const loud = sine(0.99, 48000); // RMS ~0.7 = -3 dBFS
    const result = processVoiceUtterance([loud], 48000);
    const outRms = rmsOfPcm16(result.pcm16);
    expect(outRms).toBeGreaterThan(0.06);
    expect(outRms).toBeLessThan(0.14);
    let peak = 0;
    for (const v of result.pcm16) peak = Math.max(peak, Math.abs(v) / 32768);
    expect(peak).toBeLessThanOrEqual(0.9);
  });

  it("stereo is mixed to mono and 44.1 kHz becomes true 16 kHz", () => {
    const left = sine(0.01414, 44100, 44100);
    const right = new Float32Array(44100); // voice only on the left
    const result = processVoiceUtterance([left, right], 44100);
    expect(result.pcm16.length).toBe(16000);
    expect(result.speechLikely).toBe(true);
    expect(rmsOfPcm16(result.pcm16)).toBeGreaterThan(0.05);
  });

  it("streaming AGC converges on weak frames and decays on silence", () => {
    const agc = new VoiceAgc();
    const frame = sine(0.01414, 960); // 20 ms at 48 kHz, RMS -40 dBFS
    let last = agc.processFrame(frame);
    for (let i = 0; i < 49; i += 1) last = agc.processFrame(frame);
    expect(last.rmsDbfs).toBeGreaterThan(-23);
    expect(last.rmsDbfs).toBeLessThan(-17);
    expect(last.gainDb).toBeGreaterThan(15);
    expect(last.gainDb).toBeLessThanOrEqual(LOUDNESS_TARGETS.maxGainDb);
    const silent = new Float32Array(960);
    let after = agc.processFrame(silent);
    for (let i = 0; i < 99; i += 1) after = agc.processFrame(silent);
    expect(after.gainDb).toBeLessThan(2);
  });

  it("empty and non-finite input never produces NaN audio", () => {
    const empty = processVoiceUtterance([new Float32Array(0)], 48000);
    expect(empty.pcm16.length).toBe(0);
    expect(empty.speechLikely).toBe(false);
    const dirty = new Float32Array([Number.NaN, Infinity, -Infinity, 0.01]);
    const result = processVoiceUtterance([dirty], 16000);
    for (const v of result.pcm16) expect(Number.isFinite(v)).toBe(true);
  });

  it("live worklet carries the same order + targets as the pure pipeline", () => {
    const src = micWorkletSource();
    const markers = [
      "stage:aec",
      "stage:denoise",
      "stage:agc",
      "stage:normalize",
      "stage:resample-16k-mono",
      "stage:vad",
      "stage:stt",
    ];
    let at = -1;
    for (const marker of markers) {
      const next = src.indexOf(marker);
      expect(next, marker).toBeGreaterThan(at);
      at = next;
    }
    expect(src).toContain(String(LOUDNESS_TARGETS.targetRmsDbfs));
    expect(src).toContain("320"); // 20 ms frame at 16 kHz for STT
  });
});

describe("microphone device management", () => {
  const devices = [
    { deviceId: "mic-1", kind: "audioinput", label: "USB Mic", groupId: "g1" },
    { deviceId: "mic-2", kind: "audioinput", label: "", groupId: "g2" },
    { deviceId: "cam-1", kind: "videoinput", label: "Camera", groupId: "g3" },
    { deviceId: "mic-1", kind: "audioinput", label: "USB Mic", groupId: "g1" },
  ] as MediaDeviceInfo[];

  it("lists only microphones, deduped, with a fallback label", () => {
    const mics = listMicrophones(devices);
    expect(mics.map((m) => m.deviceId)).toEqual(["mic-1", "mic-2"]);
    expect(mics[0].label).toBe("USB Mic");
    expect(mics[1].label).toBe("Microphone 2");
  });

  it("a stored device that disappeared falls back to system default", () => {
    expect(resolveMicrophoneSelection(devices, "mic-2")).toEqual({
      deviceId: "mic-2",
      fellBack: false,
    });
    expect(resolveMicrophoneSelection(devices, "gone")).toEqual({
      deviceId: "",
      fellBack: true,
    });
    expect(resolveMicrophoneSelection(devices, "")).toEqual({
      deviceId: "",
      fellBack: false,
    });
  });

  it("opening a vanished exact device retries once on the default mic", async () => {
    const stream = { id: "default-stream" } as unknown as MediaStream;
    const getUserMedia = vi
      .fn()
      .mockRejectedValueOnce(
        Object.assign(new Error("gone"), { name: "OverconstrainedError" }),
      )
      .mockResolvedValueOnce(stream);
    const opened = await openMicrophone({ getUserMedia }, "mic-gone");
    expect(opened.stream).toBe(stream);
    expect(opened.fellBack).toBe(true);
    expect(getUserMedia).toHaveBeenCalledTimes(2);
    expect(getUserMedia.mock.calls[1][0].audio).not.toHaveProperty(
      "deviceId",
    );
  });

  it("permission denial is not retried or hidden", async () => {
    const denied = Object.assign(new Error("no"), { name: "NotAllowedError" });
    const getUserMedia = vi.fn().mockRejectedValue(denied);
    await expect(openMicrophone({ getUserMedia }, "mic-1")).rejects.toBe(
      denied,
    );
    expect(getUserMedia).toHaveBeenCalledTimes(1);
  });

  it("loudness verdict speaks plain English against the targets", () => {
    expect(loudnessVerdict(-66, -60).level).toBe("silent");
    expect(loudnessVerdict(-40, -34).level).toBe("too-quiet");
    expect(loudnessVerdict(-20, -9).level).toBe("good");
    expect(loudnessVerdict(-6, -2).level).toBe("too-loud");
    expect(loudnessVerdict(-6, -0.1).level).toBe("clipping");
    expect(loudnessVerdict(-40, -34).message).toContain("quiet");
  });
});
