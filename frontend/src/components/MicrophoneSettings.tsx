/** Microphone device management (VOICE V0): choose the input
 * device, see it refresh when devices plug/unplug, and test the
 * level against the loudness targets before talking to Dot.
 *
 * The choice is stored in this browser (device ids mean nothing
 * in another browser) and applies to local push-to-talk and the
 * live conversation. Browser dictation uses the browser's own
 * default microphone — the Web Speech API does not accept a
 * device choice, and this pane says so instead of pretending.
 *
 * Colours untouched: existing hint / row / btn / form classes only.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  LOUDNESS_TARGETS,
  describeMicrophoneTrack,
  listMicrophones,
  loadStoredMicrophoneId,
  loudnessVerdict,
  measureLevel,
  openMicrophone,
  resolveMicrophoneSelection,
  saveStoredMicrophoneId,
  type MicrophoneInfo,
} from "../voice/voiceInput";

export default function MicrophoneSettings() {
  const [microphones, setMicrophones] = useState<MicrophoneInfo[]>([]);
  const [selected, setSelected] = useState(() => loadStoredMicrophoneId());
  const [note, setNote] = useState("");
  const [testing, setTesting] = useState(false);
  const [verdict, setVerdict] = useState("");
  const [levelText, setLevelText] = useState("");
  const streamRef = useRef<MediaStream | null>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const timerRef = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    if (!navigator.mediaDevices?.enumerateDevices) {
      setNote("This browser cannot list microphones.");
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      setMicrophones(listMicrophones(devices));
      const stored = loadStoredMicrophoneId();
      const resolved = resolveMicrophoneSelection(devices, stored);
      setSelected(resolved.deviceId);
      if (resolved.fellBack) {
        saveStoredMicrophoneId("");
        setNote(
          "Your saved microphone is not connected, so Dot will use the system default. Pick another microphone above if you want a different one.",
        );
      }
    } catch {
      setNote("Could not list microphones in this browser.");
    }
  }, []);

  useEffect(() => {
    void refresh();
    const mediaDevices = navigator.mediaDevices;
    if (!mediaDevices?.addEventListener) return;
    const onChange = () => void refresh();
    mediaDevices.addEventListener("devicechange", onChange);
    return () => mediaDevices.removeEventListener("devicechange", onChange);
  }, [refresh]);

  const stopTest = useCallback(() => {
    if (timerRef.current !== null) window.clearInterval(timerRef.current);
    timerRef.current = null;
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    void ctxRef.current?.close().catch(() => undefined);
    ctxRef.current = null;
    setTesting(false);
  }, []);

  useEffect(() => stopTest, [stopTest]);

  const choose = (deviceId: string) => {
    setSelected(deviceId);
    saveStoredMicrophoneId(deviceId);
    setNote(
      deviceId
        ? "Microphone saved for this browser."
        : "Dot will use the system default microphone.",
    );
  };

  const startTest = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      setVerdict("This browser cannot open the microphone here.");
      return;
    }
    setVerdict("");
    setLevelText("");
    try {
      const opened = await openMicrophone(navigator.mediaDevices, selected);
      if (opened.fellBack) {
        setSelected("");
        saveStoredMicrophoneId("");
        setNote(
          "Your saved microphone is not connected, so the system default was used for this test.",
        );
      }
      streamRef.current = opened.stream;
      const track = opened.stream.getAudioTracks()[0];
      if (track) setNote(`Using: ${describeMicrophoneTrack(track)}`);
      const ctx = new AudioContext();
      ctxRef.current = ctx;
      const source = ctx.createMediaStreamSource(opened.stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 2048;
      source.connect(analyser);
      const buffer = new Float32Array(analyser.fftSize);
      const sample = () => {
        analyser.getFloatTimeDomainData(buffer);
        const level = measureLevel(buffer);
        setVerdict(loudnessVerdict(level.rmsDbfs, level.peakDbfs).message);
        setLevelText(
          `Level ${level.rmsDbfs.toFixed(0)} dB, peak ${level.peakDbfs.toFixed(0)} dB (target ${LOUDNESS_TARGETS.targetRmsDbfs} dB).`,
        );
      };
      sample();
      timerRef.current = window.setInterval(sample, 250);
      setTesting(true);
      // Names become visible after permission; refresh the list.
      void refresh();
    } catch (err) {
      const name = (err as { name?: string } | null)?.name ?? "";
      setVerdict(
        name === "NotAllowedError"
          ? "Microphone blocked — allow microphone access for this page, then try again."
          : `Could not open the microphone: ${String(err)}`,
      );
      stopTest();
    }
  };

  const namesHidden = microphones.some((mic) =>
    /^Microphone \d+$/.test(mic.label),
  );

  return (
    <>
      <h3>Microphone</h3>
      <p className="hint">
        Choose the microphone for local push-to-talk and live
        conversation. Browser dictation always uses the browser&apos;s
        own default microphone. Echo cancellation and the
        browser&apos;s noise suppression run first, then Dot turns a
        quiet voice up to a clear level — no extra model download.
      </p>
      <div className="form">
        <label>
          Microphone
          <select
            value={selected}
            onChange={(event) => choose(event.target.value)}
          >
            <option value="">System default</option>
            {microphones.map((mic) => (
              <option key={mic.deviceId} value={mic.deviceId}>
                {mic.label}
              </option>
            ))}
          </select>
        </label>
        <div className="row">
          <button type="button" className="btn" onClick={() => void refresh()}>
            Refresh list
          </button>
          {testing ? (
            <button type="button" className="btn primary" onClick={stopTest}>
              Stop test
            </button>
          ) : (
            <button
              type="button"
              className="btn primary"
              onClick={() => void startTest()}
            >
              Test microphone
            </button>
          )}
        </div>
      </div>
      {namesHidden && (
        <p className="hint">
          Microphone names appear after you allow microphone access
          once — use Test microphone, then Refresh list.
        </p>
      )}
      {note && <p className="hint">{note}</p>}
      {verdict && (
        <p className="hint" role="status">
          {verdict}
        </p>
      )}
      {levelText && <p className="hint">{levelText}</p>}
    </>
  );
}
