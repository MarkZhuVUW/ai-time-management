const PREFIX='ferry-express:'+self.registration.scope+':';
const CACHE=PREFIX+'ferry-dev-v11';
const FILES=['./','./index.html','./style.css','./model.mjs','./holidays.mjs','./app.mjs','./pwa.mjs','./gtfs.mjs','./gtfs-worker.mjs','./realtime.mjs','./realtime-config.mjs','./manifest.webmanifest','./icon.svg'];
// Legacy clients never registered the update dialog. Migrate once, only from
// an active legacy worker, after the complete new shell has been cached.
async function migrateLegacy(){
 if(!self.registration.active)return;
 const keys=await caches.keys();
 if(keys.some(k=>/^ferry-express-v\d+$/.test(k))&&!keys.some(k=>k.startsWith(PREFIX)&&k!==CACHE)){
  await self.skipWaiting();
 }
}
const urls=new Set(FILES.map(name=>new URL(name,self.registration.scope).href));
self.addEventListener('install',e=>e.waitUntil(caches.open(CACHE).then(c=>c.addAll(FILES.map(name=>new Request(new URL(name,self.registration.scope),{cache:'reload'})))).then(migrateLegacy)));
self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith(PREFIX)&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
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
