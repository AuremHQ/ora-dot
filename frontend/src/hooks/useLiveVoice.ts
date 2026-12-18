/** Shared live-voice loop (lane I): one mic -> WebSocket -> agent turn
 * -> TTS audio conversation, used by the Voice pane AND the chat
 * composer. The mic opens only when the user taps Start — never on
 * page load, never in the background. Audio stays on this PC: the
 * socket talks to Dot's own backend, which uses local STT/TTS
 * engines only (no engine installed = Start stays disabled, and the
 * hook reports why instead of faking it).
 *
 * Barge-in: while Dot speaks, mic frames keep flowing to the
 * backend gate; on a trip the backend cancels the run and the hook
 * stops playback at once. End / mute / Type instead are the
 * caller's buttons — the hook only exposes the actions.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type VoiceLiveStatus,
} from "../api/client";
import {
  loadStoredMicrophoneId,
  micWorkletSource,
  openMicrophone,
} from "../voice/voiceInput";
import {
  BargeInGate,
  EchoGuard,
  verifyEchoCancellation,
  type EchoCancellationProof,
} from "../voice/echoGuard";

/* AudioWorklet processor: the VOICE V0 order contract (AEC ->
 * denoise stub -> AGC -> normalize -> 16 kHz mono -> VAD -> STT)
 * from voice/voiceInput.ts, so live capture and local
 * push-to-talk share one pipeline and one set of loudness
 * targets. Posts exact 20 ms PCM16 frames plus level taps. */
const MIC_WORKLET_SOURCE = micWorkletSource();

export type LiveVoiceState =
  | "off"
  | "connecting"
  | "live"
  | "listening"
  | "thinking"
  | "speaking"
  | "confirming";

export interface UseLiveVoiceOptions {
  /** The open chat conversation, so spoken turns land in the same
   * thread as text (spoken replies appear as text in the thread). */
  conversationId: string | null;
  onConversationId?: (id: string) => void;
  /** A finished user utterance (heard by STT). */
  onTranscript?: (text: string) => void;
  /** Dot's spoken reply (also saved as text in the thread). */
  onReply?: (text: string, conversationId?: string) => void;
  /** One turn's measured latency (utterance-end -> first audio). */
  onTurnLatency?: (latency: Record<string, unknown>) => void;
}

export interface UseLiveVoice {
  status: VoiceLiveStatus | null;
  state: LiveVoiceState;
  transcript: string;
  reply: string;
  note: string;
  error: string;
  muted: boolean;
  /** V1: browser echoCancellation read back via getSettings()
   * (null until the mic has opened once). */
  echoProof: EchoCancellationProof | null;
  /** V1 fail-safe: false until a 10-minute soak with 0 false
   * stops is on record — Dot never stops itself while false. */
  bargeInEnabled: boolean;
  /** V6 gaps choreography: last choreo event kind (backchannel,
   * thinking_filler, followup_open, presence_paused, repair,
   * speech_stopped, turn_yield, ...), "" before the first. */
  choreoKind: string;
  /** Fill element of the live level meter (width set directly).
   * Attach with ref={setLevelFill} (a callback ref — React 19's
   * useRef().current is read-only, so the element lives in a plain
   * mutable holder inside the hook). */
  setLevelFill: (el: HTMLDivElement | null) => void;
  start: () => Promise<void>;
  end: () => void;
  toggleMute: () => Promise<void>;
  refreshStatus: () => void;
}

/** Short soft chime (no audio asset): live session connected, and
 * Dot starting to speak. */
function chime(ctx: AudioContext) {
  try {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = 880;
    osc.type = "sine";
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.15);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.16);
  } catch {
    /* a failed chime must never break the conversation */
  }
}

export function useLiveVoice(options: UseLiveVoiceOptions): UseLiveVoice {
  const [status, setStatus] = useState<VoiceLiveStatus | null>(null);
  const [state, setState] = useState<LiveVoiceState>("off");
  const [transcript, setTranscript] = useState("");
  const [reply, setReply] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [muted, setMuted] = useState(false);
  const [choreoKind, setChoreoKind] = useState("");
  const [echoProof, setEchoProof] = useState<EchoCancellationProof | null>(
    null,
  );
  // V1 ECHO + BARGE-IN: reference-correlation guard fed with Dot's
  // own TTS audio. The barge-in gate starts OFF (no soak result is
  // stored yet); it can only be constructed enabled from a proven
  // 10-minute, 0-false-stop soak. Echo frames are silenced before
  // they reach the socket either way.
  const echoGuardRef = useRef(new EchoGuard());
  const bargeGateRef = useRef(new BargeInGate());
  const speakingRef = useRef(false);
  const levelEl = useRef<{ el: HTMLDivElement | null }>({ el: null });
  const setLevelFill = useCallback((el: HTMLDivElement | null) => {
    levelEl.current.el = el;
  }, []);

  const socketRef = useRef<WebSocket | null>(null);
  const micRef = useRef<MediaStream | null>(null);
  const audioRef = useRef<AudioContext | null>(null);
  const micNodeRef = useRef<{
    source: MediaStreamAudioSourceNode;
    node: AudioWorkletNode;
  } | null>(null);
  const sourcesRef = useRef<AudioBufferSourceNode[]>([]);
  const nextPlayRef = useRef(0);
  const mutedRef = useRef(false);
  const optionsRef = useRef(options);
  optionsRef.current = options;

  const refreshStatus = useCallback(() => {
    api.voice
      .liveStatus()
      .then(setStatus)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    refreshStatus();
  }, [refreshStatus]);

  const stopPlaybackRef = useRef<() => void>(() => undefined);
  const stopPlayback = useCallback(() => {
    for (const source of sourcesRef.current) {
      try {
        source.stop();
      } catch {
        /* already stopped */
      }
    }
    sourcesRef.current = [];
    nextPlayRef.current = 0;
  }, []);
  stopPlaybackRef.current = stopPlayback;

  const stopMeter = useCallback(() => {
    if (levelEl.current.el) levelEl.current.el.style.width = "0%";
  }, []);

  /** Level meter from the worklet tap: the level AFTER AGC +
   * normalize, i.e. what VAD/STT actually receive — a weak voice
   * that was amplified shows at its true sent level. */
  const showLevel = useCallback((rmsDbfs: number) => {
    if (!levelEl.current.el) return;
    const pct = Math.max(0, Math.min(100, ((rmsDbfs + 50) / 40) * 100));
    levelEl.current.el.style.width = `${Math.round(pct)}%`;
  }, []);

  /** Open the mic and wire it to the socket. Separate from start()
   * so mute can re-open it without reconnecting the session. */
  const startMic = useCallback(async () => {
    const ctx = audioRef.current;
    const socket = socketRef.current;
    if (!ctx || !socket) return false;
    if (!navigator.mediaDevices?.getUserMedia) return false;
    let stream: MediaStream;
    try {
      // Chosen microphone + AEC / noise-suppression constraints;
      // a vanished device falls back to the system default.
      const opened = await openMicrophone(
        navigator.mediaDevices,
        loadStoredMicrophoneId(),
      );
      stream = opened.stream;
      const track = stream.getAudioTracks()[0];
      if (track) setEchoProof(verifyEchoCancellation(track));
    } catch {
      return false;
    }
    micRef.current = stream;
    try {
      const blob = new Blob([MIC_WORKLET_SOURCE], {
        type: "application/javascript",
      });
      const url = URL.createObjectURL(blob);
      await ctx.audioWorklet.addModule(url);
      URL.revokeObjectURL(url);
      const source = ctx.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(ctx, "mic-capture");
      node.port.onmessage = (
        event: MessageEvent<{
          pcm: Int16Array;
          rmsDbfs: number;
          peakDbfs: number;
          gainDb: number;
        }>,
      ) => {
        showLevel(event.data.rmsDbfs);
        if (mutedRef.current) return;
        const s = socketRef.current;
        if (!s || s.readyState !== WebSocket.OPEN) return;
        // V1 stage 2: is this frame Dot's own voice coming back?
        const floats = new Float32Array(event.data.pcm.length);
        for (let i = 0; i < floats.length; i += 1) {
          floats[i] = (event.data.pcm[i] ?? 0) / 32768;
        }
        const verdict = echoGuardRef.current.processFrame(floats, {
          dotSpeaking: speakingRef.current,
        });
        if (
          bargeGateRef.current.observe(verdict.bargeCandidate)
        ) {
          stopPlaybackRef.current();
          setNote("You interrupted Dot — listening to what you said…");
        }
        // Echo is silenced (timing kept); anything else flows on
        // exactly as before, Hinglish recognition untouched.
        s.send(
          verdict.isEcho
            ? new Int16Array(event.data.pcm.length).buffer
            : event.data.pcm.buffer,
        );
      };
      source.connect(node);
      micNodeRef.current = { source, node };
      return true;
    } catch {
      stream.getTracks().forEach((t) => t.stop());
      micRef.current = null;
      return false;
    }
  }, [showLevel]);

  const stopMic = useCallback(() => {
    stopMeter();
    micNodeRef.current?.source.disconnect();
    micNodeRef.current = null;
    micRef.current?.getTracks().forEach((t) => t.stop());
    micRef.current = null;
  }, [stopMeter]);

  const playAudio = useCallback((dataB64: string) => {
    const ctx = audioRef.current;
    if (!ctx) return;
    const binary = atob(dataB64);
    const pcm = new Int16Array(binary.length / 2);
    for (let i = 0; i < pcm.length; i++) {
      pcm[i] = binary.charCodeAt(i * 2) | (binary.charCodeAt(i * 2 + 1) << 8);
    }
    const floats = new Float32Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) floats[i] = pcm[i] / 32768;
    // V1: Dot's own voice is the echo reference signal.
    echoGuardRef.current.feedReference(floats);
    const buffer = ctx.createBuffer(1, floats.length, 16000);
    buffer.copyToChannel(floats, 0);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    const startAt = Math.max(ctx.currentTime, nextPlayRef.current);
    source.start(startAt);
    nextPlayRef.current = startAt + buffer.duration;
    sourcesRef.current.push(source);
    source.onended = () => {
      sourcesRef.current = sourcesRef.current.filter((s) => s !== source);
    };
  }, []);

  const end = useCallback(() => {
    const socket = socketRef.current;
    if (socket && socket.readyState === WebSocket.OPEN) {
      try {
        socket.send(JSON.stringify({ type: "stop" }));
      } catch {
        /* closing anyway */
      }
    }
    socket?.close();
    socketRef.current = null;
    stopMic();
    stopPlayback();
    void audioRef.current?.close().catch(() => undefined);
    audioRef.current = null;
    mutedRef.current = false;
    setMuted(false);
    setState("off");
    setNote("Live conversation ended.");
  }, [stopMic, stopPlayback]);

  // Stop the mic + socket when the owner unmounts mid-conversation.
  useEffect(() => {
    return () => {
      socketRef.current?.close();
      micRef.current?.getTracks().forEach((t) => t.stop());
      void audioRef.current?.close().catch(() => undefined);
    };
  }, []);

  const start = useCallback(async () => {
    if (socketRef.current || !status?.engine_available) return;
    setError("");
    setNote("");
    setTranscript("");
    setReply("");
    setState("connecting");
    if (!navigator.mediaDevices?.getUserMedia) {
      setError(
        "This browser cannot open the microphone here — live conversation needs mic access.",
      );
      setState("off");
      return;
    }
    const ctx = new AudioContext({ sampleRate: 48000 });
    audioRef.current = ctx;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const conversation = optionsRef.current.conversationId;
    const query = conversation
      ? `?conversation_id=${encodeURIComponent(conversation)}`
      : "";
    const socket = new WebSocket(
      `${proto}//${window.location.host}/api/voice/live${query}`,
    );
    socketRef.current = socket;
    socket.onopen = () => {
      setState("live");
      chime(ctx);
    };
    socket.onclose = () => {
      socketRef.current = null;
      setState("off");
      setNote((n) => n || "Live conversation ended.");
      stopMic();
      stopPlayback();
    };
    socket.onerror = () => {
      setError(
        "Live conversation connection failed — the backend may have restarted. Try again.",
      );
    };
    socket.onmessage = (event: MessageEvent<string>) => {
      let data: { type: string; [key: string]: unknown };
      try {
        data = JSON.parse(event.data) as {
          type: string;
          [key: string]: unknown;
        };
      } catch {
        return;
      }
      const opts = optionsRef.current;
      if (data.type === "hello" && data.engine_available === false) {
        setError(
          String(data.error ?? "Live conversation is not available."),
        );
        setState("off");
        socket.close();
        return;
      }
      if (data.type === "state") {
        const next = String(data.state ?? "live") as LiveVoiceState;
        speakingRef.current = next === "speaking";
        setState(next);
        if (next === "speaking") chime(ctx);
      } else if (data.type === "transcript") {
        const text = String(data.text ?? "");
        setTranscript(text);
        opts.onTranscript?.(text);
      } else if (data.type === "reply_text") {
        const text = String(data.text ?? "");
        setReply(text);
        setNote("");
        const cid =
          typeof data.conversation_id === "string"
            ? data.conversation_id
            : undefined;
        if (cid) opts.onConversationId?.(cid);
        opts.onReply?.(text, cid);
      } else if (data.type === "audio") {
        playAudio(String(data.data_b64 ?? ""));
      } else if (data.type === "stopped") {
        stopPlayback();
        setNote("You interrupted Dot — listening to what you said…");
      } else if (data.type === "confirm_result") {
        setNote(
          data.confirmed
            ? "Got it — answering what you said."
            : "That was not an interrupt — Dot is continuing.",
        );
      } else if (data.type === "resumed") {
        setNote("Dot is continuing the reply.");
      } else if (data.type === "voice_choreo") {
        // V6 gaps choreography: timing cues only — note text badalta
        // hai, colours/layout untouched. Filler/backchannel ki asal
        // awaaz TTS lane se aayegi; yahan cue dikhta hai.
        const kind = String(data.kind ?? "");
        setChoreoKind(kind);
        const detail = String(data.detail ?? "");
        if (kind === "thinking_filler" || kind === "backchannel") {
          if (detail) setNote(detail + "…");
        } else if (kind === "followup_open") {
          setNote("Bol sakte ho — follow-up window khula hai.");
        } else if (kind === "presence_paused") {
          stopPlayback();
          setNote("Pause — wapas aane par yahin se chalega.");
        } else if (kind === "presence_resumed") {
          setNote("Wapas aa gaye — sun raha hu.");
        } else if (kind === "speech_stopped") {
          stopPlayback();
          setNote("Bolna ruka, kaam chal raha hai — bolo.");
        } else if (kind === "repair" && detail) {
          setNote(detail);
        }
      } else if (data.type === "voice_rhythm") {
        // Rhythm plan (300-800ms pauses) TTS scheduling ke liye hai;
        // UI par kuch nahi badalta.
      } else if (data.type === "turn_latency") {
        opts.onTurnLatency?.(
          (data.latency ?? {}) as Record<string, unknown>,
        );
      } else if (data.type === "error") {
        setError(String(data.detail ?? "Voice turn failed."));
        if (typeof data.reply_text === "string" && data.reply_text) {
          // TTS failed but the reply text already reached the thread
          // via the earlier reply_text event — show it here, do NOT
          // call onReply again or the thread gets it twice.
          setReply(data.reply_text);
        }
      }
    };
    const micOk = await startMic();
    if (!micOk) {
      socket.close();
      socketRef.current = null;
      void ctx.close().catch(() => undefined);
      audioRef.current = null;
      setError(
        "Mic blocked — allow microphone access for this page, then try again.",
      );
      setState("off");
    }
  }, [status, startMic, stopMic, stopPlayback, playAudio]);

  const toggleMute = useCallback(async () => {
    if (mutedRef.current) {
      // Unmute: re-open the mic into the live session.
      mutedRef.current = false;
      setMuted(false);
      if (socketRef.current) {
        const ok = await startMic();
        if (!ok) {
          mutedRef.current = true;
          setMuted(true);
          setError(
            "Mic blocked — allow microphone access for this page, then try again.",
          );
        }
      }
    } else {
      // Mute: stop the mic tracks for real — the OS mic indicator
      // goes off, not just the frames.
      mutedRef.current = true;
      setMuted(true);
      stopMic();
    }
  }, [startMic, stopMic]);

  return {
    status,
    state,
    transcript,
    reply,
    note,
    error,
    muted,
    echoProof,
    bargeInEnabled: bargeGateRef.current.enabled,
    choreoKind,
    setLevelFill,
    start,
    end,
    toggleMute,
    refreshStatus,
  };
}
