/** Voice — LIVE for read-aloud + push-to-talk, and for live
 * conversation once a local engine is installed (lane I).
 *
 * What is real here (Nov 26, 2026 — lane E):
 * - Read aloud: the BROWSER's speechSynthesis speaks Dot's latest
 *   reply, with the stored voice + reply language. AND, when the PC
 *   has Piper installed, "Speak with local voice" speaks it with
 *   the local Piper voice (/api/voice/speak) — audio never leaves
 *   the PC. When Piper is not installed the button says so instead
 *   of pretending.
 * - Push-to-talk: hold the button, speak, release — the BROWSER's
 *   speech recognition turns it into text and the transcript is sent
 *   as a real chat message. Audio goes to the browser's speech
 *   service, not to Dot's PC; the pane says so. AND, when the PC
 *   has faster-whisper installed, "Hold to talk (local)" captures
 *   raw mic audio and sends it to /api/voice/transcribe — local
 *   STT, audio never leaves the PC, never stored. If this browser
 *   has no speech recognition, the browser button is disabled with
 *   the reason.
 * - Live conversation: the full-duplex loop IS wired (lane I) — mic
 *   PCM over the /api/voice/live WebSocket, STT -> the same agent
 *   turn as text chat -> TTS audio back, with the two-stage barge-in
 *   gate live while Dot speaks. But it only starts when a local
 *   STT + TTS engine is installed (faster-whisper + Piper, lane E):
 *   until then the Start button stays disabled and says why, and no
 *   audio is ever sent to a cloud service instead. The published
 *   latency numbers (barge-in decision + turn p95) are shown below.
 * - ASR language / reply language / voice are 3 SEPARATE settings,
 *   saved to /api/voice/settings. Never one standing in for another.
 * - Echo guard (2.13): while Dot speaks, the mic is gated — frames
 *   never reach STT, so Dot cannot hear itself. The measured rate
 *   is shown in the Local voice engines section (0 false turns on
 *   synthetic test audio vs 8–37 per 5 min in the Nov 23 spike).
 */
import { useEffect, useRef, useState } from "react";
import {
  api,
  ASR_LANGUAGES,
  REPLY_LANGUAGES,
  REPLY_UTTERANCE_LANG,
  type VoiceBargeIn,
  type VoiceEcho,
  type VoiceEngines,
  type VoiceLastReply,
  type VoiceLatency,
  type VoiceSettings,
} from "../api/client";
import { useLiveVoice } from "../hooks/useLiveVoice";
import {
  dictationErrorMessage,
  dictationLang,
  shouldRetryDictation,
} from "../hooks/dictation";
import MicrophoneSettings from "./MicrophoneSettings";
import {
  loadStoredMicrophoneId,
  openMicrophone,
  processVoiceUtterance,
} from "../voice/voiceInput";

/* Minimal speech-recognition typing (the prefixed constructor is not
 * in the TS DOM lib). Read off window with a cast — no global
 * augmentation, so no clash if a lib ever declares it. */
interface SpeechRecognitionResultItem {
  transcript: string;
}
interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionResultItem;
}
interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<SpeechRecognitionResultLike>;
}
interface SpeechRecognitionErrorEventLike {
  error: string;
}
interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  start: () => void;
  stop: () => void;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  onstart: (() => void) | null;
}
type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function speechRecognitionCtor(): SpeechRecognitionCtor | null {
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

const supportsSpeechSynthesis =
  typeof window !== "undefined" && "speechSynthesis" in window;

/** Voices offered for one reply language. Hinglish gets Hindi voices
 * plus Indian English voices — the usual Hinglish sound. */
function voicesFor(
  replyLanguage: string,
  all: SpeechSynthesisVoice[],
): SpeechSynthesisVoice[] {
  if (replyLanguage === "en") {
    return all.filter((v) => v.lang.toLowerCase().startsWith("en"));
  }
  if (replyLanguage === "hi") {
    return all.filter((v) => v.lang.toLowerCase().startsWith("hi"));
  }
  return all.filter((v) => {
    const lang = v.lang.toLowerCase();
    return lang.startsWith("hi") || lang === "en-in";
  });
}

/** Voice pane props: `autoListen` starts push-to-talk once when the
 * pane opens from the PTT hotkey (?voice=1) or Alt+V. It uses the
 * EXISTING browser speech path (startListening below) — no new
 * recording is built here (voice lane owns recording). Browsers may
 * refuse to start the mic without a user gesture on the page; when
 * that happens the error below says so and the Hold-to-talk button
 * is the fallback — the pane never claims it is listening when it
 * is not. `onAutoListenDone` tells App the attempt was consumed so
 * coming back to Voice later does not restart the mic. */
export default function VoicePane({
  autoListen = false,
  onAutoListenDone,
}: {
  autoListen?: boolean;
  onAutoListenDone?: () => void;
}) {
  const [settings, setSettings] = useState<VoiceSettings | null>(null);
  const [asrLanguage, setAsrLanguage] = useState("en-IN");
  const [replyLanguage, setReplyLanguage] = useState("en");
  const [voiceName, setVoiceName] = useState("");
  const [saveNote, setSaveNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [bargeIn, setBargeIn] = useState<VoiceBargeIn | null>(null);
  const [engines, setEngines] = useState<VoiceEngines | null>(null);
  const [echo, setEcho] = useState<VoiceEcho | null>(null);
  const [lastReply, setLastReply] = useState<VoiceLastReply | null>(null);
  const [loadError, setLoadError] = useState("");
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [speaking, setSpeaking] = useState(false);
  const [speakNote, setSpeakNote] = useState("");
  const [localSpeaking, setLocalSpeaking] = useState(false);
  const [localSpeakNote, setLocalSpeakNote] = useState("");
  const localAudioRef = useRef<HTMLAudioElement | null>(null);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [heard, setHeard] = useState("");
  const [sentNote, setSentNote] = useState("");
  const [pttError, setPttError] = useState("");
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const pttStoppedRef = useRef(false);
  const pttFinalRef = useRef(false);
  const pttSupported = speechRecognitionCtor() !== null;
  // Live conversation (lane I): the shared loop in hooks/useLiveVoice
  // (same loop the chat composer uses). The mic opens only while a
  // live session runs, and only when a local engine is installed —
  // the Start button stays disabled otherwise.
  const [liveLatency, setLiveLatency] = useState<VoiceLatency | null>(null);
  const live = useLiveVoice({
    conversationId: null,
    onTurnLatency: () => {
      api.voice
        .latency()
        .then(setLiveLatency)
        .catch(() => undefined);
    },
  });

  // Local PTT capture (lane E): raw PCM16 via the Web Audio API.
  // ScriptProcessorNode is deprecated but still works in Chrome /
  // Edge (the desktop browser here); an AudioWorklet migration is a
  // follow-up, not a blocker. Audio is sent straight to local STT
  // and never stored — voice recording is a different lane's work.
  const [localListening, setLocalListening] = useState(false);
  const [localHeard, setLocalHeard] = useState("");
  const [localPttError, setLocalPttError] = useState("");
  const localStreamRef = useRef<MediaStream | null>(null);
  const localCtxRef = useRef<AudioContext | null>(null);
  const localProcessorRef = useRef<ScriptProcessorNode | null>(null);
  const localSourceRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const localChunksRef = useRef<Float32Array[][]>([]);
  const localRateRef = useRef(16000);
  const localSttInstalled = engines?.stt.installed ?? false;
  const localTtsInstalled = engines?.tts.installed ?? false;

  useEffect(() => {
    let alive = true;
    Promise.all([
      api.voice.settings(),
      api.voice.bargeIn(),
      api.voice.lastReply(),
      api.voice.latency(),
      api.voice.engines(),
      api.voice.echo(),
    ])
      .then(([s, b, r, lat, e, echoStatus]) => {
        if (!alive) return;
        setSettings(s.settings);
        setAsrLanguage(s.settings.asr_language);
        setReplyLanguage(s.settings.reply_language);
        setVoiceName(s.settings.voice);
        setBargeIn(b);
        setLastReply(r);
        setLiveLatency(lat);
        setEngines(e);
        setEcho(echoStatus);
      })
      .catch((e: unknown) => {
        if (alive) setLoadError(`Could not load Voice: ${String(e)}`);
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (!supportsSpeechSynthesis) return;
    const load = () => setVoices(window.speechSynthesis.getVoices());
    load();
    window.speechSynthesis.addEventListener("voiceschanged", load);
    return () => {
      window.speechSynthesis.removeEventListener("voiceschanged", load);
      window.speechSynthesis.cancel();
    };
  }, []);

  const refreshLastReply = () => {
    api.voice
      .lastReply()
      .then(setLastReply)
      .catch((e: unknown) => setLoadError(`Could not load Voice: ${String(e)}`));
  };

  const saveSettings = () => {
    setSaving(true);
    setSaveNote("");
    api.voice
      .updateSettings({
        asr_language: asrLanguage,
        reply_language: replyLanguage,
        voice: voiceName,
      })
      .then((r) => {
        if (!r.ok || !r.settings) {
          setSaveNote(r.error ?? "Could not save settings.");
          return;
        }
        setSettings(r.settings);
        setSaveNote("Saved.");
      })
      .catch((e: unknown) => setSaveNote(`Could not save: ${String(e)}`))
      .finally(() => setSaving(false));
  };

  const speak = () => {
    if (!lastReply?.reply || !supportsSpeechSynthesis) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(lastReply.reply);
    utterance.lang =
      REPLY_UTTERANCE_LANG[settings?.reply_language ?? "en"] ?? "en-US";
    const wanted = (settings?.voice ?? "").trim();
    const match = wanted
      ? voices.find((v) => v.name === wanted)
      : undefined;
    if (match) {
      utterance.voice = match;
      setSpeakNote(`Speaking with ${match.name}.`);
    } else if (wanted) {
      setSpeakNote(
        `Voice “${wanted}” is not in this browser — using the browser default.`,
      );
    } else {
      setSpeakNote("Speaking with the browser default voice.");
    }
    utterance.onstart = () => setSpeaking(true);
    utterance.onend = () => setSpeaking(false);
    utterance.onerror = (e) => {
      setSpeaking(false);
      setSpeakNote(`Could not speak: ${e.error}.`);
    };
    window.speechSynthesis.speak(utterance);
  };

  const stopSpeaking = () => {
    if (!supportsSpeechSynthesis) return;
    window.speechSynthesis.cancel();
    setSpeaking(false);
  };

  const startListening = () => {
    if (recognitionRef.current) return;
    setPttError("");
    setSentNote("");
    setInterim("Sun raha hoon… bolo");
    pttStoppedRef.current = false;
    pttFinalRef.current = false;
    setListening(true);
    startListeningWindow(0);
  };

  // One listening window; no-speech auto-retries with a fresh
  // window while the button is still held (Chrome's silence
  // timeout cannot be configured).
  const startListeningWindow = (attempt: number) => {
    const Ctor = speechRecognitionCtor();
    if (!Ctor) return;
    const rec = new Ctor();
    rec.lang = dictationLang(settings?.asr_language);
    rec.interimResults = true;
    rec.continuous = false;
    rec.onstart = () => setListening(true);
    rec.onend = () => {
      if (recognitionRef.current !== rec) return;
      setListening(false);
      recognitionRef.current = null;
    };
    rec.onerror = (e) => {
      if (
        shouldRetryDictation(
          e.error,
          attempt,
          pttFinalRef.current,
          pttStoppedRef.current,
        )
      ) {
        setInterim("Sun raha hoon… bolo");
        startListeningWindow(attempt + 1);
        return;
      }
      if (recognitionRef.current === rec) recognitionRef.current = null;
      setListening(false);
      setInterim("");
      const msg = dictationErrorMessage(e.error);
      if (msg) setPttError(msg);
    };
    rec.onresult = (e) => {
      let interimText = "";
      let finalText = "";
      for (let i = e.resultIndex; i < e.results.length; i += 1) {
        const result = e.results[i];
        const text = result[0]?.transcript ?? "";
        if (result.isFinal) finalText += text;
        else interimText += text;
      }
      setInterim(interimText);
      if (finalText.trim()) {
        pttFinalRef.current = true;
        const heardText = finalText.trim();
        setHeard(heardText);
        setInterim("");
        api
          .chatStart(heardText)
          .then(() => {
            setSentNote("Sent to Dot — see Chat for the reply.");
          })
          .catch((err: unknown) => {
            setPttError(`Heard “${heardText}” but could not send it: ${String(err)}`);
          });
      }
    };
    recognitionRef.current = rec;
    try {
      rec.start();
    } catch (err: unknown) {
      if (recognitionRef.current === rec) recognitionRef.current = null;
      setListening(false);
      setPttError(
        `Sunna start nahi hua (${String(err)}) — Dobara try karo.`,
      );
    }
  };

  const stopListening = () => {
    pttStoppedRef.current = true;
    recognitionRef.current?.stop();
  };

  /** Local read-aloud (Piper, on the PC). On failure the reply text
   * stays on screen and the note carries the reason + Retry — the
   * user loses nothing when voice fails (2.12). */
  const speakLocal = async () => {
    if (!lastReply?.reply) return;
    setLocalSpeakNote("");
    try {
      const r = await api.voice.speakLocal(
        lastReply.reply,
        settings?.reply_language ?? "en",
      );
      if (!r.ok) {
        setLocalSpeakNote(
          `Local voice failed: ${r.error} ${r.hint ?? ""} The reply is above — read it there.`,
        );
        return;
      }
      localAudioRef.current?.pause();
      const audio = new Audio(r.url);
      localAudioRef.current = audio;
      setLocalSpeaking(true);
      audio.onended = () => {
        setLocalSpeaking(false);
        URL.revokeObjectURL(r.url);
      };
      audio.onerror = () => {
        setLocalSpeaking(false);
        setLocalSpeakNote("Could not play the local audio.");
      };
      await audio.play();
      setLocalSpeakNote(
        "Speaking with the local Piper voice — audio never left this PC.",
      );
    } catch (err: unknown) {
      setLocalSpeakNote(`Local voice failed: ${String(err)}`);
    }
  };

  const stopLocalSpeaking = () => {
    localAudioRef.current?.pause();
    setLocalSpeaking(false);
  };

  /** Local push-to-talk (faster-whisper STT, on the PC). Captures
   * raw 16 kHz PCM while held, sends it straight to local STT on
   * release, and the transcript becomes a real chat message — the
   * same as the browser button, but the audio never leaves the PC
   * and is never stored. */
  const startLocalListening = async () => {
    if (localListening || !navigator.mediaDevices?.getUserMedia) {
      if (!navigator.mediaDevices?.getUserMedia) {
        setLocalPttError(
          "This browser cannot open the microphone — type in Chat instead.",
        );
      }
      return;
    }
    setLocalPttError("");
    setSentNote("");
    setLocalHeard("");
    localChunksRef.current = [];
    try {
      // Chosen microphone + AEC / noise-suppression constraints
      // (VOICE V0 order contract); a vanished device falls back
      // to the system default and says so.
      const opened = await openMicrophone(
        navigator.mediaDevices,
        loadStoredMicrophoneId(),
      );
      const stream = opened.stream;
      if (opened.fellBack) {
        setSentNote(
          "Your saved microphone is not connected, so the system default was used.",
        );
      }
      // Capture at the browser's real rate; the pipeline resamples
      // to true 16 kHz mono. Requesting a 16 kHz context and
      // trusting it could send mislabelled audio.
      const ctx = new AudioContext();
      localRateRef.current = ctx.sampleRate;
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 2, 1);
      processor.onaudioprocess = (e) => {
        const channels: Float32Array[] = [];
        for (let ch = 0; ch < e.inputBuffer.numberOfChannels; ch += 1) {
          channels.push(new Float32Array(e.inputBuffer.getChannelData(ch)));
        }
        localChunksRef.current.push(channels);
      };
      source.connect(processor);
      processor.connect(ctx.destination);
      localStreamRef.current = stream;
      localCtxRef.current = ctx;
      localSourceRef.current = source;
      localProcessorRef.current = processor;
      setLocalListening(true);
    } catch (err: unknown) {
      setLocalPttError(`Could not open the microphone: ${String(err)}`);
    }
  };

  const stopLocalListening = async () => {
    if (!localListening) return;
    setLocalListening(false);
    const chunks = localChunksRef.current;
    localChunksRef.current = [];
    try {
      localProcessorRef.current?.disconnect();
      localSourceRef.current?.disconnect();
      await localCtxRef.current?.close();
    } catch {
      // Teardown is best-effort; the transcript below still runs.
    }
    localStreamRef.current?.getTracks().forEach((t) => t.stop());
    localStreamRef.current = null;
    localCtxRef.current = null;
    localProcessorRef.current = null;
    localSourceRef.current = null;
    // VOICE V0 pipeline: AGC -> normalize (weak voice amplified
    // to the loudness target, silence left alone) -> 16 kHz mono
    // PCM16, then straight to local STT (VAD -> STT on the PC).
    const channelCount = Math.max(0, ...chunks.map((c) => c.length));
    const channels: Float32Array[] = [];
    for (let ch = 0; ch < channelCount; ch += 1) {
      const totalCh = chunks.reduce(
        (n, c) => n + (c[ch]?.length ?? 0),
        0,
      );
      const joined = new Float32Array(totalCh);
      let at = 0;
      for (const chunk of chunks) {
        const part = chunk[ch];
        if (part) {
          joined.set(part, at);
          at += part.length;
        }
      }
      channels.push(joined);
    }
    const processed = processVoiceUtterance(channels, localRateRef.current);
    const pcm = processed.pcm16;
    if (pcm.length === 0) {
      setLocalPttError("Nothing heard — hold the button while you speak.");
      return;
    }
    try {
      const result = await api.voice.transcribeLocal(
        new Blob([pcm.buffer as ArrayBuffer], { type: "audio/x-pcm16" }),
        settings?.asr_language ?? "en-IN",
      );
      if (!result.ok || !result.text?.trim()) {
        const partial = result.partial_transcript?.trim();
        setLocalPttError(
          `${result.error ?? "Could not hear that."} ${result.hint ?? ""}${partial ? ` Heard so far: “${partial}”` : ""}`,
        );
        return;
      }
      const heardText = result.text.trim();
      setLocalHeard(heardText);
      api
        .chatStart(heardText)
        .then(() => {
          setSentNote("Sent to Dot — see Chat for the reply.");
        })
        .catch((err: unknown) => {
          setLocalPttError(
            `Heard “${heardText}” but could not send it: ${String(err)}`,
          );
        });
    } catch (err: unknown) {
      setLocalPttError(`Local speech recognition failed: ${String(err)}`);
    }
  };

  // PTT hotkey (?voice=1 / Alt+V): one attempt, once settings have
  // loaded, then the attempt is consumed. startListening is a plain
  // const, so this effect sits after its definition on purpose.
  const autoListenTried = useRef(false);
  useEffect(() => {
    if (!autoListen || autoListenTried.current || settings === null) return;
    autoListenTried.current = true;
    onAutoListenDone?.();
    if (!pttSupported) {
      setPttError(
        "This browser has no speech recognition, so the push-to-talk hotkey cannot listen here — use the Hold-to-talk button in a browser that supports it.",
      );
      return;
    }
    startListening();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoListen, settings, pttSupported]);

  const offeredVoices = voicesFor(replyLanguage, voices);
  const lastReplyText = lastReply?.reply ?? null;
  const bargeInMs = bargeIn?.latency.onset_to_stop_ms;

  return (
    <div className="section-inner">
      <h2>Voice</h2>
      <p className="hint">
        Hear Dot&apos;s replies read aloud, talk to Dot with
        push-to-talk, or hold a live spoken conversation — once a
        local speech engine is installed. See below.
      </p>
      {loadError && <p className="hint">{loadError}</p>}

      <h3>Read aloud — Live</h3>
      <p className="hint">
        Reads Dot&apos;s latest reply with your browser&apos;s built-in
        voice.{" "}
        {localTtsInstalled
          ? "A local Piper voice is installed too — “Speak with local voice” below speaks it on Dot’s PC, audio never leaving it."
          : "No TTS engine runs on Dot’s PC yet, so this uses the browser — the voice list below is what this browser offers."}
      </p>
      {lastReplyText ? (
        <p className="hint">Latest reply: “{lastReplyText.slice(0, 200)}
          {lastReplyText.length > 200 ? "…" : ""}”</p>
      ) : (
        <p className="hint">
          No reply yet — ask Dot something in Chat first.
        </p>
      )}
      <div className="row">
        <button
          type="button"
          className="btn primary"
          onClick={speak}
          disabled={!lastReplyText || !supportsSpeechSynthesis || speaking}
        >
          {speaking ? "Speaking…" : "Read last reply aloud"}
        </button>
        <button
          type="button"
          className="btn"
          onClick={stopSpeaking}
          disabled={!speaking}
        >
          Stop speaking
        </button>
        <button type="button" className="btn" onClick={refreshLastReply}>
          Refresh reply
        </button>
      </div>
      <div className="row">
        <button
          type="button"
          className="btn primary"
          onClick={speakLocal}
          disabled={!lastReplyText || !localTtsInstalled || localSpeaking}
        >
          {localSpeaking ? "Speaking (local)…" : "Speak with local voice"}
        </button>
        <button
          type="button"
          className="btn"
          onClick={stopLocalSpeaking}
          disabled={!localSpeaking}
        >
          Stop local voice
        </button>
        {!localTtsInstalled && (
          <span className="hint">
            Local voice is not installed on this PC yet — see “Local
            voice engines” below.
          </span>
        )}
      </div>
      {!supportsSpeechSynthesis && (
        <p className="hint">
          This browser has no speech synthesis, so read-aloud is off.
        </p>
      )}
      {speakNote && <p className="hint">{speakNote}</p>}
      {localSpeakNote && <p className="hint">{localSpeakNote}</p>}
      {localSpeakNote && localSpeakNote.startsWith("Local voice failed") && (
        <div className="row">
          <button type="button" className="btn" onClick={speakLocal}>
            Retry local voice
          </button>
        </div>
      )}

      <MicrophoneSettings />

      <h3>Push-to-talk — Live</h3>
      <p className="hint">
        Hold the button, speak, release. Your words become a real chat
        message to Dot. This uses your browser&apos;s speech recognition —
        audio goes to your browser&apos;s speech service, not to
        Dot&apos;s PC.
      </p>
      <div className="row">
        <button
          type="button"
          className="btn primary"
          onPointerDown={startListening}
          onPointerUp={stopListening}
          onPointerLeave={stopListening}
          disabled={!pttSupported || listening}
        >
          {listening ? "Listening… release to send" : "Hold to talk"}
        </button>
      </div>
      {!pttSupported && (
        <p className="hint">
          This browser has no speech recognition, so push-to-talk is off
          — type in Chat instead.
        </p>
      )}
      {interim && <p className="hint">Hearing: “{interim}”</p>}
      {heard && <p className="hint">Heard: “{heard}”</p>}
      {sentNote && <p className="hint">{sentNote}</p>}
      {pttError && (
        <p className="hint" role="alert">
          {pttError}{" "}
          <button type="button" className="btn" onClick={startListening}>
            Dobara try karo
          </button>
        </p>
      )}
      <div className="row">
        <button
          type="button"
          className="btn primary"
          onPointerDown={startLocalListening}
          onPointerUp={stopLocalListening}
          onPointerLeave={stopLocalListening}
          disabled={!localSttInstalled || localListening}
        >
          {localListening
            ? "Listening (local)… release to send"
            : "Hold to talk (local)"}
        </button>
      </div>
      {!localSttInstalled && (
        <p className="hint">
          Local speech recognition is not installed on this PC yet —
          the button above uses your browser&apos;s speech recognition
          instead. See “Local voice engines” below.
        </p>
      )}
      {localSttInstalled && (
        <p className="hint">
          Local push-to-talk: your voice is transcribed on Dot&apos;s PC
          (faster-whisper) — audio never leaves it and is never stored.
        </p>
      )}
      {localHeard && <p className="hint">Heard (local): “{localHeard}”</p>}
      {localPttError && <p className="hint">{localPttError}</p>}

      <h3>Local voice engines — on this PC</h3>
      <p className="hint">
        Speech-to-text and text-to-speech that run on Dot&apos;s PC —
        audio never leaves it. If an engine is not installed, the
        buttons above fall back to the browser and say so.
      </p>
      {engines ? (
        <>
          <p className="hint">
            Speech recognition (STT):{" "}
            {engines.stt.installed
              ? `${engines.stt.engine} — model ${engines.stt.model ?? "small"}${engines.stt.device ? ` on ${engines.stt.device}` : ""}.`
              : `Not installed — ${engines.stt.reason ?? ""} ${engines.stt.hint ?? ""}`}
          </p>
          <p className="hint">
            Speech (TTS):{" "}
            {engines.tts.installed
              ? `Piper — voices downloaded: ${Object.entries(engines.tts.voices)
                  .filter(([, v]) => v.downloaded)
                  .map(([lang, v]) => `${lang} (${v.voice_id})`)
                  .join(", ") || "none yet"}.`
              : `Not installed — ${engines.tts.reason ?? ""} ${engines.tts.hint ?? ""}`}
          </p>
          <p className="hint">
            Kokoro: blocked — onnxruntime crashes on its model (Nov 23
            spike). Piper is the working local voice until Teji approves
            the onnxruntime repair.
          </p>
          <p className="hint">
            Voice activity (VAD):{" "}
            {engines.vad.installed
              ? `Silero VAD — model downloaded, ${engines.vad.runtime} runtime, threshold ${engines.vad.threshold}. Keeps non-speech out of STT; the echo guard keeps Dot’s own voice out.`
              : `Not installed — ${engines.vad.reason ?? ""} ${engines.vad.hint ?? ""} Until then the energy fallback decides speech vs silence.`}
          </p>
          {echo && (
            <p className="hint">
              Echo guard: {echo.false_turns_measured ?? "?"} false turns
              in {echo.minutes} min of Dot-only test audio — the Nov 23
              spike measured 8–37 false turns per 5 min with NLMS AEC.
              While Dot speaks, the mic never reaches STT (test audio
              only — a live-room check on the PC is still owed).
            </p>
          )}
        </>
      ) : (
        <p className="hint">Loading engine status…</p>
      )}

      <h3>Voice settings</h3>
      <p className="hint">
        Three separate settings — ASR language, reply language, and
        voice. Changing one never changes the others.
      </p>
      <div className="form">
        <label>
          ASR language — what push-to-talk listens for
          <select
            value={asrLanguage}
            onChange={(e) => setAsrLanguage(e.target.value)}
          >
            {ASR_LANGUAGES.map((l) => (
              <option key={l.value} value={l.value}>
                {l.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Reply language — what Dot speaks replies in
          <select
            value={replyLanguage}
            onChange={(e) => setReplyLanguage(e.target.value)}
          >
            {REPLY_LANGUAGES.map((l) => (
              <option key={l.value} value={l.value}>
                {l.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Voice — the read-aloud voice (this browser&apos;s voices)
          <select
            value={voiceName}
            onChange={(e) => setVoiceName(e.target.value)}
          >
            <option value="">Browser default</option>
            {offeredVoices.map((v) => (
              <option key={`${v.name}|${v.lang}`} value={v.name}>
                {v.name} ({v.lang})
              </option>
            ))}
          </select>
        </label>
        {offeredVoices.length === 0 && voices.length > 0 && (
          <p className="hint">
            No voices for this reply language in this browser yet — the
            browser default will be used.
          </p>
        )}
        <div className="row">
          <button
            type="button"
            className="btn primary"
            onClick={saveSettings}
            disabled={saving || settings === null}
          >
            Save voice settings
          </button>
        </div>
        {saveNote && <p className="hint">{saveNote}</p>}
      </div>

      <h3>Live conversation</h3>
      <div className="voice-box">
        <div className="mic-big">Mic</div>
        <h3 style={{ fontSize: 17, marginBottom: 8 }}>
          Live conversation
        </h3>
        <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
          Talk to Dot and hear the answer back, in one conversation.
          Speak any time — even while Dot is talking — and Dot stops
          and listens. Voice replies follow your saved instructions,
          exactly like text chat. Audio stays on this PC: the loop
          runs on local speech engines only, never a cloud service.
        </p>
        {live.status && !live.status.engine_available && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            Not available yet: {live.status.note}
          </p>
        )}
        {live.status?.engine_available && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            Engines: {live.status.stt} · {live.status.tts}
          </p>
        )}
        <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
          Voice latency on this PC
          {liveLatency && liveLatency.turns.count > 0
            ? `: p95 ${liveLatency.turns.p95_total_ms?.toFixed(0) ?? "—"} ms over ${liveLatency.turns.count} turn(s) (target ≤ ${liveLatency.first_useful_audio_target_ms} ms, utterance end to first audio)`
            : ": no voice turn measured yet — p95 appears after the first live conversation."}
          {` Barge-in stop decision: ${bargeInMs !== undefined ? `${bargeInMs.toFixed(1)} ms` : "measuring…"} (target ≤ 200 ms).`}
        </p>
        <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
          Echo cancellation:{" "}
          {live.echoProof === null
            ? "not checked yet — start a live conversation and Dot reads the microphone settings back."
            : live.echoProof.proven
              ? "on (confirmed from the microphone settings)."
              : "asked for, but this browser did not confirm it — Dot's own voice guard is still active."}{" "}
          Interrupt-by-voice (barge-in) is{" "}
          {live.bargeInEnabled
            ? "on."
            : "off until a 10-minute music/TV test passes with zero false stops — tap Stop any time instead."}
        </p>
        {live.state !== "off" && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            {live.state === "listening" && "Listening… just speak."}
            {live.state === "thinking" && "Thinking…"}
            {live.state === "speaking" && "Dot is speaking — interrupt any time."}
            {live.state === "confirming" && "You interrupted — checking what you said…"}
            {live.state === "connecting" && "Connecting…"}
            {live.state === "live" && "Live — just speak."}
          </p>
        )}
        {live.transcript && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            You said: “{live.transcript}”
          </p>
        )}
        {live.reply && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            Dot said: “{live.reply.slice(0, 200)}{live.reply.length > 200 ? "…" : ""}”
          </p>
        )}
        {live.note && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            {live.note}
          </p>
        )}
        {live.error && (
          <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
            {live.error}
          </p>
        )}
        <div className="row" style={{ justifyContent: "center" }}>
          {live.state === "off" ? (
            <button
              type="button"
              className="btn primary"
              onClick={() => void live.start()}
              disabled={!live.status?.engine_available}
            >
              Start live conversation
            </button>
          ) : (
            <>
              <button
                type="button"
                className="btn primary"
                onClick={live.end}
              >
                End live conversation
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => void live.toggleMute()}
              >
                {live.muted ? "Unmute" : "Mute"}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
