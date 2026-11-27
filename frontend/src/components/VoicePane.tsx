/** Voice — LIVE for read-aloud + push-to-talk, honestly Coming Soon
 * for live conversation.
 *
 * What is real here (Nov 25, 2026):
 * - Read aloud: the BROWSER's speechSynthesis speaks Dot's latest
 *   reply, with the stored voice + reply language. No local TTS
 *   engine runs on the PC yet (Nov 23 spike: 0 of 3 TTS engines work),
 *   so there is no backend speak endpoint — and none is faked.
 * - Push-to-talk: hold the button, speak, release — the BROWSER's
 *   speech recognition turns it into text and the transcript is sent
 *   as a real chat message. Audio goes to the browser's speech
 *   service, not to Dot's PC; the pane says so. If this browser has
 *   no speech recognition, the button is disabled with the reason.
 * - Live conversation: NOT wired. The button stays disabled with
 *   "Coming Soon". The barge-in engine (voice.py, draft PR #15) is
 *   real and its measured decision latency is shown — but no live
 *   mic path exists, and the pane says so.
 * - ASR language / reply language / voice are 3 SEPARATE settings,
 *   saved to /api/voice/settings. Never one standing in for another.
 */
import { useEffect, useRef, useState } from "react";
import {
  api,
  ASR_LANGUAGES,
  REPLY_LANGUAGES,
  REPLY_UTTERANCE_LANG,
  type VoiceBargeIn,
  type VoiceLastReply,
  type VoiceSettings,
} from "../api/client";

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
  const [lastReply, setLastReply] = useState<VoiceLastReply | null>(null);
  const [loadError, setLoadError] = useState("");
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [speaking, setSpeaking] = useState(false);
  const [speakNote, setSpeakNote] = useState("");
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [heard, setHeard] = useState("");
  const [sentNote, setSentNote] = useState("");
  const [pttError, setPttError] = useState("");
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const pttSupported = speechRecognitionCtor() !== null;

  useEffect(() => {
    let alive = true;
    Promise.all([
      api.voice.settings(),
      api.voice.bargeIn(),
      api.voice.lastReply(),
    ])
      .then(([s, b, r]) => {
        if (!alive) return;
        setSettings(s.settings);
        setAsrLanguage(s.settings.asr_language);
        setReplyLanguage(s.settings.reply_language);
        setVoiceName(s.settings.voice);
        setBargeIn(b);
        setLastReply(r);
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
    const Ctor = speechRecognitionCtor();
    if (!Ctor || recognitionRef.current) return;
    setPttError("");
    setSentNote("");
    setInterim("");
    const rec = new Ctor();
    rec.lang = settings?.asr_language ?? "en-IN";
    rec.interimResults = true;
    rec.continuous = false;
    rec.onstart = () => setListening(true);
    rec.onend = () => {
      setListening(false);
      recognitionRef.current = null;
    };
    rec.onerror = (e) => {
      setListening(false);
      recognitionRef.current = null;
      if (e.error === "not-allowed") {
        setPttError(
          "Mic blocked — allow microphone access for this page, then try again.",
        );
      } else if (e.error !== "aborted") {
        setPttError(`Speech recognition failed: ${e.error}.`);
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
      recognitionRef.current = null;
      setPttError(`Could not start listening: ${String(err)}`);
    }
  };

  const stopListening = () => {
    recognitionRef.current?.stop();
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
        Hear Dot&apos;s replies read aloud, and talk to Dot with
        push-to-talk. Live conversation is not wired yet — see below.
      </p>
      {loadError && <p className="hint">{loadError}</p>}

      <h3>Read aloud — Live</h3>
      <p className="hint">
        Reads Dot&apos;s latest reply with your browser&apos;s built-in
        voice. No TTS engine runs on Dot&apos;s PC yet, so this uses the
        browser — the voice list below is what this browser offers.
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
      {!supportsSpeechSynthesis && (
        <p className="hint">
          This browser has no speech synthesis, so read-aloud is off.
        </p>
      )}
      {speakNote && <p className="hint">{speakNote}</p>}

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
      {pttError && <p className="hint">{pttError}</p>}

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

      <h3>Live conversation — Coming Soon</h3>
      <div className="voice-box">
        <div className="mic-big">Mic</div>
        <h3 style={{ fontSize: 17, marginBottom: 8 }}>
          Live conversation — Coming Soon
        </h3>
        <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 460, margin: "0 auto 16px" }}>
          Dot cannot hold a live spoken conversation yet: no ASR or TTS
          engine runs on the PC (the Nov 23 spike found 0 of 3 TTS
          engines work), and the live-mic test with Teji is still owed.
          The barge-in engine underneath is real
          {bargeInMs !== undefined
            ? ` — its stop decision measures ${bargeInMs.toFixed(1)} ms on test audio (target ≤ 200 ms)`
            : " — its measured latency loads above"}
          , but without a live mic path it cannot interrupt Dot yet.
        </p>
        <div className="row" style={{ justifyContent: "center" }}>
          <button type="button" className="btn" disabled>
            Live conversation — Coming Soon
          </button>
        </div>
      </div>
    </div>
  );
}
