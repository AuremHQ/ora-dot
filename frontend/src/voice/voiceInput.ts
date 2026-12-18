/** Voice input pipeline + microphone device management (VOICE V0).
 *
 * One order contract for every mic path that Dot controls (local
 * push-to-talk and the live conversation). Browser dictation is the
 * one exception: the Web Speech API picks its own device and
 * processing, and the Voice pane says so.
 *
 *   AEC -> denoise -> AGC -> normalize -> 16 kHz mono -> VAD -> STT
 *
 * - AEC: the browser's echoCancellation constraint. Dot's own
 *   backend echo guard (voice.py) still gates frames while Dot
 *   speaks; this only stops the mic hearing the speaker.
 * - Denoise: STUB. The browser's noiseSuppression constraint, no
 *   downloaded model and no new dependency. A real denoise model
 *   can replace this stage later without changing the order.
 * - AGC: our own slow gain tracking (VoiceAgc). Browser
 *   autoGainControl is asked OFF so two gain loops do not pump
 *   against each other; ours is measured, capped and testable.
 * - Normalize: final loudness to the target below, peak ceiling
 *   enforced. Weak voices are amplified here, silence is not.
 * - 16 kHz mono: mixdown + resample with averaging (the old live
 *   worklet decimated by picking samples, which aliases; the old
 *   push-to-talk trusted a requested 16 kHz context rate and could
 *   send mislabelled audio when the browser chose another rate).
 * - VAD / STT: the existing backend stages (Silero VAD or the
 *   energy fallback, then local STT). The taps below prove what
 *   level reaches them; no audio is stored anywhere in this file.
 *
 * Loudness targets (dBFS, 0 = full scale):
 * - Speech RMS target -20 dBFS (RMS 0.1): loud enough for VAD/STT,
 *   headroom left for peaks.
 * - Peak ceiling -1 dBFS: never clip into STT.
 * - Max gain +24 dB: a -44 dBFS weak voice still reaches target.
 * - Silence floor -50 dBFS: below this, no boost, so room noise is
 *   never amplified into a false VAD trigger (backend energy VAD
 *   floor is RMS 0.005 = -46 dBFS).
 */

export const VOICE_PIPELINE_ORDER = [
  "aec",
  "denoise",
  "agc",
  "normalize",
  "resample-16k-mono",
  "vad",
  "stt",
] as const;

export type VoiceStage = (typeof VOICE_PIPELINE_ORDER)[number];

export const LOUDNESS_TARGETS = {
  targetRmsDbfs: -20,
  peakCeilingDbfs: -1,
  maxGainDb: 24,
  minGainDb: -18,
  silenceFloorDbfs: -50,
  /** Backend energy-VAD floor (local_voice min_rms). */
  vadMinRms: 0.005,
  sampleRate: 16000,
} as const;

/** localStorage key for the chosen microphone. Device ids are
 * per-browser-origin, so this choice lives in the browser, never
 * on Dot's PC: the same id means nothing in another browser. */
export const MICROPHONE_STORAGE_KEY = "ora-dot.voice.inputDeviceId";

export interface VoiceTap {
  stage: VoiceStage;
  rmsDbfs: number;
  peakDbfs: number;
  /** Gain applied by this stage, dB (0 for pass-through stages). */
  gainDb: number;
}

export interface Level {
  rms: number;
  peak: number;
  rmsDbfs: number;
  peakDbfs: number;
}

const SILENCE_DBFS = -120;

export function dbfs(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return SILENCE_DBFS;
  return Math.max(SILENCE_DBFS, 20 * Math.log10(value));
}

function clean(sample: number): number {
  return Number.isFinite(sample) ? sample : 0;
}

export function measureLevel(samples: Float32Array): Level {
  let sum = 0;
  let peak = 0;
  for (const raw of samples) {
    const s = clean(raw);
    sum += s * s;
    peak = Math.max(peak, Math.abs(s));
  }
  const rms = samples.length ? Math.sqrt(sum / samples.length) : 0;
  return { rms, peak, rmsDbfs: dbfs(rms), peakDbfs: dbfs(peak) };
}

/** Desired gain (dB) for one measured level: reach the RMS target,
 * never past the gain caps, never push peaks over the ceiling, and
 * never boost silence. */
function desiredGainDb(level: Level): number {
  if (level.rmsDbfs < LOUDNESS_TARGETS.silenceFloorDbfs) return 0;
  let gain = LOUDNESS_TARGETS.targetRmsDbfs - level.rmsDbfs;
  gain = Math.min(LOUDNESS_TARGETS.maxGainDb, gain);
  gain = Math.max(LOUDNESS_TARGETS.minGainDb, gain);
  const peakHeadroom =
    LOUDNESS_TARGETS.peakCeilingDbfs - level.peakDbfs;
  return Math.min(gain, peakHeadroom);
}

function applyGainDb(samples: Float32Array, gainDb: number): Float32Array {
  const factor = 10 ** (gainDb / 20);
  const ceiling = 10 ** (LOUDNESS_TARGETS.peakCeilingDbfs / 20);
  const out = new Float32Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const v = clean(samples[i] ?? 0) * factor;
    out[i] = Math.max(-ceiling, Math.min(ceiling, v));
  }
  return out;
}

/** Streaming AGC: slow gain tracking across frames. Gain falls fast
 * when the voice gets loud (protects peaks) and rises slowly for a
 * weak voice (no pumping on every syllable), and decays back to
 * 0 dB in silence so the next loud sound is not blasted. */
export class VoiceAgc {
  private gainDb = 0;

  processFrame(samples: Float32Array): Level & { samples: Float32Array; gainDb: number } {
    const level = measureLevel(samples);
    const desired = desiredGainDb(level);
    // Attack (gain down) faster than release (gain up).
    const coeff = desired < this.gainDb ? 0.5 : 0.2;
    this.gainDb += (desired - this.gainDb) * coeff;
    const out = applyGainDb(samples, this.gainDb);
    return { ...measureLevel(out), samples: out, gainDb: this.gainDb };
  }

  reset(): void {
    this.gainDb = 0;
  }
}

/** Whole-utterance normalize: one gain for the whole recording, so
 * quiet and loud parts keep their natural balance. */
export function normalizeUtterance(
  samples: Float32Array,
): { samples: Float32Array; gainDb: number } {
  const gainDb = desiredGainDb(measureLevel(samples));
  return { samples: applyGainDb(samples, gainDb), gainDb };
}

/** Mix channels to mono and resample to 16 kHz. Downsampling
 * averages the samples inside each output step (a simple
 * anti-alias filter); upsampling interpolates linearly. */
export function resampleTo16kMono(
  channels: Float32Array[],
  sourceRate: number,
): Float32Array {
  const usable = channels.filter((c) => c.length > 0);
  if (!usable.length || !Number.isFinite(sourceRate) || sourceRate <= 0) {
    return new Float32Array(0);
  }
  const frames = Math.max(...usable.map((c) => c.length));
  const mono = new Float32Array(frames);
  for (let i = 0; i < frames; i += 1) {
    let sum = 0;
    for (const channel of usable) sum += clean(channel[i] ?? 0);
    mono[i] = sum / usable.length;
  }
  const targetRate = LOUDNESS_TARGETS.sampleRate;
  if (sourceRate === targetRate) return mono;
  const outLength = Math.round((frames * targetRate) / sourceRate);
  const out = new Float32Array(outLength);
  const step = sourceRate / targetRate;
  for (let i = 0; i < outLength; i += 1) {
    const start = i * step;
    const end = Math.min(frames, start + step);
    if (step >= 1) {
      // Average the source window this output sample covers.
      let sum = 0;
      let count = 0;
      for (let j = Math.floor(start); j < Math.ceil(end); j += 1) {
        if (j >= 0 && j < frames) {
          sum += mono[j] ?? 0;
          count += 1;
        }
      }
      out[i] = count ? sum / count : 0;
    } else {
      const at = Math.min(frames - 1, start);
      const lo = Math.floor(at);
      const hi = Math.min(frames - 1, lo + 1);
      const frac = at - lo;
      out[i] = (mono[lo] ?? 0) * (1 - frac) + (mono[hi] ?? 0) * frac;
    }
  }
  return out;
}

export function floatToPcm16(samples: Float32Array): Int16Array {
  const out = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const v = Math.max(-1, Math.min(1, clean(samples[i] ?? 0)));
    out[i] = v < 0 ? Math.round(v * 32768) : Math.round(v * 32767);
  }
  return out;
}

export interface ProcessedUtterance {
  pcm16: Int16Array;
  sampleRate: number;
  taps: VoiceTap[];
  /** Energy-VAD tap result: would the backend VAD floor pass this? */
  speechLikely: boolean;
  inputRmsDbfs: number;
  outputRmsDbfs: number;
}

/** Run one recorded utterance through the full order contract.
 * AEC and denoise already happened at capture (browser
 * constraints); their taps record the level they handed over. */
export function processVoiceUtterance(
  channels: Float32Array[],
  sourceRate: number,
): ProcessedUtterance {
  const taps: VoiceTap[] = [];
  const tap = (stage: VoiceStage, samples: Float32Array, gainDb = 0) => {
    const level = measureLevel(samples);
    taps.push({
      stage,
      rmsDbfs: level.rmsDbfs,
      peakDbfs: level.peakDbfs,
      gainDb,
    });
    return level;
  };

  // Mixdown for measurement only; the resample stage does the real
  // mono mix at its place in the order.
  const frames = Math.max(0, ...channels.map((c) => c.length));
  const mixed = new Float32Array(frames);
  for (let i = 0; i < frames; i += 1) {
    let sum = 0;
    for (const channel of channels) sum += clean(channel[i] ?? 0);
    mixed[i] = channels.length ? sum / channels.length : 0;
  }
  const input = tap("aec", mixed);
  tap("denoise", mixed);

  // AGC in 20 ms frames at the source rate, like the live path.
  const agc = new VoiceAgc();
  const frameSize = Math.max(1, Math.round(sourceRate / 50));
  const agcOut = new Float32Array(frames);
  let lastGainDb = 0;
  for (let at = 0; at < frames; at += frameSize) {
    const frame = mixed.subarray(at, Math.min(frames, at + frameSize));
    const done = agc.processFrame(frame);
    agcOut.set(done.samples, at);
    lastGainDb = done.gainDb;
  }
  tap("agc", agcOut, lastGainDb);

  const normalized = normalizeUtterance(agcOut);
  tap("normalize", normalized.samples, normalized.gainDb);

  const mono16k = resampleTo16kMono([normalized.samples], sourceRate);
  const resampled = tap("resample-16k-mono", mono16k);

  const speechLikely = resampled.rms >= LOUDNESS_TARGETS.vadMinRms;
  tap("vad", mono16k);
  const pcm16 = floatToPcm16(mono16k);
  tap("stt", mono16k);

  return {
    pcm16,
    sampleRate: LOUDNESS_TARGETS.sampleRate,
    taps,
    speechLikely,
    inputRmsDbfs: input.rmsDbfs,
    outputRmsDbfs: resampled.rmsDbfs,
  };
}

/** Capture constraints for the chosen microphone. AEC and noise
 * suppression are asked from the browser (ideal, so a browser that
 * cannot do them still opens the mic and the track settings say
 * what really happened). */
export function buildMicrophoneConstraints(
  deviceId: string,
): MediaStreamConstraints {
  const audio: MediaTrackConstraints = {
    echoCancellation: { ideal: true },
    noiseSuppression: { ideal: true },
    autoGainControl: { ideal: false },
    channelCount: { ideal: 1 },
  };
  if (deviceId) audio.deviceId = { exact: deviceId };
  return { audio };
}

export interface MicrophoneInfo {
  deviceId: string;
  label: string;
  groupId: string;
}

/** Microphones only, deduped. Labels are empty until the user has
 * allowed mic access once, so fall back to a numbered name. */
export function listMicrophones(
  devices: readonly MediaDeviceInfo[],
): MicrophoneInfo[] {
  const seen = new Set<string>();
  const mics: MicrophoneInfo[] = [];
  for (const device of devices) {
    if (device.kind !== "audioinput" || seen.has(device.deviceId)) continue;
    seen.add(device.deviceId);
    mics.push({
      deviceId: device.deviceId,
      label: device.label || `Microphone ${mics.length + 1}`,
      groupId: device.groupId,
    });
  }
  return mics;
}

/** Stored choice vs what is plugged in now. A vanished device
 * falls back to the system default instead of failing to open. */
export function resolveMicrophoneSelection(
  devices: readonly MediaDeviceInfo[],
  storedDeviceId: string,
): { deviceId: string; fellBack: boolean } {
  if (!storedDeviceId) return { deviceId: "", fellBack: false };
  const present = listMicrophones(devices).some(
    (mic) => mic.deviceId === storedDeviceId,
  );
  return present
    ? { deviceId: storedDeviceId, fellBack: false }
    : { deviceId: "", fellBack: true };
}

export function loadStoredMicrophoneId(
  storage: Pick<Storage, "getItem"> | undefined = safeStorage(),
): string {
  try {
    return storage?.getItem(MICROPHONE_STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveStoredMicrophoneId(
  deviceId: string,
  storage: Pick<Storage, "setItem" | "removeItem"> | undefined = safeStorage(),
): void {
  try {
    if (deviceId) storage?.setItem(MICROPHONE_STORAGE_KEY, deviceId);
    else storage?.removeItem(MICROPHONE_STORAGE_KEY);
  } catch {
    // Private mode / blocked storage: the choice just will not stick.
  }
}

function safeStorage(): Storage | undefined {
  try {
    return window.localStorage;
  } catch {
    return undefined;
  }
}

interface MediaDevicesLike {
  getUserMedia: (constraints: MediaStreamConstraints) => Promise<MediaStream>;
}

/** Open the chosen microphone. If that exact device has vanished,
 * retry once on the system default and say so; a permission denial
 * is never retried or hidden. */
export async function openMicrophone(
  mediaDevices: MediaDevicesLike,
  deviceId: string,
): Promise<{ stream: MediaStream; deviceId: string; fellBack: boolean }> {
  try {
    const stream = await mediaDevices.getUserMedia(
      buildMicrophoneConstraints(deviceId),
    );
    return { stream, deviceId, fellBack: false };
  } catch (err) {
    const name = (err as { name?: string } | null)?.name ?? "";
    if (!deviceId || (name !== "OverconstrainedError" && name !== "NotFoundError")) {
      throw err;
    }
    const stream = await mediaDevices.getUserMedia(
      buildMicrophoneConstraints(""),
    );
    return { stream, deviceId: "", fellBack: true };
  }
}

/** What the browser actually gave us, for an honest status line. */
export function describeMicrophoneTrack(track: {
  label?: string;
  getSettings?: () => MediaTrackSettings;
}): string {
  const settings = track.getSettings?.() ?? {};
  const parts = [track.label || "Microphone"];
  if (settings.sampleRate) parts.push(`${settings.sampleRate} Hz`);
  if (settings.channelCount) {
    parts.push(settings.channelCount === 1 ? "mono" : `${settings.channelCount} channels`);
  }
  parts.push(
    settings.echoCancellation ? "echo cancellation on" : "echo cancellation off",
  );
  parts.push(
    settings.noiseSuppression ? "noise suppression on" : "noise suppression off",
  );
  return parts.join(" · ");
}

export type LoudnessLevel =
  | "silent"
  | "too-quiet"
  | "good"
  | "too-loud"
  | "clipping";

export function loudnessVerdict(
  rmsDbfs: number,
  peakDbfs: number,
): { level: LoudnessLevel; message: string } {
  if (peakDbfs >= -0.3) {
    return {
      level: "clipping",
      message: "Too loud — the sound is clipping. Move the microphone back a little.",
    };
  }
  if (rmsDbfs < LOUDNESS_TARGETS.silenceFloorDbfs) {
    return {
      level: "silent",
      message: "No sound heard yet. Speak, or check the microphone is not muted.",
    };
  }
  if (rmsDbfs < -32) {
    return {
      level: "too-quiet",
      message:
        "Very quiet. Dot will amplify your voice, but moving closer to the microphone will help it hear you clearly.",
    };
  }
  if (rmsDbfs > -12) {
    return {
      level: "too-loud",
      message: "Loud. Dot will turn it down, but a little distance will sound cleaner.",
    };
  }
  return { level: "good", message: "Good level — Dot can hear you clearly." };
}

/** Live-path AudioWorklet source. Same order and targets as the
 * pure pipeline above, embedded as constants so the two cannot
 * drift silently (the test checks the stage markers and numbers).
 * Posts { pcm, rmsDbfs, peakDbfs, gainDb } per 20 ms frame; the
 * tap numbers drive the level meter, the PCM goes to the socket. */
export function micWorkletSource(): string {
  const t = LOUDNESS_TARGETS;
  return `
class MicCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / ${t.sampleRate};
    this.buf = [];
    this.accSum = 0;
    this.accCount = 0;
    this.seen = 0;
    this.nextBoundary = this.ratio;
    this.gainDb = 0;
  }
  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    // stage:aec + stage:denoise happened at capture: the browser
    // applied echoCancellation + noiseSuppression constraints
    // (denoise is that browser filter, a stub with no model).
    const frames = input[0].length;
    const mono = new Float32Array(frames);
    for (let i = 0; i < frames; i++) {
      let sum = 0;
      for (let ch = 0; ch < input.length; ch++) {
        const v = input[ch][i];
        sum += Number.isFinite(v) ? v : 0;
      }
      mono[i] = sum / input.length;
    }
    // stage:agc -- slow gain tracking, same targets as voiceInput.ts
    let sumSq = 0;
    let peak = 0;
    for (let i = 0; i < frames; i++) {
      sumSq += mono[i] * mono[i];
      peak = Math.max(peak, Math.abs(mono[i]));
    }
    const rms = Math.sqrt(sumSq / Math.max(1, frames));
    const rmsDbfs = rms > 0 ? 20 * Math.log10(rms) : -120;
    const peakDbfs = peak > 0 ? 20 * Math.log10(peak) : -120;
    let desired = 0;
    if (rmsDbfs >= ${t.silenceFloorDbfs}) {
      desired = Math.min(${t.maxGainDb}, Math.max(${t.minGainDb},
        ${t.targetRmsDbfs} - rmsDbfs));
      desired = Math.min(desired, ${t.peakCeilingDbfs} - peakDbfs);
    }
    const coeff = desired < this.gainDb ? 0.5 : 0.2;
    this.gainDb += (desired - this.gainDb) * coeff;
    const factor = Math.pow(10, this.gainDb / 20);
    // stage:normalize -- peak ceiling, never clip into STT
    const ceiling = Math.pow(10, ${t.peakCeilingDbfs} / 20);
    for (let i = 0; i < frames; i++) {
      let v = mono[i] * factor;
      v = Math.max(-ceiling, Math.min(ceiling, v));
      // stage:resample-16k-mono -- average each output window
      this.accSum += v;
      this.accCount += 1;
      this.seen += 1;
      if (this.seen >= this.nextBoundary) {
        this.buf.push(this.accSum / this.accCount);
        this.accSum = 0;
        this.accCount = 0;
        this.nextBoundary += this.ratio;
      }
    }
    // stage:vad + stage:stt run on the backend; this tap reports
    // the level they will receive, in exact 20 ms frames (320).
    while (this.buf.length >= 320) {
      const chunk = this.buf.slice(0, 320);
      this.buf = this.buf.slice(320);
      const frame = new Int16Array(320);
      let outSq = 0;
      let outPeak = 0;
      for (let i = 0; i < 320; i++) {
        const s = Math.max(-1, Math.min(1, chunk[i]));
        frame[i] = s < 0 ? s * 32768 : s * 32767;
        outSq += s * s;
        outPeak = Math.max(outPeak, Math.abs(s));
      }
      const outRms = Math.sqrt(outSq / 320);
      this.port.postMessage({
        pcm: frame,
        rmsDbfs: outRms > 0 ? 20 * Math.log10(outRms) : -120,
        peakDbfs: outPeak > 0 ? 20 * Math.log10(outPeak) : -120,
        gainDb: this.gainDb,
      }, [frame.buffer]);
    }
    return true;
  }
}
registerProcessor("mic-capture", MicCapture);
`;
}
