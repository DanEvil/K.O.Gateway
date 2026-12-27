/* Service worker: статика из кэша, API/подписки — всегда из сети. */
const CACHE = 'ko-gateway-v28';
const EMERGENCY_CACHE = 'ko-emergency-v1';
const ASSETS = [
  '/static/style.css?v=20261221b',
  '/static/tv.css?v=20261213b',
  '/static/tv.js?v=20261213b',
  '/static/app.js?v=20261224a',
  '/static/telegram-web-app.js?v=20261114',
  '/static/icon.svg'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(ASSETS)).catch(() => null)
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE && key !== EMERGENCY_CACHE).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // Никогда не кэшируем API, подписки и connect-страницы.
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/s/') ||
      url.pathname.startsWith('/connect/') || url.pathname.startsWith('/download')) {
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request).then((response) => {
        const copy = response.clone();
        caches.open(CACHE).then((cache) => cache.put(request, copy)).catch(() => null);
        return response;
      }))
    );
  }
});

// Аварийная доставка: push приходит через FCM/APNs, даже если сайт заблокирован.
self.addEventListener('push', (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_error) {
    data = { body: event.data ? event.data.text() : '' };
  }

  const body = data.body || '🛡 Доступно экстренное обновление связи. Нажмите для применения';
  const url = data.apply_url || data.config_url || '/miniapp/';

  const saveConfig = caches.open(EMERGENCY_CACHE).then(async (cache) => {
    if (data.config) {
      await cache.put('/emergency-config', new Response(data.config, {
        headers: { 'Content-Type': 'application/json', 'X-Emergency-At': String(data.ts || Date.now()) }
      }));
    }
    if (data.config_url) {
      try {
        const response = await fetch(data.config_url, { cache: 'no-store', credentials: 'omit' });
        if (response.ok) {
          await cache.put('/emergency-config', response.clone());
        }
      } catch (_error) {
        // Конфиг останется в data.config, если сервер прислал ключ напрямую.
      }
    }
    if (data.domain) {
      await cache.put('/emergency-mirror', new Response(String(data.domain)));
    }
    await cache.put('/emergency-apply-url', new Response(String(url)));
  }).catch(() => null);

  event.waitUntil(Promise.all([
    saveConfig,
    self.registration.showNotification(data.title || 'Rawline', {
      body: body,
      icon: '/static/icon.svg',
      badge: '/static/icon.svg',
      tag: 'emergency-config',
      renotify: true,
      requireInteraction: true,
      data: { url: url, ts: data.ts || Date.now() }
    })
  ]));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || '/miniapp/';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ('focus' in client) {
          client.navigate(target).catch(() => null);
          return client.focus();
        }
      }
      return self.clients.openWindow(target);
    })
  );
});
