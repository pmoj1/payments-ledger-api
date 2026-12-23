/* Payments Ledger service worker.
   Caches the app SHELL only (manifest + icons). API responses,
   dashboard data and anything financial are network-only and are
   never written to cache. */
const SHELL_CACHE = "ledger-shell-v1";
const SHELL = ["/manifest.json", "/icons/icon-192.png",
               "/icons/icon-512.png", "/icons/apple-touch-icon.png"];

self.addEventListener("install", event => {
  event.waitUntil(caches.open(SHELL_CACHE).then(c => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(
    keys.filter(k => k !== SHELL_CACHE).map(k => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  const isShell = SHELL.includes(url.pathname);
  if (!isShell) return; // network-only for everything else, incl. all API data
  event.respondWith(
    caches.match(event.request).then(hit => hit || fetch(event.request)));
});
