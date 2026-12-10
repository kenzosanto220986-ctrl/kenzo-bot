// Service worker: caches only the app shell (icons, css, js). Data and pages are NEVER cached, so nothing private is stored offline.
const V = "kb-v1", SHELL = ["/static/style.css", "/static/app.js", "/static/icons/icon-192.png", "/static/icons/icon-512.png", "/static/icons/apple-touch-icon.png", "/static/offline.html"];
self.addEventListener("install", e => { e.waitUntil(caches.open(V).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())); });
self.addEventListener("activate", e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== V).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener("fetch", e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== "GET" || u.origin !== location.origin) return;
  if (u.pathname.startsWith("/static/")) { e.respondWith(caches.match(r).then(m => { const n = fetch(r).then(x => { if (x.ok) caches.open(V).then(c => c.put(r, x.clone())); return x; }).catch(() => m); return m || n; })); return; }
  if (r.mode === "navigate") e.respondWith(fetch(r).catch(() => caches.match("/static/offline.html")));
});
