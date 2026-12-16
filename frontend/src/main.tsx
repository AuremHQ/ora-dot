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
    navigator.serviceWorker.register("/sw.js").catch(() => undefined);
  });
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
