/** VOICE V1 ECHO + BARGE-IN (Teji GO 2026-12-18, pack v1.2).
 *
 * Reference AEC design, built WITHOUT any download or new model:
 *
 * Stage 1 — browser AEC, explicit + proven. Capture already asks
 * for echoCancellation (voiceInput.buildMicrophoneConstraints);
 * verifyEchoCancellation() reads the track back with getSettings()
 * so the UI can say honestly whether the browser really applied
 * it. "Asked" is never reported as "on".
 *
 * Stage 2 — reference correlation (pure DSP, no model). Dot knows
 * exactly what it is about to say: every TTS frame played is also
 * fed here as the reference signal. Each mic frame is correlated
 * against the recent reference over a lag window (speaker -> room
 * -> mic delay). A frame that matches Dot's own voice is echo and
 * is suppressed before it can look like a user interrupt. A loud
 * frame that does NOT match the reference is a barge-in candidate.
 *
 * Barge-in fail-safe: the gate is OFF by default and can only turn
 * on with a soak result of >= 10 minutes, 0 false stops, and the
 * user burst actually detected. Missing/failed/short soak = OFF.
 * While OFF, Dot never stops itself; the user can always tap Stop.
 * The soak fixture below is synthetic (music + TV + echo leak);
 * it proves the logic, not a real room. Real-mic proof is G7.
 *
 * Needs Teji GO before any download (NOT done here): a true
 * WebRTC AEC3 / RNNoise-style model would replace stage 2's
 * correlation with adaptive filtering + residual suppression.
 */

export const ECHO_GUARD = {
  sampleRate: 16000,
  frameSamples: 320, // 20 ms
  /** Lag search window: speaker-to-mic delay we can recognise. */
  maxLagMs: 250,
  /** Correlation at/above this = the frame is Dot's own voice. */
  echoCorrelation: 0.65,
  /** Near-field level a barge candidate must reach (dBFS RMS).
   * Room music/TV and echo leak sit below this in the fixture;
   * a person speaking to Dot sits above it. Synthetic margin —
   * G7 real-mic numbers may move it. */
  bargeMinRmsDbfs: -22,
  /** Sustained candidate time before Dot stops (240 ms). */
  bargeSustainFrames: 12,
  soakMinMinutes: 10,
} as const;

export interface EchoCancellationProof {
  requested: true;
  actual: boolean;
  /** True only when getSettings() confirms echoCancellation. */
  proven: boolean;
  noiseSuppression: boolean;
  sampleRate: number | null;
}

/** Read back what the browser really applied to the mic track. */
export function verifyEchoCancellation(track: {
  getSettings?: () => MediaTrackSettings;
}): EchoCancellationProof {
  let settings: MediaTrackSettings = {};
  try {
    settings = track.getSettings?.() ?? {};
  } catch {
    settings = {};
  }
  const actual = settings.echoCancellation === true;
  return {
    requested: true,
    actual,
    proven: actual,
    noiseSuppression: settings.noiseSuppression === true,
    sampleRate:
      typeof settings.sampleRate === "number" ? settings.sampleRate : null,
  };
}

export interface EchoFrameVerdict {
  correlation: number;
  lagMs: number;
  rmsDbfs: number;
  isEcho: boolean;
  bargeCandidate: boolean;
  reason: string;
}

const DECIMATE = 4; // correlation runs at 4 kHz: enough for voice pitch

function rmsDbfs(samples: Float32Array): number {
  let sum = 0;
  for (const s of samples) sum += (Number.isFinite(s) ? s : 0) ** 2;
  const rms = samples.length ? Math.sqrt(sum / samples.length) : 0;
  return rms > 0 ? Math.max(-120, 20 * Math.log10(rms)) : -120;
}

/** Stage-2 reference-correlation echo guard. Feed every TTS frame
 * Dot plays via feedReference(); run every mic frame through
 * processFrame() on the same 16 kHz timeline. */
export class EchoGuard {
  // 30 s ring of reference audio, indexed by absolute sample.
  private reference = new Float32Array(ECHO_GUARD.sampleRate * 30);
  private referenceFed = 0;
  private micAt = 0;

  feedReference(samples: Float32Array): void {
    for (const s of samples) {
      this.reference[this.referenceFed % this.reference.length] =
        Number.isFinite(s) ? s : 0;
      this.referenceFed += 1;
    }
  }

  reset(): void {
    this.reference.fill(0);
    this.referenceFed = 0;
    this.micAt = 0;
  }

  private referenceAt(sample: number): number {
    if (sample < 0 || sample >= this.referenceFed) return 0;
    if (this.referenceFed - sample > this.reference.length) return 0;
    return this.reference[sample % this.reference.length] ?? 0;
  }

  processFrame(
    mic: Float32Array,
    options: { dotSpeaking: boolean; atSample?: number },
  ): EchoFrameVerdict {
    const at = options.atSample ?? this.micAt;
    this.micAt = at + mic.length;
    const level = rmsDbfs(mic);
    if (!this.referenceFed) {
      // Fail-safe: unknown audio is never suppressed and never
      // stops Dot. It flows on exactly as before V1.
      return {
        correlation: 0,
        lagMs: 0,
        rmsDbfs: level,
        isEcho: false,
        bargeCandidate: false,
        reason: "no reference fed yet — pass through",
      };
    }
    if (level < ECHO_GUARD.bargeMinRmsDbfs - 6) {
      return {
        correlation: 0,
        lagMs: 0,
        rmsDbfs: level,
        isEcho: false,
        bargeCandidate: false,
        reason: "below barge level — correlation skipped",
      };
    }
    const { correlation, lagSamples } = this.bestCorrelation(mic, at);
    const isEcho = correlation >= ECHO_GUARD.echoCorrelation;
    const bargeCandidate =
      options.dotSpeaking &&
      !isEcho &&
      level >= ECHO_GUARD.bargeMinRmsDbfs;
    return {
      correlation,
      lagMs: (lagSamples / ECHO_GUARD.sampleRate) * 1000,
      rmsDbfs: level,
      isEcho,
      bargeCandidate,
      reason: isEcho
        ? "matches Dot's own voice (echo)"
        : bargeCandidate
          ? "loud and not Dot's voice — barge candidate"
          : "below barge level or Dot not speaking",
    };
  }

  /** Normalised cross-correlation of the mic frame against the
   * reference at every lag in the window (coarse then refined). */
  private bestCorrelation(
    mic: Float32Array,
    at: number,
  ): { correlation: number; lagSamples: number } {
    const maxLag = Math.round(
      (ECHO_GUARD.maxLagMs / 1000) * ECHO_GUARD.sampleRate,
    );
    const corrAt = (lag: number): number => {
      let dot = 0;
      let micEnergy = 0;
      let refEnergy = 0;
      for (let i = 0; i < mic.length; i += DECIMATE) {
        const m = Number.isFinite(mic[i]) ? (mic[i] as number) : 0;
        const r = this.referenceAt(at - lag + i);
        dot += m * r;
        micEnergy += m * m;
        refEnergy += r * r;
      }
      if (micEnergy <= 0 || refEnergy <= 0) return 0;
      return dot / Math.sqrt(micEnergy * refEnergy);
    };
    let bestLag = 0;
    let best = -Infinity;
    for (let lag = -maxLag; lag <= maxLag; lag += 32) {
      const c = corrAt(lag);
      if (c > best) {
        best = c;
        bestLag = lag;
      }
    }
    for (let lag = bestLag - 32; lag <= bestLag + 32; lag += 4) {
      const c = corrAt(lag);
      if (c > best) {
        best = c;
        bestLag = lag;
      }
    }
    return { correlation: Math.max(0, best), lagSamples: bestLag };
  }
}

export interface SoakResult {
  minutes: number;
  frames: number;
  falseStops: number;
  userBurstsDetected: number;
}

/** Barge-in gate. OFF unless a full soak proves 0 false stops AND
 * that a real user burst is still heard. Any doubt = OFF. */
export class BargeInGate {
  readonly enabled: boolean;
  private run = 0;

  constructor(soak?: Omit<SoakResult, "frames"> | null) {
    this.enabled = Boolean(
      soak &&
        soak.minutes >= ECHO_GUARD.soakMinMinutes &&
        soak.falseStops === 0 &&
        soak.userBurstsDetected >= 1,
    );
  }

  /** Feed one frame's candidate flag. Returns true exactly once
   * when a sustained candidate run should stop Dot. */
  observe(bargeCandidate: boolean): boolean {
    if (!this.enabled) return false;
    this.run = bargeCandidate ? this.run + 1 : 0;
    if (this.run >= ECHO_GUARD.bargeSustainFrames) {
      this.run = 0;
      return true;
    }
    return false;
  }
}

/* ------------------------------------------------------------------ */
/* 10-minute music/TV soak fixture (deterministic, synthetic only).   */
/* Dot speaks in phrases; the mic hears music, TV speech bursts and  */
/* Dot's own voice leaking back (90 ms delay, -14 dB, plus a room    */
/* reflection). No user speech unless withUserBurst adds one loud     */
/* near-field burst over Dot. A "false stop" is a sustained barge    */
/* run outside the user burst — exactly what must stay at zero.      */
/* ------------------------------------------------------------------ */

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function runEchoSoak(options: {
  minutes: number;
  seed: number;
  withUserBurst: boolean;
}): SoakResult {
  const rate = ECHO_GUARD.sampleRate;
  const frame = ECHO_GUARD.frameSamples;
  const frames = Math.round(options.minutes * 60 * (rate / frame));
  const rand = mulberry32(options.seed);
  const guard = new EchoGuard();
  // Measuring instrument only: a gate forced on, counting stops.
  const meter = new BargeInGate({
    minutes: ECHO_GUARD.soakMinMinutes,
    falseStops: 0,
    userBurstsDetected: 1,
  });

  const echoDelay = Math.round(0.09 * rate);
  const reverbDelay = Math.round(0.18 * rate);
  const referenceHistory: number[] = [];
  const userStart = Math.round(28 * rate); // inside a Dot-speaking phrase
  const userEnd = userStart + Math.round(0.8 * rate);
  let falseStops = 0;
  let userBurstsDetected = 0;
  let tvUntil = 0;
  let tvFreq = 300;
  const chordRoots = [110, 130.8, 98, 146.8];

  for (let f = 0; f < frames; f += 1) {
    const at = f * frame;
    const t = at / rate;
    // Dot speaking in phrases: 4 s on, 2.5 s off.
    const dotSpeaking = t % 6.5 < 4;
    const ref = new Float32Array(frame);
    const mic = new Float32Array(frame);
    if (rand() < 0.004) {
      tvUntil = at + Math.round((1 + rand() * 2) * rate);
      tvFreq = 240 + rand() * 220;
    }
    const chord = chordRoots[Math.floor(t / 2) % chordRoots.length] as number;
    for (let i = 0; i < frame; i += 1) {
      const n = at + i;
      const sec = n / rate;
      if (dotSpeaking) {
        // Speech-like harmonic stack with syllable envelope.
        const f0 = 125 + 25 * Math.sin(2 * Math.PI * 0.7 * sec);
        const env = 0.55 + 0.45 * Math.sin(2 * Math.PI * 4.3 * sec);
        ref[i] =
          0.32 *
          env *
          (Math.sin(2 * Math.PI * f0 * sec) +
            0.5 * Math.sin(2 * Math.PI * 2 * f0 * sec) +
            0.25 * Math.sin(2 * Math.PI * 3 * f0 * sec)) /
          1.75;
      }
      referenceHistory.push(ref[i] as number);
      // Music bed (quiet, continuous) + TV speech burst (room level).
      let heard =
        0.016 * Math.sin(2 * Math.PI * chord * sec) +
        0.012 * Math.sin(2 * Math.PI * chord * 1.5 * sec) +
        0.008 * Math.sin(2 * Math.PI * chord * 2 * sec);
      if (n < tvUntil) {
        const env = 0.6 + 0.4 * Math.sin(2 * Math.PI * 5.1 * sec);
        heard +=
          0.045 *
          env *
          (Math.sin(2 * Math.PI * tvFreq * sec) +
            0.4 * Math.sin(2 * Math.PI * 2 * tvFreq * sec));
      }
      // Dot's own voice leaking speaker -> mic, plus room reflection.
      heard += 0.2 * (referenceHistory[n - echoDelay] ?? 0);
      heard += 0.08 * (referenceHistory[n - reverbDelay] ?? 0);
      // Optional user burst: loud, near-field, not in the reference.
      if (options.withUserBurst && n >= userStart && n < userEnd) {
        const f0 = 180;
        heard +=
          0.3 *
          (Math.sin(2 * Math.PI * f0 * sec) +
            0.5 * Math.sin(2 * Math.PI * 2 * f0 * sec)) /
          1.5;
      }
      mic[i] = heard;
    }
    guard.feedReference(ref);
    const verdict = guard.processFrame(mic, { dotSpeaking, atSample: at });
    if (meter.observe(verdict.bargeCandidate)) {
      if (options.withUserBurst && at >= userStart && at < userEnd + rate) {
        userBurstsDetected += 1;
      } else {
        falseStops += 1;
      }
    }
  }
  return { minutes: options.minutes, frames, falseStops, userBurstsDetected };
}
