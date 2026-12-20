const CACHE = 'connectra-public-v3';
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
const validCallId = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);
self.addEventListener('push', event => {
    let payload = {};
    try { payload = event.data?.json() || {}; } catch {}
    const callId = payload.kind === 'call' && validCallId(payload.call_id) ? payload.call_id : null;
    const expired = callId && (!Number.isFinite(payload.expires_at) || payload.expires_at <= Date.now());
    const url = callId && !expired ? '/dashboard?call='+callId : ['/messages', '/dashboard'].includes(payload.url) ? payload.url : '/dashboard';
    const options = {
        body: payload.body || 'You have an update. Open Connectra to view it.',
        icon:'/static/pwa/icon-192.png', badge:'/static/pwa/badge.png',
        tag:payload.tag || 'connectra-update', data:{url},
    };
    if(callId){
        options.tag='connectra-call-'+callId;
        if(expired){options.body='You missed an audio call about your vehicle.';options.silent=true;}
        else Object.assign(options,{
            requireInteraction:true, renotify:true, silent:false,
            vibrate:[400,150,400,150,600], timestamp:Date.now(),
            actions:[{action:'open-call',title:'Open call'},{action:'decline-call',title:'Decline'}],
            data:{url,callId,expiresAt:payload.expires_at},
        });
    }
    event.waitUntil((async()=>{
        await self.registration.showNotification(callId ? expired ? 'Missed Connectra call' : 'Incoming Connectra call' : 'Connectra',options);
        if(callId && !expired){
            const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
            windows.forEach(client=>client.postMessage({type:'connectra-incoming-call',callId}));
        }
    })());
});
self.addEventListener('notificationclick', event => {
    event.notification.close();
    const callId = validCallId(event.notification.data?.callId) ? event.notification.data.callId : null;
    if(callId){
        event.waitUntil((async()=>{
            if(event.action==='decline-call'){
                try{
                    const response=await fetch('/api/calls/'+callId,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'decline'})});
                    if(response.ok){
                        const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
                        windows.forEach(client=>client.postMessage({type:'connectra-call-update',callId}));
                        return;
                    }
                }catch{}
            }
            const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
            // Focusing an existing page preserves its microphone and active call.
            const existing=windows.find(client=>client.focused)||windows[0];
            if(existing){existing.postMessage({type:'connectra-incoming-call',callId});return existing.focus();}
            return self.clients.openWindow(new URL('/dashboard?call='+callId,self.location.origin).href);
        })());
        return;
    }
    const path = ['/messages', '/dashboard'].includes(event.notification.data?.url) ? event.notification.data.url : '/dashboard';
    const url = new URL(path, self.location.origin).href;
    event.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(async windows => {
        const existing = windows.find(client => new URL(client.url).origin === self.location.origin);
        if (existing) { await existing.navigate(url); return existing.focus(); }
        return self.clients.openWindow(url);
    }));
});
