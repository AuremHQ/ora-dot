import { useState } from "react";
import { api, type MediaResult } from "../api/client";
import FileCard from "./FileCard";

/** Media Studio — LIVE (Phase 2, wired to /api/media/*).
 *
 * Banners are pure-Python SVG (no FFmpeg, no model, no network).
 * Image resize, video trim / 9:16 crop, and audio trim run local
 * FFmpeg — when FFmpeg is missing on the PC the backend says so and
 * the pane shows that error as-is instead of pretending the job ran.
 * Every job runs only because the user asked for that exact job, and
 * the output lands in the app's local media folder. */

const PRESETS = ["youtube", "instagram", "linkedin", "thumbnail"] as const;

function JobResult({ label, result }: { label: string; result: MediaResult }) {
  if (!result.ok) {
    return (
      <p className="hint">
        <b>{label} failed:</b> {result.error || "unknown error"}
      </p>
    );
  }
  if (!result.path) {
    return (
      <p className="hint">
        <b>{label} done.</b>
        {result.width && result.height
          ? ` (${result.width}x${result.height})`
          : ""}
        {result.format ? ` — ${result.format}` : ""}
      </p>
    );
  }
  // Spec 5b: a media output is a file card (name, size, Download,
  // Open) — not a bare path as text.
  return (
    <div>
      <p className="hint">
        <b>{label} done.</b>
        {result.width && result.height
          ? ` (${result.width}x${result.height})`
          : ""}
        {result.format ? ` — ${result.format}` : ""}
      </p>
      <FileCard
        name={result.path.split(/[\\/]/).pop() || result.path}
        path={result.path}
      />
    </div>
  );
}

export default function StudioPane() {
  // Banner.
  const [title, setTitle] = useState("");
  const [preset, setPreset] = useState<string>("youtube");
  const [subtitle, setSubtitle] = useState("");
  const [bannerResult, setBannerResult] = useState<MediaResult | null>(null);
  // Image resize.
  const [imagePath, setImagePath] = useState("");
  const [imageWidth, setImageWidth] = useState("1080");
  const [imageHeight, setImageHeight] = useState("1080");
  const [imageResult, setImageResult] = useState<MediaResult | null>(null);
  // Video trim.
  const [videoPath, setVideoPath] = useState("");
  const [trimStart, setTrimStart] = useState("0");
  const [trimDuration, setTrimDuration] = useState("30");
  const [trimResult, setTrimResult] = useState<MediaResult | null>(null);
  // Video vertical.
  const [verticalPath, setVerticalPath] = useState("");
  const [verticalResult, setVerticalResult] = useState<MediaResult | null>(null);
  // Audio trim.
  const [audioPath, setAudioPath] = useState("");
  const [audioStart, setAudioStart] = useState("0");
  const [audioDuration, setAudioDuration] = useState("60");
  const [audioFade, setAudioFade] = useState("0");
  const [audioResult, setAudioResult] = useState<MediaResult | null>(null);

  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function run(
    key: string,
    job: () => Promise<MediaResult>,
    setResult: (r: MediaResult) => void,
  ) {
    setError("");
    setBusy(key);
    try {
      setResult(await job());
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="section-inner">
      <h2>Media Studio</h2>
      <p className="hint">
        Banners, images, video, and audio — all on this PC, nothing leaves
        it. Outputs land in the app&apos;s local media folder.
      </p>
      <div className="card">
        <b>Banners &amp; Social Graphics</b>
        <span className="badge ok">LIVE</span>
        <small>
          YouTube / Instagram / LinkedIn banners and thumbnails from a plain
          title. No model, no network — a local SVG template.
        </small>
        <div className="form row">
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Banner title, e.g. Aurem Loop"
            aria-label="Banner title"
          />
          <select
            value={preset}
            onChange={(e) => setPreset(e.target.value)}
            aria-label="Banner preset"
          >
            {PRESETS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
          <input
            value={subtitle}
            onChange={(e) => setSubtitle(e.target.value)}
            placeholder="Subtitle (optional)"
            aria-label="Banner subtitle"
          />
          <button
            disabled={busy !== "" || !title.trim()}
            onClick={() =>
              run("banner", () => api.media.banner(title, preset, subtitle), setBannerResult)
            }
          >
            {busy === "banner" ? "Creating…" : "Create banner"}
          </button>
        </div>
        {bannerResult && <JobResult label="Banner" result={bannerResult} />}
      </div>

      <div className="card">
        <b>Image Generation &amp; Editing</b>
        <span className="badge ok">LIVE</span>
        <small>
          Resize a photo on this PC (FFmpeg). Give the file path and the
          target size in pixels.
        </small>
        <div className="form row">
          <input
            value={imagePath}
            onChange={(e) => setImagePath(e.target.value)}
            placeholder="Image path, e.g. C:\Users\Teji\Pictures\photo.png"
            aria-label="Image path"
          />
          <input
            value={imageWidth}
            onChange={(e) => setImageWidth(e.target.value)}
            placeholder="Width"
            aria-label="Target width"
          />
          <input
            value={imageHeight}
            onChange={(e) => setImageHeight(e.target.value)}
            placeholder="Height"
            aria-label="Target height"
          />
          <button
            disabled={busy !== "" || !imagePath.trim()}
            onClick={() =>
              run(
                "image",
                () =>
                  api.media.imageResize(
                    imagePath,
                    Number(imageWidth),
                    Number(imageHeight),
                  ),
                setImageResult,
              )
            }
          >
            {busy === "image" ? "Resizing…" : "Resize image"}
          </button>
        </div>
        {imageResult && <JobResult label="Resize" result={imageResult} />}
      </div>

      <div className="card">
        <b>Video Editing &amp; Reels</b>
        <span className="badge ok">LIVE</span>
        <small>
          Trim a clip, or crop it to vertical 9:16 (720x1280) for
          Reels/Shorts. Both run local FFmpeg.
        </small>
        <div className="form row">
          <input
            value={videoPath}
            onChange={(e) => setVideoPath(e.target.value)}
            placeholder="Video path, e.g. C:\Users\Teji\Videos\clip.mp4"
            aria-label="Video path"
          />
          <input
            value={trimStart}
            onChange={(e) => setTrimStart(e.target.value)}
            placeholder="Start (seconds)"
            aria-label="Trim start seconds"
          />
          <input
            value={trimDuration}
            onChange={(e) => setTrimDuration(e.target.value)}
            placeholder="Duration (seconds)"
            aria-label="Trim duration seconds"
          />
          <button
            disabled={busy !== "" || !videoPath.trim()}
            onClick={() =>
              run(
                "trim",
                () => api.media.videoTrim(videoPath, Number(trimStart), Number(trimDuration)),
                setTrimResult,
              )
            }
          >
            {busy === "trim" ? "Trimming…" : "Trim video"}
          </button>
        </div>
        {trimResult && <JobResult label="Trim" result={trimResult} />}
        <div className="form row">
          <input
            value={verticalPath}
            onChange={(e) => setVerticalPath(e.target.value)}
            placeholder="Video path for the 9:16 crop"
            aria-label="Vertical crop video path"
          />
          <button
            disabled={busy !== "" || !verticalPath.trim()}
            onClick={() =>
              run(
                "vertical",
                () => api.media.videoVertical(verticalPath),
                setVerticalResult,
              )
            }
          >
            {busy === "vertical" ? "Cropping…" : "Crop to 9:16 Reel size"}
          </button>
        </div>
        {verticalResult && <JobResult label="9:16 crop" result={verticalResult} />}
      </div>

      <div className="card">
        <b>Audio &amp; Voice</b>
        <span className="badge ok">LIVE</span>
        <small>
          Trim an audio file, with an optional fade-out at the end. Local
          FFmpeg. Real-time voice chat stays Coming Soon until a live mic
          test passes.
        </small>
        <div className="form row">
          <input
            value={audioPath}
            onChange={(e) => setAudioPath(e.target.value)}
            placeholder="Audio path, e.g. C:\Users\Teji\Music\podcast.wav"
            aria-label="Audio path"
          />
          <input
            value={audioStart}
            onChange={(e) => setAudioStart(e.target.value)}
            placeholder="Start (seconds)"
            aria-label="Audio trim start seconds"
          />
          <input
            value={audioDuration}
            onChange={(e) => setAudioDuration(e.target.value)}
            placeholder="Duration (seconds)"
            aria-label="Audio trim duration seconds"
          />
          <input
            value={audioFade}
            onChange={(e) => setAudioFade(e.target.value)}
            placeholder="Fade-out (seconds, optional)"
            aria-label="Audio fade-out seconds"
          />
          <button
            disabled={busy !== "" || !audioPath.trim()}
            onClick={() =>
              run(
                "audio",
                () =>
                  api.media.audioTrim(
                    audioPath,
                    Number(audioStart),
                    Number(audioDuration),
                    Number(audioFade) || 0,
                  ),
                setAudioResult,
              )
            }
          >
            {busy === "audio" ? "Trimming…" : "Trim audio"}
          </button>
        </div>
        {audioResult && <JobResult label="Audio trim" result={audioResult} />}
      </div>

      <div className="card">
        <b>Document &amp; Deck Polish</b>
        <span className="badge ok">LIVE</span>
        <small>
          Already live in Chat — ask Dot to summarise, draft, or compare a
          document, then export it. No separate studio step needed.
        </small>
      </div>

      {error && (
        <p className="hint">
          <b>Something went wrong:</b> {error}
        </p>
      )}
    </div>
  );
}
