const PREFIX='ferry-express:'+self.registration.scope+':';
const CACHE=PREFIX+'ferry-dev-v11';
const FILES=['./','./index.html','./style.css','./model.mjs','./holidays.mjs','./app.mjs','./diagnostics.mjs','./pwa.mjs','./gtfs.mjs','./gtfs-worker.mjs','./realtime.mjs','./realtime-config.mjs','./manifest.webmanifest','./icon.svg'];
const scoped=name=>new URL(name,self.registration.scope).href;
const bridge=scoped('.ferry-upgrade-bridge');
const urls=new Set(FILES.map(scoped));
self.addEventListener('install',event=>event.waitUntil((async()=>{
 const cache=await caches.open(CACHE);
 await cache.addAll(FILES.map(name=>new Request(scoped(name),{cache:'reload'})));
 if(!self.registration.active)return;
 const keys=(await caches.keys()).filter(key=>key.startsWith(PREFIX)&&key!==CACHE);
 for(const key of keys){
  const response=await (await caches.open(key)).match(bridge);
  if(response&&await response.text()==='ready')return;
 }
 // Pre-bridge clients can have a cached shell with no working update dialog.
 await cache.put(bridge,new Response('migrate'));
 await self.skipWaiting();
})()));
self.addEventListener('activate',event=>event.waitUntil((async()=>{
 const cache=await caches.open(CACHE);
 const marker=await cache.match(bridge);
 const migrate=marker&&await marker.text()==='migrate';
 await cache.put(bridge,new Response('ready'));
 const scope=self.registration.scope,schedule=scoped('schedule.json');
 const keys=(await caches.keys()).filter(key=>key!==CACHE&&(key.startsWith(PREFIX)||/^ferry-express-v\d+$/.test(key)));
 for(const key of keys){
  const earlier=await (await caches.open(key)).match(schedule);
  if(earlier&&!await cache.match(schedule))await cache.put(schedule,earlier);
 }
 await Promise.all(keys.filter(key=>key.startsWith(PREFIX)).map(key=>caches.delete(key)));
 await self.clients.claim();
 if(migrate){
  const windows=await self.clients.matchAll({type:'window'});
  for(const client of windows){
   if(client.url.startsWith(scope))void client.navigate(client.url).catch(()=>{});
  }
 }
})()));
self.addEventListener('fetch',e=>{
 const url=new URL(e.request.url), scope=self.registration.scope;
 if(e.request.method!=='GET'||!url.href.startsWith(scope))return;
 // Only the app shell and timetable may be cached, never live API data.
 if(e.request.mode==='navigate'||urls.has(url.href)){
  e.respondWith(caches.open(CACHE).then(async c=>(await c.match(e.request.mode==='navigate'?scope:e.request))||fetch(e.request)));
 }else if(url.href===new URL('schedule.json',scope).href){
  e.respondWith(caches.open(CACHE).then(async c=>{
   try{const r=await fetch(e.request);if(r.ok){await c.put(e.request,r.clone());return r}}catch{}
   return (await c.match(e.request))||Response.error();
  }));
 }
});
self.addEventListener('message',e=>{if(e.data==='SKIP_WAITING')self.skipWaiting()});
