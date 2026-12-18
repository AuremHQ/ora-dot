import { describe, expect, it } from "vitest";
import {
  MAX_NO_SPEECH_RETRIES,
  dictationErrorMessage,
  dictationLang,
  shouldRetryDictation,
} from "./dictation";

describe("dictation no-speech fix", () => {
  it("retries no-speech instead of dying on the first silence", () => {
    expect(MAX_NO_SPEECH_RETRIES).toBeGreaterThanOrEqual(2);
    expect(shouldRetryDictation("no-speech", 0, false, false)).toBe(true);
    expect(shouldRetryDictation("no-speech", 1, false, false)).toBe(true);
    expect(
      shouldRetryDictation("no-speech", MAX_NO_SPEECH_RETRIES, false, false),
    ).toBe(false);
  });

  it("never retries after final text, user stop, or a hard error", () => {
    expect(shouldRetryDictation("no-speech", 0, true, false)).toBe(false);
    expect(shouldRetryDictation("no-speech", 0, false, true)).toBe(false);
    expect(shouldRetryDictation("not-allowed", 0, false, false)).toBe(false);
    expect(shouldRetryDictation("audio-capture", 0, false, false)).toBe(false);
  });

  it("explains no-speech in clear Hinglish with a retry step", () => {
    const msg = dictationErrorMessage("no-speech");
    expect(msg).toContain("Awaaz nahi mili");
    expect(msg).toContain("Dobara try karo");
    expect(msg).not.toContain("Dictation failed");
  });

  it("explains mic permission and missing mic in Hinglish", () => {
    expect(dictationErrorMessage("not-allowed")).toContain("Mic blocked");
    expect(dictationErrorMessage("service-not-allowed")).toContain(
      "Mic blocked",
    );
    expect(dictationErrorMessage("audio-capture")).toContain("Mic nahi mila");
    expect(dictationErrorMessage("aborted")).toBe("");
  });

  it("maps Hinglish/Hindi/Punjabi settings to a browser ASR lang", () => {
    expect(dictationLang("hinglish")).toBe("hi-IN");
    expect(dictationLang("hi")).toBe("hi-IN");
    expect(dictationLang("pa")).toBe("pa-IN");
    expect(dictationLang("en")).toBe("en-IN");
    expect(dictationLang("hi-IN")).toBe("hi-IN");
    expect(dictationLang("en-IN")).toBe("en-IN");
    expect(dictationLang(undefined)).toBe("en-IN");
    expect(dictationLang("")).toBe("en-IN");
  });
});
