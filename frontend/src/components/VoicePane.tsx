/** Voice — PLANNED, Coming Soon. No voice engine runs on the PC
 * today, so the mic and speaker are disabled with a plain reason.
 * No waveform, no listening animation, no fake live state — ever. */
export default function VoicePane() {
  return (
    <div className="section-inner">
      <h2>Voice</h2>
      <p className="hint">Talk to Dot by mic and hear spoken replies.</p>
      <div className="voice-box">
        <div className="mic-big">Mic</div>
        <h3 style={{ fontSize: 17, marginBottom: 8 }}>Voice — Coming Soon</h3>
        <p style={{ color: "#5b6472", fontSize: 14, lineHeight: 1.6, maxWidth: 420, margin: "0 auto 16px" }}>
          No voice engine is running yet, so Dot cannot listen or speak
          today. The mic and speaker stay off until a real engine passes
          a live test with a human speaking into the mic.
        </p>
        <div className="row" style={{ justifyContent: "center" }}>
          <button type="button" className="btn" disabled>
            Mic — Soon
          </button>
          <button type="button" className="btn" disabled>
            Speaker — Soon
          </button>
        </div>
      </div>
    </div>
  );
}
