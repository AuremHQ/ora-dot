/** Media Studio — PLANNED, not built. The slots are designed and
 * labelled honestly; no media engine runs here. Phase 2 builds the
 * engine (FFmpeg + local image/banner pipeline). Nothing on this
 * screen saves, sends, or generates anything yet. */
const SLOTS = [
  {
    title: "Banners & Social Graphics",
    body: "YouTube / Instagram / LinkedIn banners, thumbnails, and ad creatives from a plain prompt.",
  },
  {
    title: "Image Generation & Editing",
    body: "Generate images, remove backgrounds, resize, upscale, and batch-edit photos on this PC.",
  },
  {
    title: "Video Editing & Reels",
    body: "Trim clips, merge videos, add subtitles/captions, resize for Reels/Shorts, extract clips.",
  },
  {
    title: "Audio & Voice",
    body: "Clean background noise, convert formats, trim podcasts. Real-time voice chat stays Coming Soon until a live mic test passes.",
  },
  {
    title: "Document & Deck Polish",
    body: "Turn raw notes/proposals into clean PDFs, summaries, or comparison tables.",
  },
];

export default function StudioPane() {
  return (
    <div className="section-inner">
      <h2>Media Studio</h2>
      <p className="hint">
        Banners, images, video, and audio — all on this PC, nothing leaves
        it.
      </p>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> Media Studio is not built yet.
        These slots show what is coming in Phase 2. Nothing here is
        saved, sent, or generated.
      </div>
      {SLOTS.map((s) => (
        <div key={s.title} className="card">
          <b>{s.title}</b>
          <span className="badge proposed">PLANNED</span>
          <small>{s.body}</small>
        </div>
      ))}
    </div>
  );
}
