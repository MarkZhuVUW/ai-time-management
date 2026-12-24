import {loadSettings,serializeSettings,storeSettings,importSettings,storageKey,fxCacheKey,readFxCache} from "./parameters.mjs";
const cacheKey="wealth-calculator:plan-v1";
const readMeta=()=>{try{return JSON.parse(localStorage.getItem(cacheKey))??{}}catch{return {}}};
let directChallenge=null;
const endpoint=new URL("./api/plan",typeof location==="undefined"?"https://example.test/":location.href);
const ordered=x=>x&&typeof x==="object"&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,ordered(x[k])])):x;
const same=(a,b)=>JSON.stringify(ordered(a))===JSON.stringify(ordered(b));
export const validActuals=x=>x&&typeof x==="object"&&!Array.isArray(x)&&Object.entries(x).every(([year,amount])=>/^\d{4}$/.test(year)&&+year>=2000&&+year<=2300&&typeof amount==="number"&&Number.isFinite(amount)&&Math.abs(amount)<=1e15);
const normalized=x=>serializeSettings(importSettings(x,loadSettings()));

// The controlled PWA uses a worker message rather than a page fetch. Mobile
// WebKit can surface a caught same-origin fetch rejection as a page exception
// on reload or offline navigation. The worker never caches private plan data.
async function planWorker(){
 if(!navigator.serviceWorker||!window.isSecureContext)return null;
 const release=document.querySelector('meta[name="release"]')?.content;
 if(!/^[a-f0-9]{12}$/.test(release??""))return null;
 const matches=w=>w&&new URL(w.scriptURL).searchParams.get("v")===release;
 if(matches(navigator.serviceWorker.controller))return navigator.serviceWorker.controller;
 if(!document.getElementById("offlineStatus"))return null;
 let timer;
 try{
  const registration=await Promise.race([navigator.serviceWorker.ready,new Promise(resolve=>{timer=setTimeout(()=>resolve(null),6000);})]);
  return matches(registration?.active)?registration.active:null;
 }finally{clearTimeout(timer)}
}
function viaWorker(worker,method,body){
 return new Promise((resolve,reject)=>{
  const channel=new MessageChannel();let timer,done=false;
  const finish=(value,error)=>{if(done)return;done=true;clearTimeout(timer);channel.port1.onmessage=null;channel.port1.close();error?reject(error):resolve(value);};
  timer=setTimeout(()=>finish(null,Error("Plan unavailable")),6500);
  channel.port1.onmessage=e=>{
   const {status,value}=e.data??{};
   if(status===409)finish({conflict:true});
   else if(status===200)finish(value);
   else finish(null,Error("Plan unavailable"));
  };
  try{worker.postMessage({kind:"wealth-private-plan",method,body:body?JSON.stringify(body):null},[channel.port2]);}
  catch(error){finish(null,error);}
 });
}
async function request(method="GET",body){
 const worker=await planWorker();
 if(worker)return viaWorker(worker,method,body);
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),5000);
 try{
  const get=()=>fetch(endpoint,{cache:"no-store",credentials:"same-origin",mode:"same-origin",signal:controller.signal});
  if(method==="PUT"&&!directChallenge){const r=await get();if(r.ok)directChallenge=r.headers.get("X-Wealth-Plan-CSRF");}
  if(method==="PUT"&&!directChallenge)throw Error("Plan challenge unavailable");
  const response=method==="GET"?await get():await fetch(endpoint,{method,cache:"no-store",credentials:"same-origin",mode:"same-origin",signal:controller.signal,
   headers:{"Content-Type":"application/json","X-Wealth-Plan-CSRF":directChallenge},body:JSON.stringify(body)});
  if(method==="GET"&&response.ok)directChallenge=response.headers.get("X-Wealth-Plan-CSRF");
  if(response.status===403)directChallenge=null;
  if(response.status===409)return {conflict:true};
  if(!response.ok)throw Error("Plan unavailable");
  return await response.json();
 }finally{clearTimeout(timer)}
}

// One source of truth when online. Browser storage is a cache plus explicit
// pending offline edits; a stale device cannot replace unseen server changes.
export function connectPlan({onChange=()=>{},status=()=>{},hadLocal=false}={}){
 const meta=readMeta();
 let revision=Number.isInteger(meta.revision)&&meta.revision>=0?meta.revision:null;
 let actuals=validActuals(meta.actuals)?{...meta.actuals}:{};
 let pending=meta.pending===true,applying=false,busy=false,conflict=null,timer=null;
 let lastLocal=serializeSettings(loadSettings());
 const get=()=>({...actuals});
 const remember=()=>{try{localStorage.setItem(cacheKey,JSON.stringify({revision,actuals,pending}));}catch{}};
 const notify=(message,kind="")=>status(message,kind);
 function apply(remote){
  applying=true;
  revision=remote.revision;actuals={...remote.actuals};pending=false;conflict=null;
  if(remote.settings){
   const quote=readFxCache(),p=remote.settings.parameters;
   // Cached public reference quote cannot silently reprice newly loaded DB
   // settings. Preserve matching FX metadata, invalidate differing cached rates.
   if(quote&&["fx","rmbfx","usdfx"].some(k=>p[k]!==quote[k]))try{localStorage.removeItem(fxCacheKey);}catch{}
   storeSettings(importSettings(remote.settings,loadSettings()));
  }
  lastLocal=serializeSettings(loadSettings());remember();
  applying=false;onChange();
  notify(revision?"数据库已同步":"尚未保存到数据库","saved");
 }
 async function pull(){
  const remote=await request();
  if(!Number.isInteger(remote.revision)||remote.revision<0||!validActuals(remote.actuals)||
     (remote.revision===0)!==(remote.settings===null))throw Error("Invalid plan");
  if(remote.settings)normalized(remote.settings);
  return remote;
 }
 function schedule(){clearTimeout(timer);timer=setTimeout(()=>{timer=null;sync();},450);}
 async function sync({force=false,server=false,overwrite=false}={}){
  clearTimeout(timer);timer=null;if(busy){if(force||pending)schedule();return;}
  busy=true;
  try{
   if(server){apply(await pull());return;}
   if(overwrite){const remote=await pull();revision=remote.revision;conflict=null;pending=true;remember();}
   if(conflict&&!overwrite){notify("另一台设备已修改。请选择使用服务器或保留本机。","conflict");return;}
   if(revision===null||!pending){
    const remote=await pull();
    if(remote.settings){
     if((pending&&revision!==remote.revision)||(force&&revision!==null&&revision!==remote.revision)){
      conflict=remote;notify("数据库有较新版本，未覆盖任何记录。","conflict");return;
     }
     if(!pending&&(remote.revision!==revision||!same(remote.actuals,actuals)||!same(normalized(remote.settings),serializeSettings(loadSettings()))))apply(remote);
     else if(!pending){revision=remote.revision;remember();}
    }else{
     if(!pending&&(hadLocal||force)){pending=true;hadLocal=false;}
     revision=0;remember();
    }
   }
   if(force)pending=true;
   if(!pending){notify(revision?"数据库已同步":"尚未保存到数据库","saved");return;}
   notify("正在保存到数据库…","saving");
   const sent={revision,settings:serializeSettings(loadSettings()),actuals:get()};
   const reply=await request("PUT",sent);
   if(reply.conflict){conflict=await pull();notify("另一台设备已修改。未覆盖任何记录。","conflict");return;}
   if(!Number.isInteger(reply.revision)||reply.revision<1)throw Error("Invalid revision");
   revision=reply.revision;
   pending=!same(sent.settings,serializeSettings(loadSettings()))||!same(sent.actuals,actuals);
   remember();notify(pending?"有待同步的修改":"数据库已保存",pending?"pending":"saved");if(pending)schedule();
  }catch{remember();notify(pending?"尚未同步 · 本机待保存，恢复连接后重试":"数据库暂不可用 · 使用本机缓存",pending?"pending":"cached");}
  finally{busy=false;}
 }
 function changed(){
  if(applying)return;
  const current=serializeSettings(loadSettings());
  if(same(current,lastLocal))return;
  const prior=lastLocal;lastLocal=current;
  if(revision===0&&!hadLocal&&!pending&&!Object.keys(actuals).length){
   const comparable=s=>{const {fx,rmbfx,usdfx,...p}=s.parameters;return {...s,parameters:p};};
   if(same(comparable(prior),comparable(current)))return;
  }
  pending=true;remember();notify("等待同步…","pending");schedule();
 }
 window.addEventListener("wealth-settings-changed",changed);
 window.addEventListener("storage",e=>{
  if(e.key===cacheKey||e.key===storageKey){
   // Another same-device tab may have saved. Re-read durable metadata before
   // any request and do not convert a server cache update into a new write.
   const next=readMeta();
   if(!busy&&!pending&&Number.isInteger(next.revision)&&next.revision>=0&&validActuals(next.actuals)){
    revision=next.revision;actuals={...next.actuals};pending=next.pending===true;lastLocal=serializeSettings(loadSettings());onChange();
   }
   sync();
  }
 });
 window.addEventListener("online",()=>sync());
 window.addEventListener("focus",()=>sync());
 document.addEventListener("visibilitychange",()=>{if(!document.hidden||pending)sync();});
 let polling=null;const startPolling=()=>{if(polling===null)polling=setInterval(()=>{if(!document.hidden&&navigator.onLine)sync();},30000);};
 startPolling();
 window.addEventListener("pagehide",()=>{clearInterval(polling);polling=null;if(pending)sync();});
 window.addEventListener("pageshow",e=>{if(e.persisted){startPolling();sync();}});

 const ready=sync();
 return {ready,actuals:get,save:()=>sync({force:true}),useServer:()=>sync({server:true}),overwrite:()=>sync({overwrite:true}),
  replaceActuals(values){
   if(!validActuals(values))throw Error("Invalid roadmap backup");
   actuals={...values};pending=true;remember();onChange();notify("等待同步…","pending");schedule();
  },
  record(year,amount){
   const next={...actuals,[String(year)]:amount};
   if(!validActuals(next))throw Error("Invalid year or amount");
   actuals=next;pending=true;remember();onChange();notify("等待同步…","pending");schedule();
  }};
}

// The roadmap compares nominal values on the same calendar-year basis, even
// when other charts are switched to real purchasing power.
export function roadmapPoints(route,start,actuals={}){
 return (route?.annual??[]).map(row=>{
  const year=start+row.year,actual=Object.hasOwn(actuals,year)?actuals[year]:null;
  const target=row.total,difference=actual===null?null:actual-target;
  return {year,target,actual,difference,status:actual===null?"unrecorded":difference>=0?"reached":"behind"};
 });
}
