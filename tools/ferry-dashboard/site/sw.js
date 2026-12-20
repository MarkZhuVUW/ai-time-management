const CACHE='ferry-express-v10',FILES=['./','./index.html','./style.css','./model.mjs','./holidays.mjs','./app.mjs','./pwa.mjs','./gtfs.mjs','./gtfs-worker.mjs','./realtime.mjs','./realtime-config.mjs','./manifest.webmanifest','./icon.svg'];
self.addEventListener('install',e=>e.waitUntil(caches.open(CACHE).then(c=>c.addAll(FILES))));
self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith('ferry-express-')&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',e=>{const url=new URL(e.request.url);if(url.pathname.endsWith('/ferry-realtime')||e.request.method!=='GET'||url.origin!==location.origin||!url.pathname.startsWith(new URL(self.registration.scope).pathname))return;e.respondWith(fetch(e.request).then(r=>{if(r.ok){const copy=r.clone();e.waitUntil(caches.open(CACHE).then(c=>c.put(e.request,copy)))}return r}).catch(()=>caches.match(e.request).then(r=>r||(e.request.mode==='navigate'?caches.match('./'):Response.error()))))});

self.addEventListener('message',e=>{if(e.data==='SKIP_WAITING')self.skipWaiting()});
