/* ADHD Progress Hub — shell cache only. Never caches /api or auth. */
/* Bump CACHE when PRECACHE entries or SW behaviour change (avoid colliding open PRs). */
/* v62: network-first covers .mjs so upgrades cannot mix new .js with stale modules under
 * an older controlling worker; backlog-core ships as .js for the same reason under v60. */
const CACHE = "adhd-hub-shell-v65";
const PRECACHE = [
  "/ui/",
  "/ui/app.css",
  "/ui/manifest.webmanifest",
  "/ui/brand/icon.svg",
  "/ui/brand/icon-192.png",
  "/ui/brand/icon-512.png",
  "/ui/brand/figtree-latin.woff2",
  "/ui/brand/figtree-latin-ext.woff2",
  "/ui/js/boot.js",
  "/ui/js/state.js",
  "/ui/js/api.js",
  "/ui/js/auth.js",
  "/ui/js/dom.js",
  "/ui/js/screens.js",
  "/ui/js/theme.js",
  "/ui/js/accent.js",
  "/ui/js/load.js",
  "/ui/js/now.js",
  "/ui/js/share-capture.mjs",
  "/ui/js/return-density.mjs",
  "/ui/js/thread-title.mjs",
  "/ui/js/text-limit.mjs",
  "/ui/js/return-cue.mjs",
  "/ui/js/clock-off.mjs",
  "/ui/js/clock-off.js",
  "/ui/js/work.js",
  "/ui/js/overlap-review.mjs",
  "/ui/js/overlap.js",
  "/ui/js/progress.js",
  "/ui/js/settings.js",
  "/ui/js/help.js",
  "/ui/js/forge-jobs.js",
  "/ui/js/sync-health.js",
  "/ui/js/live.js",
  "/ui/js/pwa-update.js",
  "/ui/js/backlog-core.js",
  "/ui/js/backlog.js",
];

self.addEventListener("install", (event) => {
  // Precache only — do not skipWaiting here. Activation waits for Refresh
  // (SKIP_WAITING message) or for all old clients to close.
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)));
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/mcp")) return;
  if (!url.pathname.startsWith("/ui")) return;

  // Network-first for HTML/JS/CSS/modules so upgrades land together; cache as offline fallback.
  // .mjs must match .js — otherwise a warm shell can pair a new HTML/CSS with a stale module.
  const networkFirst =
    url.pathname === "/ui" ||
    url.pathname === "/ui/" ||
    url.pathname.endsWith(".html") ||
    url.pathname.endsWith(".js") ||
    url.pathname.endsWith(".mjs") ||
    url.pathname.endsWith(".css");

  if (networkFirst) {
    event.respondWith(
      // no-cache: revalidate so boot.js / settings.js cannot diverge across upgrades
      fetch(req, { cache: "no-cache" })
        .then((res) => {
          if (res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req).then((hit) => hit || caches.match("/ui/")))
    );
    return;
  }

  event.respondWith(
    caches.match(req).then(
      (hit) =>
        hit ||
        fetch(req).then((res) => {
          if (res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copy));
          }
          return res;
        })
    )
  );
});
