/* Generated as a single release by stage.py. All local computation is offline. */
const VERSION = "__RELEASE__";
const FILES = __FILES__;
const PACKED = "__BUNDLE_GZIP__";
async function unpack(){const alphabet=Array.from({length:94},(_,i)=>i+33).filter(i=>![34,92,96].includes(i)).map(i=>String.fromCharCode(i)).join("");let v=-1,b=0,n=0;const out=[];for(const c of PACKED){const d=alphabet.indexOf(c);if(v<0){v=d;continue;}v+=d*91;b|=v<<n;n+=(v&8191)>88?13:14;while(n>7){out.push(b&255);b>>>=8;n-=8;}v=-1;}if(v>=0)out.push((b|v<<n)&255);const parts=(await new Response(new Response(Uint8Array.from(out)).body.pipeThrough(new DecompressionStream("gzip"))).text()).split("\0");if(parts.length%3)throw Error("Invalid asset bundle");const bundle=Object.create(null);for(let i=0;i<parts.length;i+=3)bundle[parts[i]]={type:parts[i+1],body:parts[i+2]};return bundle;}
const PREFIX = "wealth-offline:" + self.registration.scope + ":";
const CACHE = PREFIX + VERSION;
const urlFor = path => new URL(path, self.registration.scope).href;
const pageCachePath=page=>"assets/"+VERSION+"/"+page;
const pages = new Map(["index.html"].map(p=>[new URL(p,self.registration.scope).pathname,p]));
pages.set(new URL(self.registration.scope).pathname,"index.html");
pages.set(new URL("overview.html",self.registration.scope).pathname,"index.html");
pages.set(new URL("retirement.html",self.registration.scope).pathname,"index.html");
const assetUrls=new Set(FILES.filter(x=>x.startsWith("assets/")).map(urlFor));
let planChallenge=null;
self.addEventListener("install",event=>{
 event.waitUntil((async()=>{
  // Validate before touching any cache; a mismatched worker must not erase an active release.
  const requested=new URL(self.location.href).searchParams.get("v");
  if(requested && requested!==VERSION)throw Error("Worker release mismatch");
  const cache=await caches.open(CACHE);
  try{
   // A single downloaded worker contains the complete immutable release.
   // No network requests or cloned response streams during installation.
   const bundle=await unpack();
   for(const [path,{body,type}] of Object.entries(bundle)){
    await cache.put(urlFor(path),new Response(body,{status:200,headers:{"Content-Type":type,"X-Wealth-Release":VERSION}}));
   }
   if((await cache.keys()).length!==FILES.length)throw Error("Incomplete offline release");
  }catch(e){console.error("Offline precache failed",e);await caches.delete(CACHE);throw e;}
  await self.skipWaiting();
 })());
});
self.addEventListener("activate",event=>{
 event.waitUntil((async()=>{
  // Purge obsolete calculator releases; do not touch localStorage or other apps.
  const ours=(await caches.keys()).filter(k=>k.startsWith(PREFIX)&&k!==CACHE);
  await Promise.all(ours.map(k=>caches.delete(k)));
  await self.clients.claim();
 })());
});
self.addEventListener("message",event=>{
 const port=event.ports[0];
 if(!port)return;
 if(event.data==="wealth-offline-version")event.waitUntil((async()=>{
  let ready=false;
  try{const cache=await caches.open(CACHE);ready=(await cache.keys()).length===FILES.length&&!!await cache.match(urlFor(pageCachePath("index.html")));}catch{}
  try{port.postMessage({version:VERSION,ready});}catch{}finally{port.close();}
 })());
 // Only a calculator-page client under this origin/scope can request the
 // fixed plan endpoint. No browser cache, no arbitrary path or method.
 if(event.data?.kind==="wealth-private-plan")event.waitUntil((async()=>{
  let status=503,value=null;const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),5000);
  try{
   const client=new URL(event.source?.url??"");
   const {method,body,knownRevision}=event.data;
   if(client.origin!==self.location.origin||!client.pathname.startsWith(new URL(self.registration.scope).pathname)
      ||!["GET","PUT"].includes(method)||(method==="PUT"&&(typeof body!=="string"||body.length>65536))
      ||(knownRevision!=null&&(method!=="GET"||!Number.isSafeInteger(knownRevision)||knownRevision<0)))status=403;
   else{
    const get=()=>fetch(urlFor("api/plan"),{credentials:"same-origin",mode:"same-origin",cache:"no-store",signal:abort.signal,...(knownRevision!=null?{headers:{"X-Wealth-Plan-Known-Revision":String(knownRevision)}}:{})});
    if(method==="PUT"&&!planChallenge){
      const r=await get();if(!r.ok)throw Error("Plan challenge unavailable");
      planChallenge=r.headers.get("X-Wealth-Plan-CSRF");
    }
    if(method==="PUT"&&!planChallenge)throw Error("Plan challenge unavailable");
    const r=method==="GET"?await get():await fetch(urlFor("api/plan"),{method,credentials:"same-origin",mode:"same-origin",cache:"no-store",signal:abort.signal,
       headers:{"Content-Type":"application/json","X-Wealth-Plan-CSRF":planChallenge},body});
    status=r.status;if(method==="GET"&&r.ok)planChallenge=r.headers.get("X-Wealth-Plan-CSRF");
    if(status===403)planChallenge=null;
    if(r.ok)value=await r.json();
   }
  }catch{status=503;value=null;}finally{clearTimeout(timer);}
  try{port.postMessage({status,value});}catch{}finally{port.close();}
 })());
 if(event.data==="wealth-online-release")event.waitUntil((async()=>{
  let result=null;
  try{
    const response=await fetch(urlFor("release.json?t="+Date.now()),{cache:"no-store"});
    if(response.ok)result=await response.json();
  }catch{} // Offline is a normal result, not a page exception.
  // The requesting page may have closed or navigated before the fetch ends.
  try{port.postMessage(result);}catch{}finally{port.close();}
 })());
});
self.addEventListener("fetch",event=>{
 const req=event.request,u=new URL(req.url);
 if(req.method!=="GET"||u.origin!==self.location.origin)return;
 const page=pages.get(u.pathname);
 // The manifest is network-only. Give an explicit unavailable response when
 // offline rather than letting a rejected fetch surface as a browser error.
 if(u.pathname===new URL("release.json",self.registration.scope).pathname){
  event.respondWith(fetch(req).catch(()=>new Response(null,{status:503})));
 }else if(req.mode==="navigate"&&u.pathname===new URL("expenses.html",self.registration.scope).pathname){
  // Bank reports are network-only. Give a clear offline page without
  // fetching private data, caching the report, or surfacing a rejected navigation.
  event.respondWith(fetch(req,{cache:"no-store"}).catch(()=>new Response('<!doctype html><meta name="viewport" content="width=device-width"><p>实际支出需要联网及私网连接。</p><a href="./index.html">返回模拟器</a>',{status:503,headers:{"Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store"}})));
 }else if(req.mode==="navigate"&&page){
  event.respondWith((async()=>{const cache=await caches.open(CACHE);const hit=await cache.match(urlFor(pageCachePath(page)));if(hit)return hit;
   const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),4000);
   try{const response=await fetch(req,{signal:abort.signal});if(response.ok)return response;}catch{}finally{clearTimeout(timer);}
   return new Response("Offline cache incomplete. Reconnect to load the calculator.",{status:503,headers:{"Content-Type":"text/plain; charset=utf-8"}});})());
 }else if(assetUrls.has(u.origin+u.pathname)){
  event.respondWith((async()=>{const cache=await caches.open(CACHE);return await cache.match(u.origin+u.pathname)??fetch(req);})());
 }else if(u.pathname.startsWith(new URL("assets/",self.registration.scope).pathname)){
  // Old tabs reload on controllerchange; do not restore obsolete cached releases.
  event.respondWith((async()=>{for(const key of (await caches.keys()).filter(k=>k.startsWith(PREFIX)).reverse()){const hit=await (await caches.open(key)).match(u.origin+u.pathname);if(hit)return hit;}return fetch(req).catch(()=>new Response(null,{status:503}));})());
 }
});
