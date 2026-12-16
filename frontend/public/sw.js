/* ORA Dot service worker (PWA install, 2026-12-16).
 *
 * Deliberately network-first and almost cache-free: Dot is a live
 * app on Teji's PC behind sign-in, so a stale cached shell or a
 * cached API reply would lie. Only the icon and manifest are
 * cached (they make the home-screen install work offline); every
 * /api/ request and every page load goes straight to the network.
 * If the PC is off, the browser shows its own offline error —
 * honest, not a fake cached Dot. */
const CACHE = "ora-dot-pwa-v2";
const STATIC = ["/icon.svg", "/icon-192.png", "/icon-512.png",
  "/icon-maskable-512.png", "/apple-touch-icon.png",
  "/manifest.webmanifest"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(STATIC)).then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  // API/auth traffic: never cache, never intercept.
  if (url.pathname.startsWith("/api/") || event.request.method !== "GET") return;
  if (STATIC.includes(url.pathname)) {
    event.respondWith(
      caches.match(event.request).then((hit) => hit || fetch(event.request)),
    );
    return;
  }
  // Everything else (the app shell, hashed assets): network only,
  // so a new deploy is always what the phone gets.
  event.respondWith(fetch(event.request));
});
