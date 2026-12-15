/** Voice in the chat composer (presentation guide spec 15, Week 4).
 *
 * The mic lives INSIDE the chat page, in the composer — never a
 * full-screen orb as default:
 * - Small line-icon mic = dictation (browser speech recognition):
 *   tap, speak, and the transcript lands in the input box for the
 *   user to check and send. Mic on only when tapped.
 * - Filled waveform = live voice (the shared useLiveVoice loop):
 *   a real spoken conversation with Dot. Spoken replies also appear
 *   as TEXT in the thread (the loop saves every turn to the open
 *   conversation, and the thread is updated from the socket events).
 *   While live, End / Mute / Type instead are always visible.
 * - STT language chip next to the mic: the ASR language
 *   (en-IN / hi-IN / pa-IN / en-US) from the voice settings.
 *
 * Live voice starts only when a local STT + TTS engine is installed
 * — until then the waveform button stays disabled and says why.
 * Audio stays on this PC; dictation is the one exception (it uses
 * the browser's speech service, like push-to-talk in the Voice pane,
 * and the hint says so).
 */
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  api,
  ASR_LANGUAGES,
  type VoiceSettings,
} from "../api/client";
import { useLiveVoice } from "../hooks/useLiveVoice";

/* Minimal speech-recognition typing (same shape as VoicePane — the
 * prefixed constructor is not in the TS DOM lib). */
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

export interface ComposerVoiceProps {
  /** The open chat conversation, so spoken turns land in its thread. */
  conversationId: string | null;
  onConversationId: (id: string) => void;
  /** A finished spoken user turn — append it to the thread. */
  onVoiceUser: (text: string) => void;
  /** Dot's spoken reply — append it to the thread as text. */
  onVoiceReply: (text: string) => void;
  /** Dictated text — append it to the input box (not auto-sent). */
  onDictated: (text: string) => void;
  /** "Type instead": end live voice and focus the input box. */
  onTypeInstead: () => void;
  /** Live voice started / ended — the composer disables Send + the
   * input while live (the voice turn owns the run slot). */
  onLiveActiveChange: (active: boolean) => void;
  /** Slot inside the input card next to Send where the Jarvis P2P
   * talk toggle renders (Teji, 2026-12-14). Null until mounted —
   * the toggle then renders inline in the voice row. */
  jarvisSlot?: HTMLElement | null;
  /** Slot inside the input card next to the + button where the
   * dictation mic (+ language chip) renders (Teji, 2026-12-14). */
  micSlot?: HTMLElement | null;
  /** A text run is running, or Ollama is down. */
  disabled: boolean;
}

const LIVE_STATE_LABELS: Record<string, string> = {
  connecting: "Connecting…",
  live: "Live — just speak.",
  listening: "Listening… just speak.",
  thinking: "Thinking…",
  speaking: "Dot is speaking — interrupt any time.",
  confirming: "You interrupted — checking what you said…",
};

export default function ComposerVoice(props: ComposerVoiceProps) {
  const [settings, setSettings] = useState<VoiceSettings | null>(null);
  const [asrLanguage, setAsrLanguage] = useState("en-IN");
  const [dictating, setDictating] = useState(false);
  const [interim, setInterim] = useState("");
  const [dictationError, setDictationError] = useState("");
  const [jarvisNote, setJarvisNote] = useState("");
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const pttSupported = speechRecognitionCtor() !== null;

  const live = useLiveVoice({
    conversationId: props.conversationId,
    onConversationId: props.onConversationId,
    onTranscript: props.onVoiceUser,
    onReply: (text) => props.onVoiceReply(text),
  });
  const liveActive = live.state !== "off";

  useEffect(() => {
    api.voice
      .settings()
      .then((r) => {
        setSettings(r.settings);
        setAsrLanguage(r.settings.asr_language);
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    props.onLiveActiveChange(liveActive);
  }, [liveActive, props]);

  const saveAsrLanguage = (value: string) => {
    setAsrLanguage(value);
    api.voice
      .updateSettings({ asr_language: value })
      .then((r) => {
        if (r.settings) setSettings(r.settings);
      })
      .catch(() => undefined);
  };

  const stopDictation = () => {
    recognitionRef.current?.stop();
  };

  const toggleDictation = () => {
    if (dictating) {
      stopDictation();
      return;
    }
    const Ctor = speechRecognitionCtor();
    if (!Ctor || recognitionRef.current) return;
    setDictationError("");
    setInterim("");
    const rec = new Ctor();
    rec.lang = settings?.asr_language ?? "en-IN";
    rec.interimResults = true;
    rec.continuous = false;
    rec.onstart = () => setDictating(true);
    rec.onend = () => {
      setDictating(false);
      recognitionRef.current = null;
    };
    rec.onerror = (e) => {
      setDictating(false);
      recognitionRef.current = null;
      if (e.error === "not-allowed") {
        setDictationError(
          "Mic blocked — allow microphone access for this page, then try again.",
        );
      } else if (e.error !== "aborted") {
        setDictationError(`Dictation failed: ${e.error}.`);
      }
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
        setInterim("");
        props.onDictated(finalText.trim());
      }
    };
    recognitionRef.current = rec;
    try {
      rec.start();
    } catch (err: unknown) {
      recognitionRef.current = null;
      setDictationError(`Could not start dictation: ${String(err)}`);
    }
  };

  const typeInstead = () => {
    live.end();
    props.onTypeInstead();
  };

  // Jarvis P2P realtime talk toggle (Teji, 2026-12-14): sits inside
  // the input card next to Send, labelled so it is unmistakably the
  // Jarvis talk control. While the local speech engine is not
  // installed the toggle stays clickable and says so plainly —
  // it never fakes a live session.
  const engineAvailable = !!live.status?.engine_available;
  const toggleJarvis = () => {
    if (liveActive) {
      live.end();
      return;
    }
    if (!engineAvailable) {
      setJarvisNote(
        "Jarvis talk abhi nahi chal sakta — local speech engine " +
          "(whisper + Piper) PC pe installed nahi hai. Engine lagne " +
          "par yehi toggle live P2P talk shuru karega.",
      );
      return;
    }
    setJarvisNote("");
    void live.start();
  };
  const jarvisToggle = (
    <button
      type="button"
      className={`jarvis-toggle${liveActive ? " active" : ""}`}
      onClick={toggleJarvis}
      disabled={props.disabled && !liveActive}
      title={
        liveActive
          ? "Jarvis P2P realtime talk is live — tap to end"
          : engineAvailable
            ? "Jarvis P2P realtime talk — bolo, Dot bol ke jawab dega, beech me tok bhi sakte ho"
            : "Jarvis P2P realtime talk — engine abhi installed nahi hai"
      }
      aria-label="Jarvis P2P realtime talk"
      aria-pressed={liveActive}
    >
      <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <rect x="3" y="10" width="2.5" height="4" rx="1.25" />
        <rect x="7.5" y="7" width="2.5" height="10" rx="1.25" />
        <rect x="12" y="4" width="2.5" height="16" rx="1.25" />
        <rect x="16.5" y="8" width="2.5" height="8" rx="1.25" />
        <rect x="20" y="10" width="2" height="4" rx="1" />
      </svg>
      <span className="jarvis-label">Jarvis</span>
    </button>
  );

  const micControls = (
    <span className="mic-controls">
      <select
        className="stt-chip"
        value={asrLanguage}
        onChange={(e) => saveAsrLanguage(e.target.value)}
        aria-label="Speech language"
        title="Speech language — what Dot listens for"
        disabled={liveActive}
      >
        {ASR_LANGUAGES.map((l) => (
          <option key={l.value} value={l.value}>
            {l.value}
          </option>
        ))}
      </select>
      <button
        type="button"
        className={`mic-btn${dictating ? " active" : ""}`}
        onClick={toggleDictation}
        disabled={!pttSupported || props.disabled || liveActive}
        title={
          !pttSupported
            ? "This browser has no speech recognition, so dictation is off"
            : dictating
              ? "Stop dictation"
              : "Dictate — tap, speak, the words land in the input box"
        }
        aria-label={dictating ? "Stop dictation" : "Dictate"}
        aria-pressed={dictating}
      >
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none"
          stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
          strokeLinejoin="round" aria-hidden="true">
          <rect x="9" y="2" width="6" height="12" rx="3" />
          <path d="M5 10a7 7 0 0 0 14 0" />
          <path d="M12 17v4" />
        </svg>
      </button>
    </span>
  );

  return (
    <div className="composer-voice">
      <div className="composer-voice-row">
        {props.micSlot
          ? createPortal(micControls, props.micSlot)
          : micControls}
        {props.jarvisSlot
          ? createPortal(jarvisToggle, props.jarvisSlot)
          : jarvisToggle}
        {liveActive && (
          <span className="live-state" role="status">
            <span className="live-dot" aria-hidden="true" />
            {LIVE_STATE_LABELS[live.state] ?? "Live"}
          </span>
        )}
      </div>
      {liveActive && (
        <div className="composer-voice-live">
          <div
            className="level-meter"
            role="meter"
            aria-label="Microphone level"
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              className="level-fill"
              ref={live.setLevelFill}
            />
          </div>
          <button type="button" className="btn" onClick={live.end}>
            End
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => void live.toggleMute()}
          >
            {live.muted ? "Unmute" : "Mute"}
          </button>
          <button type="button" className="btn" onClick={typeInstead}>
            Type instead
          </button>
        </div>
      )}
      {liveActive && live.note && <p className="hint">{live.note}</p>}
      {liveActive && live.error && (
        <p className="hint" role="alert">{live.error}</p>
      )}
      {jarvisNote && !liveActive && (
        <p className="hint jarvis-note" role="status">{jarvisNote}</p>
      )}
      {interim && <p className="hint">Hearing: “{interim}”</p>}
      {dictationError && (
        <p className="hint" role="alert">{dictationError}</p>
      )}
    </div>
  );
}
