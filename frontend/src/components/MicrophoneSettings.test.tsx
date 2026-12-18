import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MicrophoneSettings from "./MicrophoneSettings";
import { MICROPHONE_STORAGE_KEY } from "../voice/voiceInput";

const devices = [
  { deviceId: "mic-1", kind: "audioinput", label: "USB Mic", groupId: "g1" },
  { deviceId: "mic-2", kind: "audioinput", label: "Headset Mic", groupId: "g2" },
  { deviceId: "cam-1", kind: "videoinput", label: "Camera", groupId: "g3" },
];

function installMediaDevices(overrides: Record<string, unknown> = {}) {
  const mediaDevices = {
    enumerateDevices: vi.fn().mockResolvedValue(devices),
    getUserMedia: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    ...overrides,
  };
  Object.defineProperty(window.navigator, "mediaDevices", {
    value: mediaDevices,
    configurable: true,
  });
  return mediaDevices;
}

describe("MicrophoneSettings (VOICE V0 device management)", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => cleanup());

  it("lists microphones in English and saves the chosen one", async () => {
    installMediaDevices();
    render(<MicrophoneSettings />);
    const select = await screen.findByLabelText("Microphone");
    expect(screen.getByRole("option", { name: "System default" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "USB Mic" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Headset Mic" })).toBeTruthy();
    expect(screen.queryByRole("option", { name: "Camera" })).toBeNull();
    fireEvent.change(select, { target: { value: "mic-2" } });
    expect(window.localStorage.getItem(MICROPHONE_STORAGE_KEY)).toBe("mic-2");
    expect(
      screen.getByText(/local push-to-talk and live conversation/i),
    ).toBeTruthy();
  });

  it("a saved microphone that is gone falls back with a plain note", async () => {
    window.localStorage.setItem(MICROPHONE_STORAGE_KEY, "mic-gone");
    installMediaDevices();
    render(<MicrophoneSettings />);
    expect(
      await screen.findByText(/saved microphone is not connected/i),
    ).toBeTruthy();
    const select = screen.getByLabelText("Microphone") as HTMLSelectElement;
    expect(select.value).toBe("");
  });

  it("test microphone opens the chosen device with AEC + noise suppression", async () => {
    const track = {
      label: "Headset Mic",
      stop: vi.fn(),
      getSettings: () => ({
        sampleRate: 48000,
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
      }),
    };
    const stream = { getAudioTracks: () => [track], getTracks: () => [track] };
    const mediaDevices = installMediaDevices({
      getUserMedia: vi.fn().mockResolvedValue(stream),
    });
    window.localStorage.setItem(MICROPHONE_STORAGE_KEY, "mic-2");
    class FakeAudioContext {
      createMediaStreamSource() {
        return { connect: vi.fn(), disconnect: vi.fn() };
      }
      createAnalyser() {
        return {
          fftSize: 2048,
          getFloatTimeDomainData: (buf: Float32Array) => buf.fill(0.1),
        };
      }
      close() {
        return Promise.resolve();
      }
    }
    vi.stubGlobal("AudioContext", FakeAudioContext);
    render(<MicrophoneSettings />);
    await screen.findByLabelText("Microphone");
    fireEvent.click(screen.getByRole("button", { name: "Test microphone" }));
    expect(await screen.findByText(/Good level/i)).toBeTruthy();
    expect(mediaDevices.getUserMedia).toHaveBeenCalledWith(
      expect.objectContaining({
        audio: expect.objectContaining({
          deviceId: { exact: "mic-2" },
          echoCancellation: { ideal: true },
          noiseSuppression: { ideal: true },
        }),
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Stop test" }));
    expect(track.stop).toHaveBeenCalled();
    vi.unstubAllGlobals();
  });
});
