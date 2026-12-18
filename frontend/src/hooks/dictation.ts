/** Shared browser-dictation helpers (composer mic + Voice pane PTT).
 *
 * Root of the "Dictation failed: no-speech" dead end (2026-12-17):
 * dictation is the browser Web Speech API with continuous=false.
 * Chrome fires `no-speech` after a few seconds of silence — that
 * timeout is the browser's, it cannot be configured — and the old
 * code treated the first silence as a terminal raw English error.
 * Fix: auto-restart on no-speech (extends the listening window),
 * clear Hinglish messages, and a manual retry after that.
 */

/** Extra listening windows after the first no-speech. */
export const MAX_NO_SPEECH_RETRIES = 2;

/** Browser ASR language for a stored voice setting. Reply language
 * "hinglish"/"hi" is not a valid recognition lang — map it to
 * hi-IN so Hindi/Hinglish speech is actually listened for. */
export function dictationLang(setting: string | undefined | null): string {
  const v = (setting ?? "").trim();
  if (!v) return "en-IN";
  const lower = v.toLowerCase();
  if (lower === "hinglish" || lower === "hi") return "hi-IN";
  if (lower === "pa") return "pa-IN";
  if (lower === "en") return "en-IN";
  return v;
}

/** Only silence retries — never after final text, a user stop, or
 * a hard error (permission / missing mic would fail identically). */
export function shouldRetryDictation(
  error: string,
  attempt: number,
  gotFinal: boolean,
  userStopped: boolean,
): boolean {
  return (
    error === "no-speech" &&
    attempt < MAX_NO_SPEECH_RETRIES &&
    !gotFinal &&
    !userStopped
  );
}

/** Clear Hinglish error + next step. "" = show nothing (aborted). */
export function dictationErrorMessage(error: string): string {
  switch (error) {
    case "aborted":
      return "";
    case "no-speech":
      return (
        "Awaaz nahi mili — mic ke paas bolke Dobara try karo. " +
        "Agar phir bhi na sune, browser me sahi mic selected hai " +
        "ya nahi check karo."
      );
    case "not-allowed":
    case "service-not-allowed":
      return (
        "Mic blocked hai — browser ke address bar se is page ko " +
        "microphone allow karo, phir Dobara try karo."
      );
    case "audio-capture":
      return (
        "Mic nahi mila — mic connected hai ya nahi check karo, " +
        "phir Dobara try karo."
      );
    case "network":
      return (
        "Browser ki speech service tak nahi pahuncha — internet " +
        "check karke Dobara try karo."
      );
    case "language-not-supported":
      return (
        "Ye ASR language browser support nahi karta — Settings / " +
        "Voice me Hindi ya English (India) chuno, phir Dobara try karo."
      );
    default:
      return `Dictation ruk gaya (${error}) — Dobara try karo.`;
  }
}
