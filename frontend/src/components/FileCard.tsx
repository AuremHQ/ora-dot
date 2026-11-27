import { useEffect, useState } from "react";
import { api, formatBytes } from "../api/client";

/** One file-card pattern (spec 5b) for every file Dot produces —
 * Drop Inbox exports, browser downloads, media outputs, chat
 * exports. Same card everywhere: name, size, [Download] [Open].
 *
 * Never auto-downloads: nothing is fetched until the user taps
 * Download. After a successful tap the card says "Saved to
 * Downloads ✓" with the location. A failed download shows the
 * error in plain words + Retry (spec 8) instead of a dead card.
 * [Open] opens the file in a new tab; a server path goes through
 * /api/files/download (token-gated, roots-checked server-side).
 *
 * ``path`` is a server-side file; ``blobUrl`` is a browser-side
 * file (chat export, generated in the page). Exactly one of them
 * is given. ``size_bytes`` is shown when known; when only a path
 * is given the card asks /api/files/info once for the size. */

export default function FileCard({
  name,
  size_bytes,
  path,
  blobUrl,
  location,
}: {
  name: string;
  size_bytes?: number | null;
  path?: string | null;
  blobUrl?: string | null;
  location?: string | null;
}) {
  const [size, setSize] = useState<number | null>(size_bytes ?? null);
  const [status, setStatus] = useState<
    "ready" | "downloading" | "saved" | "failed"
  >("ready");
  const [error, setError] = useState("");

  useEffect(() => {
    if (size !== null || !path) return;
    let live = true;
    api.files
      .info(path)
      .then((info) => {
        if (live && info.exists) setSize(info.size_bytes);
      })
      .catch(() => {
        // Size stays "unknown" — the card still downloads.
      });
    return () => {
      live = false;
    };
  }, [path, size]);

  const url = blobUrl ?? (path ? api.files.downloadUrl(path) : null);
  const savedLocation =
    location ??
    (path
      ? path.slice(0, Math.max(0, path.lastIndexOf("/")))
      : "Downloads folder");

  async function download() {
    if (!url || status === "downloading") return;
    setStatus("downloading");
    setError("");
    try {
      const r = await fetch(url);
      if (!r.ok) throw new Error(`Download failed (HTTP ${r.status})`);
      const blob = await r.blob();
      const objectUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objectUrl;
      a.download = name;
      a.click();
      URL.revokeObjectURL(objectUrl);
      setStatus("saved");
    } catch (e) {
      setStatus("failed");
      setError(e instanceof Error ? e.message : "Download failed.");
    }
  }

  return (
    <article className="file-card" aria-label={`File: ${name}`}>
      <div className="file-card-head">
        <b>{name}</b>
        <span>{size !== null ? formatBytes(size) : "size unknown"}</span>
      </div>
      {status === "saved" ? (
        <p className="note">Saved to Downloads ✓ · {savedLocation}</p>
      ) : status === "failed" ? (
        <p className="error">
          {error} <button type="button" className="btn" onClick={download}>
            Retry
          </button>
        </p>
      ) : (
        <div className="actions">
          <button
            type="button"
            className="btn primary"
            onClick={download}
            disabled={status === "downloading" || !url}
          >
            {status === "downloading" ? "Downloading…" : "Download"}
          </button>
          <button
            type="button"
            className="btn"
            disabled={!url}
            onClick={() => {
              if (url) window.open(url, "_blank", "noopener");
            }}
          >
            Open
          </button>
        </div>
      )}
    </article>
  );
}
