/* ORA Dot service worker (PWA install, 2026-12-16).
 *
 * Deliberately network-first and almost cache-free: Dot is a live
 * app on Teji's PC behind sign-in, so a stale cached shell or a
 * cached API reply would lie. Only the icon and manifest are
 * cached (they make the home-screen install work offline); every
 * /api/ request and every page load goes straight to the network.
 *
 * Restart fix (Teji 2026-12-18 17:04, mobile "server
 * unreachable"): pehle PC restart ke beech PWA khulne par ya to
 * browser ka error page aata tha (fetch reject) ya Caddy ka 502
 * page — dono standalone PWA me atak jate the, reload button
 * hota hi nahi, server wapas aane par bhi wahi page. Ab
 * navigation fail/gateway par ek saaf page milta hai jo khud
 * server ke wapas aane ka intezaar karke reload karta hai.
 * Reload loop guard: pehle "/" par fetch karke pakka reply
 * (gateway nahi) mile tabhi reload — bina proof reload nahi.
 * Colours wahi purane tokens hain (#0b0d11 canvas, #e6e9ef ink,
 * tokens.css) — koi naya rang nahi. */
const CACHE = "ora-dot-pwa-v3";
const STATIC = ["/icon.svg", "/icon-192.png", "/icon-512.png",
  "/icon-maskable-512.png", "/apple-touch-icon.png",
  "/manifest.webmanifest"];
const GATEWAY = [502, 503, 504];

const RESTART_PAGE = `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ora Dot — restarting</title>
<style>body{background:#0b0d11;color:#e6e9ef;font-family:system-ui,sans-serif;
margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center}
main{padding:24px;text-align:center;max-width:320px}
button{font:inherit;padding:10px 20px;border-radius:10px;border:0;cursor:pointer}
</style></head><body><main>
<h1>Ora Dot</h1>
<p>Dot is restarting or the PC is off. This page will open Dot
on its own as soon as the server replies — do not close it.</p>
<button type="button" onclick="location.reload()">Try now</button>
<script>
var delay = 3000;
function check() {
  fetch("/", { cache: "no-store" }).then(function (r) {
    if (r.status !== 502 && r.status !== 503 && r.status !== 504) {
      location.reload();
      return;
    }
    delay = Math.min(delay * 1.5, 15000);
    setTimeout(check, delay);
  }).catch(function () {
    delay = Math.min(delay * 1.5, 15000);
    setTimeout(check, delay);
  });
}
setTimeout(check, delay);
document.addEventListener("visibilitychange", function () {
  if (document.visibilityState === "visible") check();
});
</script></main></body></html>`;

function restartResponse() {
  return new Response(RESTART_PAGE, {
    status: 503,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      // cache.addAll atomic hai: ek icon 404/502 = poora SW
      // install fail, purana SW chipak jata tha. Har file alag
      // try karo; jo mile wo cache, baaki network se aayegi.
      .then((cache) =>
        Promise.allSettled(STATIC.map((url) => cache.add(url))),
      )
      .then(() => self.skipWaiting()),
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
  if (event.request.mode === "navigate") {
    // Page load: network first. Server band/restart ho to browser
    // ya Caddy ke atke hue error page ki jagah khud-retry page.
    event.respondWith(
      fetch(event.request)
        .then((r) => (GATEWAY.includes(r.status) ? restartResponse() : r))
        .catch(() => restartResponse()),
    );
    return;
  }
  // Everything else (hashed assets): network only, so a new
  // deploy is always what the phone gets.
  event.respondWith(fetch(event.request));
});
