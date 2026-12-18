import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./tokens.css";
import "./styles.css";

// PWA (2026-12-16): register the service worker so Dot can be
// installed on the phone home screen. Production only, and only
// where service workers are allowed (https / localhost) — the
// worker itself is network-first and never caches /api/ traffic.
if (import.meta.env.PROD && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/sw.js")
      .then((reg) => {
        // PWA background se wapas aane par navigation nahi hota,
        // isliye browser khud SW update check nahi karta — naya
        // worker (restart fallback jaisa fix) phone tak pahunche
        // hi nahi. Foreground aate hi ek update check; naya
        // worker skipWaiting+claim karega, page reload nahi
        // hoga (reload loop nahi), agla load naya hoga.
        const check = () => {
          if (document.visibilityState === "visible") {
            reg.update().catch(() => undefined);
          }
        };
        document.addEventListener("visibilitychange", check);
        window.addEventListener("pageshow", check);
      })
      .catch(() => undefined);
  });
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
