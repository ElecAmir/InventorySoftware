const CACHE_NAME = 'inventory-shell-v113';
const APP_SHELL = ['/', '/index.html', '/xlsx.full.min.js', '/html2canvas.min.js', '/manifest.webmanifest', '/icons/icon-192-v3.png', '/icons/icon-512-v3.png', '/fonts/Vazirmatn-Thin.woff2', '/fonts/Vazirmatn-ExtraLight.woff2', '/fonts/Vazirmatn-Light.woff2', '/fonts/Vazirmatn-Regular.woff2', '/fonts/Vazirmatn-Medium.woff2', '/fonts/Vazirmatn-SemiBold.woff2', '/fonts/Vazirmatn-Bold.woff2', '/fonts/Vazirmatn-ExtraBold.woff2', '/fonts/Vazirmatn-Black.woff2'];

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE_NAME);
    // "reload" bypasses the HTTP cache: a newly installed worker must never
    // seed itself with an old index.html from the browser cache.
    const results = await Promise.allSettled(APP_SHELL.map(async url => {
      const response = await fetch(new Request(url, {cache: 'reload'}));
      if (response && response.ok) { await cache.put(url, response); return url; }
      return null;
    }));
    const cached = new Set(results.filter(r => r.status === 'fulfilled' && r.value).map(r => r.value));
    // Take over only when the two entries the offline page needs ('/' and
    // '/index.html') actually cached; otherwise the old worker keeps serving
    // instead of a half-seeded shell.
    if (cached.has('/') && cached.has('/index.html')) await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key)));
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // API calls need a live server; never answer them from the shell cache.
  if (url.pathname.startsWith('/api/')) return;

  if (request.mode === 'navigate') {
    event.respondWith((async () => {
      let fresh = null;
      try {
        fresh = await fetch(request, {cache: 'no-store'});
      } catch (err) { /* connection failed */ }
      // Some browsers/proxies turn a refused connection into 502/503/504.
      const offline = !fresh || [502, 503, 504].includes(fresh.status);
      if (offline) {
        return (await caches.match('/')) || (await caches.match('/index.html')) || fresh || Response.error();
      }
      if (fresh.ok) {
        const copy = fresh.clone();
        try {
          const cache = await caches.open(CACHE_NAME);
          await Promise.all([
            cache.put('/', copy.clone()),
            cache.put('/index.html', copy)
          ]);
        } catch (err) { /* a cache write must never hide a fresh page */ }
      }
      return fresh;
    })());
    return;
  }

  event.respondWith((async () => {
    let fresh = null;
    try {
      fresh = await fetch(request, {cache: 'no-store'});
    } catch (err) { /* connection failed */ }
    if (!fresh || [502, 503, 504].includes(fresh.status)) {
      return (await caches.match(request)) || fresh || Response.error();
    }
    if (fresh.ok) {
      const copy = fresh.clone();
      try {
        const cache = await caches.open(CACHE_NAME);
        await cache.put(request, copy);
      } catch (err) { /* ignore cache quota/errors */ }
    }
    return fresh;
  })());
});
