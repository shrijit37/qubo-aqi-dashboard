/* Qubo Air Quality — hardened app-shell service worker.
   Only the public UI shell is cached. /api/*, /healthz and /sw.js always go to
   the network, so live readings and the session cookie are never cached. */
const CACHE_PREFIX = 'aqi-shell-'
const CACHE = `${CACHE_PREFIX}__BUILD_HASH__`
const OFFLINE_URL = '/offline.html'
const PRECACHE = __PRECACHE_MANIFEST__
const NAVIGATION_TIMEOUT_MS = 3000

const bypass = (request, url) => (
  request.method !== 'GET' ||
  url.origin !== self.location.origin ||
  url.pathname.startsWith('/api/') ||
  url.pathname === '/healthz' ||
  url.pathname === '/sw.js' ||
  request.headers.has('Authorization')
)

const isAsset = (url) => url.pathname.startsWith('/assets/')
const isImage = (url) => /\.(png|jpe?g|gif|webp|svg|ico)$/i.test(url.pathname)
// Only known public shell files may enter Cache Storage. New private routes
// must be opted in explicitly rather than picked up by a catch-all branch.
const isShell = (url) => (
  url.pathname === '/' ||
  url.pathname === '/offline.html' ||
  url.pathname === '/manifest.webmanifest' ||
  isImage(url)
)

// Runtime writes are part of the network promise, which is registered with
// event.waitUntil() synchronously before any await. A worker can be terminated
// as soon as respondWith settles, so a write started later would be lost.
const write = (key, response) => caches.open(CACHE)
  .then((cache) => cache.put(key, response.clone()))

function cacheFirst(request, event) {
  const network = fetch(request).then(async (response) => {
    if (response.ok) await write(request, response)
    return response
  })
  event.waitUntil(network)
  return caches.match(request).then((cached) => cached || network)
}

function staleWhileRevalidate(request, event) {
  const network = fetch(request)
    .then(async (response) => {
      if (response.ok) await write(request, response)
      return response
    })
    .catch(() => null)
  event.waitUntil(network)
  return caches.match(request).then(
    (cached) => cached || network || new Response('', { status: 504 }),
  )
}

function navigationResponse(request, event) {
  const network = fetch(request)
    .then(async (response) => {
      // Only SPA routes share the cached shell; other public documents must
      // never replace the offline fallback at '/'.
      if (response.ok && (new URL(request.url).pathname === '/' || new URL(request.url).pathname === '/insights')) {
        await write('/', response)
      }
      return response
    })
    .catch(() => null)
  event.waitUntil(network)
  const timeout = new Promise((resolve) => setTimeout(() => resolve(null), NAVIGATION_TIMEOUT_MS))
  return Promise.race([network, timeout]).then((response) => (
    response && response.ok
      ? response
      : caches.match('/').then((cached) => cached || caches.match(OFFLINE_URL))
  ))
}

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE)
    // One missing optional asset must not abort the whole install.
    await Promise.allSettled(PRECACHE.map(async (url) => {
      try {
        const response = await fetch(new Request(url, { cache: 'reload' }))
        if (response.ok) await cache.put(url, response)
      } catch {
        // Keep installing; the runtime cache will fill this URL on first use.
      }
    }))
    // First install may take over immediately. Updates wait for the user's
    // "Reload" action so a live page is never swapped underneath them.
    if (!self.registration.active) await self.skipWaiting()
  })())
})

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys()
    await Promise.all(
      keys
        .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE)
        .map((key) => caches.delete(key)),
    )
    await self.clients.claim()
  })())
})

self.addEventListener('message', (event) => {
  // Only the page that controls this worker may ask it to activate. Compare
  // the parsed sender origin exactly; event.origin is empty for SW messages.
  if (!event.source || typeof event.source.url !== 'string') return
  let senderOrigin
  try {
    senderOrigin = new URL(event.source.url).origin
  } catch {
    return
  }
  if (senderOrigin !== self.location.origin) return
  if (!event.data || event.data.type !== 'SKIP_WAITING') return
  self.skipWaiting()
})

self.addEventListener('fetch', (event) => {
  const request = event.request
  const url = new URL(request.url)
  if (bypass(request, url)) return

  if (request.mode === 'navigate') {
    event.respondWith(navigationResponse(request, event))
    return
  }

  if (isAsset(url)) {
    event.respondWith(cacheFirst(request, event))
    return
  }

  if (isShell(url)) {
    event.respondWith(staleWhileRevalidate(request, event))
  }
  // Everything else goes straight to the network and is never persisted.
})
