const CACHE_NAME = "sticker-bridge-v0.2.1";
const STATIC_ASSETS = [
  "/static/styles.css?v=0.2.1",
  "/static/app.js?v=0.2.1",
  "/static/apple-touch-icon.png",
  "/static/icon-192.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET" || event.request.url.includes("/api/")) {
    return;
  }
  // Network-first so updates take effect immediately on mobile PWA
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
