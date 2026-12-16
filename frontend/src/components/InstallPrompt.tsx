import { useEffect, useState } from "react";

// PWA install (Teji, 2026-12-16): first time Dot is opened on the
// phone link, offer "Install on home screen". Chrome/Android fire
// beforeinstallprompt — we hold it and show our own small bar above
// the composer instead of the browser's mini-infobar. iOS Safari
// never fires it, so iPhone/iPad get the Share-sheet instruction.
// Already installed (standalone display) or dismissed once: never
// ask again. Colours untouched — existing chip/btn classes only.

type InstallEvent = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: string }>;
};

const DISMISSED_KEY = "ora-dot-install-dismissed";

function isStandalone(): boolean {
  try {
    return (
      window.matchMedia?.("(display-mode: standalone)").matches ||
      (window.navigator as { standalone?: boolean }).standalone === true
    );
  } catch {
    return false;
  }
}

function isIos(): boolean {
  return /iphone|ipad|ipod/i.test(window.navigator.userAgent);
}

export default function InstallPrompt() {
  const [installEvent, setInstallEvent] = useState<InstallEvent | null>(null);
  const [showIosHint, setShowIosHint] = useState(false);
  const [dismissed, setDismissed] = useState(() => {
    try {
      return window.localStorage.getItem(DISMISSED_KEY) === "1";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    if (dismissed || isStandalone()) return;
    const onPrompt = (e: Event) => {
      e.preventDefault();
      setInstallEvent(e as InstallEvent);
    };
    window.addEventListener("beforeinstallprompt", onPrompt);
    if (isIos()) setShowIosHint(true);
    return () => window.removeEventListener("beforeinstallprompt", onPrompt);
  }, [dismissed]);

  if (dismissed || (!installEvent && !showIosHint)) return null;

  const dismiss = () => {
    setDismissed(true);
    try {
      window.localStorage.setItem(DISMISSED_KEY, "1");
    } catch {
      // Storage unavailable — hide for this session at least.
    }
  };

  const install = async () => {
    if (!installEvent) return;
    await installEvent.prompt();
    const choice = await installEvent.userChoice.catch(() => null);
    setInstallEvent(null);
    if (choice?.outcome === "accepted") dismiss();
  };

  return (
    <div className="install-prompt" role="status">
      <span>
        {installEvent
          ? "Install Dot on your home screen — one tap, opens like an app."
          : "Add Dot to your home screen: tap Share, then “Add to Home Screen”."}
      </span>
      {installEvent && (
        <button type="button" className="btn btn-sm" onClick={() => void install()}>
          Install
        </button>
      )}
      <button
        type="button"
        className="btn btn-sm"
        onClick={dismiss}
        aria-label="Dismiss install prompt"
      >
        Not now
      </button>
    </div>
  );
}
