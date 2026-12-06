const CACHE = 'connectra-public-v1';
const OFFLINE = '/static/pwa/offline.html';
const PUBLIC_FILES = [OFFLINE, '/static/pwa/icon-192.png', '/static/pwa/icon-512.png', '/static/pwa/icon-maskable.png'];
self.addEventListener('install', event => {
    event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(PUBLIC_FILES)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
    event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('connectra-public-') && key !== CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
    if (event.request.method !== 'GET' || new URL(event.request.url).origin !== self.location.origin) return;
    if (event.request.mode === 'navigate') {
        // Network-only for every account page. Never cache private HTML or APIs.
        event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
    } else if (PUBLIC_FILES.includes(new URL(event.request.url).pathname)) {
        event.respondWith(caches.match(event.request).then(cached => cached || fetch(event.request)));
    }
});
self.addEventListener('push', event => {
    let payload = {};
    try { payload = event.data?.json() || {}; } catch {}
    const url = ['/messages', '/dashboard'].includes(payload.url) ? payload.url : '/dashboard';
    event.waitUntil(self.registration.showNotification('Connectra', {
        body: payload.body || 'You have an update. Open Connectra to view it.',
        icon:'/static/pwa/icon-192.png', badge:'/static/pwa/badge.png',
        tag:payload.tag || 'connectra-update', data:{url},
    }));
});
self.addEventListener('notificationclick', event => {
    event.notification.close();
    const path = ['/messages', '/dashboard'].includes(event.notification.data?.url) ? event.notification.data.url : '/dashboard';
    const url = new URL(path, self.location.origin).href;
    event.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(async windows => {
        const existing = windows.find(client => new URL(client.url).origin === self.location.origin);
        if (existing) { await existing.navigate(url); return existing.focus(); }
        return self.clients.openWindow(url);
    }));
});
