import { useCallback, useEffect, useRef, useState } from "react";

/** Camera popup (Teji, 2026-12-16).
 *
 * A compact popup opens from the chat camera button, the browser
 * asks for permission (getUserMedia), the live feed shows in the
 * popup. Take photo = the capture becomes an attachment preview
 * in the chat (the same route a file attach takes). Close =
 * every track stops, camera light off.
 *
 * Privacy truth: the feed stays only in the user's browser, no
 * stream goes to the server; a photo attaches to the chat only on
 * the user's click. Existing classes only, colours untouched. */

type CamState =
  | "asking"
  | "live"
  | "denied"
  | "notfound"
  | "insecure"
  | "unsupported"
  | "error";

const ERROR_TEXT: Record<string, string> = {
  denied:
    "Camera permission was not given. Click the camera/lock " +
    "icon in the browser address bar and choose Allow, then " +
    "press “Try again”.",
  notfound:
    "No camera found on this device. If a camera is connected, " +
    "check it and press “Try again”.",
  insecure:
    "The camera only opens on a secure (https) page. Open Dot " +
    "at https://dot.auremcto.com, then press the camera.",
  unsupported:
    "This browser does not support camera access. Open " +
    "https://dot.auremcto.com in Chrome or Edge and try again.",
  error:
    "The camera could not open — another app may be using it. " +
    "Close that app and press “Try again”.",
};

export default function CameraPopup({
  open,
  onClose,
  onCapture,
}: {
  open: boolean;
  onClose: () => void;
  onCapture: (file: File) => void;
}) {
  const [state, setState] = useState<CamState>("asking");
  const [facing, setFacing] = useState<"user" | "environment">("user");
  const [minimized, setMinimized] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const genRef = useRef(0);

  const stopTracks = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    if (videoRef.current) videoRef.current.srcObject = null;
  }, []);

  const start = useCallback(
    async (mode: "user" | "environment") => {
      const gen = ++genRef.current;
      stopTracks();
      if (!window.isSecureContext) {
        setState("insecure");
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        setState("unsupported");
        return;
      }
      setState("asking");
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: mode },
          audio: false,
        });
        if (gen !== genRef.current) {
          // The popup closed / flipped in between — keep the light off.
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          await videoRef.current.play().catch(() => undefined);
        }
        setState("live");
      } catch (e) {
        if (gen !== genRef.current) return;
        const name = (e as { name?: string })?.name ?? "";
        if (name === "NotAllowedError" || name === "SecurityError") {
          setState("denied");
        } else if (
          name === "NotFoundError" ||
          name === "OverconstrainedError"
        ) {
          setState("notfound");
        } else {
          setState("error");
        }
      }
    },
    [stopTracks],
  );

  useEffect(() => {
    if (!open) return;
    setMinimized(false);
    void start(facing);
    return () => {
      genRef.current += 1;
      stopTracks();
    };
    // A facing flip starts itself (the flip handler).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const flip = () => {
    const next = facing === "user" ? "environment" : "user";
    setFacing(next);
    void start(next);
  };

  const capture = () => {
    const video = videoRef.current;
    if (!video || state !== "live" || !video.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0);
    canvas.toBlob(
      (blob) => {
        if (!blob) return;
        const stamp = new Date()
          .toISOString()
          .replace(/[:.]/g, "-")
          .slice(0, 19);
        onCapture(
          new File([blob], `camera-${stamp}.jpg`, {
            type: "image/jpeg",
          }),
        );
      },
      "image/jpeg",
      0.92,
    );
  };

  return (
    <div
      className="approval"
      role="dialog"
      aria-modal="true"
      aria-label="Camera"
      style={{
        position: "fixed",
        top: 12,
        // left/right 0 + auto margin: har screen width par
        // centered aur viewport ke andar (translateX
        // centering animation se toot sakta tha).
        left: 0,
        right: 0,
        zIndex: 10000,
        width: minimized ? "auto" : "min(94vw, 420px)",
        maxWidth: "94vw",
        padding: minimized ? "6px 10px" : "10px 12px",
        marginTop: 0,
        marginBottom: 0,
        marginLeft: "auto",
        marginRight: "auto",
        maxHeight: "calc(100dvh - 24px)",
        overflowY: "auto",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
        }}
      >
        <strong style={{ fontSize: 13, whiteSpace: "nowrap" }}>
          📷 Camera{state === "live" ? " · live" : ""}
        </strong>
        <span style={{ display: "inline-flex", gap: 4 }}>
          <button
            type="button"
            className="ghost"
            aria-label={
              minimized ? "Make the camera popup bigger" : "Make the camera popup smaller"
            }
            aria-expanded={!minimized}
            onClick={() => setMinimized((m) => !m)}
            style={{ padding: "2px 8px", lineHeight: 1 }}
          >
            {minimized ? "▾" : "▴"}
          </button>
          <button
            type="button"
            className="ghost"
            aria-label="Close camera"
            onClick={onClose}
            style={{ padding: "2px 8px", lineHeight: 1 }}
          >
            ✕
          </button>
        </span>
      </div>

      {/* Mounted even when minimized (display none) so the live
          stream does not break; tracks stop on Close. */}
      <div style={{ marginTop: 8, display: minimized ? "none" : "block" }}>
          {/* The video is always mounted: the stream attaches to
              it; even in error/asking the popup is never blank. */}
          <video
            ref={videoRef}
            autoPlay
            playsInline
            muted
            aria-label="Camera live feed"
            style={{
              width: "100%",
              maxHeight: "55vh",
              borderRadius: 8,
              display: state === "live" ? "block" : "none",
              background: "currentColor",
            }}
          />
          {state === "asking" && (
            <p className="note" role="status" style={{ margin: 0 }}>
              Asking for camera permission — choose Allow when the
              browser asks, the live feed will show here.
            </p>
          )}
          {state !== "live" && state !== "asking" && (
            <p className="note" role="alert" style={{ margin: 0 }}>
              {ERROR_TEXT[state]}
            </p>
          )}
          <p className="note" style={{ margin: "8px 0 0" }}>
            The feed is only in your browser — no stream goes to the server. A photo attaches to the
            chat only when you click “Take photo”.
          </p>
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              gap: 6,
              marginTop: 8,
            }}
          >
            {state === "live" && (
              <>
                <button
                  type="button"
                  className="btn btn-sm primary"
                  onClick={capture}
                >
                  Take photo
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={flip}
                  aria-label="Flip front/back camera"
                >
                  🔄 Flip
                </button>
              </>
            )}
            {state !== "live" && state !== "asking" && (
              <button
                type="button"
                className="btn btn-sm primary"
                onClick={() => void start(facing)}
              >
                Try again
              </button>
            )}
            <button
              type="button"
              className="btn btn-sm"
              onClick={onClose}
            >
              Close
            </button>
          </div>
      </div>
    </div>
  );
}
