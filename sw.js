const CACHE = "glyph-v98"; // modern shell; all note assistant data remains network-only
const SHELL = ["/manifest.json", "/icons/192.png", "/icons/512.png", "/codex.js", "/codex.css", "/cookies.js", "/cookies.css", "/workspaces.js?v=92", "/workspaces.css", "/workspace_views.js?v=92", "/workspace_settings.js?v=92", "/chatgpt.js", "/glyph_shell.css?v=97", "/glyph_app_bridge.js?v=97", "/glyph_shell.js?v=98", "/glyph_team.js?v=92", "/glyph_planner.js?v=92", "/glyph_planner.css?v=92", "/glyph_notifications.js?v=92", "/glyph_diary.js?v=92"];

// Push contains no note or conversation text. This also works with every page closed.
self.addEventListener('push', event => {
  event.waitUntil(self.registration.showNotification('Glyph', {
    body: 'You have a new update. Open your inbox to read it.',
    icon: '/icons/192.png', badge: '/icons/192.png', tag: 'glyph-updates',
    data: {url: '/#notifications'}
  }));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil((async()=>{
    const windows=await clients.matchAll({type:'window',includeUncontrolled:true});
    const current=windows.find(client=>new URL(client.url).origin===self.location.origin);
    if(current){current.postMessage({type:'glyph-open-notifications'});return current.focus();}
    return clients.openWindow('/#notifications');
  })());
});

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", e => {
  // delete every old cache version so stale files don't linger — this is also what
  // heals devices that cached a redirect response under the old cache (see below)
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => clients.claim())
  );
});

// only complete, non-redirect, same-origin 200s are safe to cache. Caching a redirect
// once caused an infinite / <-> /login loop: a logged-in visit to /login cached its 302,
// and after sessions reset the server redirected / -> /login while the cache redirected
// /login -> / forever. Never again.
function cacheable(res) {
  return res && res.ok && !res.redirected && res.type === "basic";
}

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin || e.request.method !== "GET") return;

  // API calls always go to the network — never cache notes
  if (url.pathname.startsWith("/api/")) return;

  // auth pages redirect based on session state — the browser must always see the live
  // server's answer, so the SW stays completely out of the way
  if (url.pathname === "/login" || url.pathname === "/signup") return;

  // index.html: network first so code changes are always picked up immediately
  // falls back to cache only when fully offline
  if (url.pathname === "/" || url.pathname === "/index.html") {
    e.respondWith(
      fetch(e.request)
        .then(res => {
          if (cacheable(res)) {
            const copy = res.clone();
            caches.open(CACHE).then(c => c.put(e.request, copy));
          }
          return res;
        })
        .catch(() => caches.match(e.request))
    );
    return;
  }

  // Cache only the public shell assets. Private files and unknown paths must
  // always use the server's current access checks, never an older cached response.
  if (!SHELL.some(asset => asset.split('?')[0] === url.pathname)) return;

  // Public shell assets use the cache first.
  e.respondWith(
    caches.match(e.request).then(cached => {
      if (cached) return cached;
      return fetch(e.request).then(res => {
        if (cacheable(res)) {
          const copy = res.clone();
          caches.open(CACHE).then(c => c.put(e.request, copy));
        }
        return res;
      });
    })
  );
});
