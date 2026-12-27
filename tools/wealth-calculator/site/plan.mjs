import {logDiagnostic} from "./diagnostics.mjs";
import {simulate,simulateRetirement,routeDefs} from "./model.mjs";
import {loadSettings,serializeSettings,storeSettings,importSettings,storageKey,fxCacheKey,readFxCache} from "./parameters.mjs";
const cacheKey="wealth-calculator:plan-v1";
// The entered balances are a December snapshot, not an opening ledger.
// Estimate only this year's saving capacity. Never feed these flows or
// simulated balances into the actual projection. A route is replaced on
// parameter changes, but shared on FX display changes and report refreshes.
const baseMonths=new WeakMap(),workingMonths=new WeakMap();
export function ibkrMonths(year,route,p){
 const index=year-p.start-1;
 if(index>=0){
  // Replay only the selected working path with pre-tax bonus set to zero.
  // The normal projection retains all bonus income and regular payments.
  let months=route.months;
  if(p.bonus&&index<p.fiWorkYears){
   if(!workingMonths.has(route)){
    const fiRoute=routeDefs.findIndex(r=>r.id===route.id);
    workingMonths.set(route,simulateRetirement({...p,fiRoute,bonus:0,fiYears:0}).fullMonths);
   }
   months=workingMonths.get(route);
  }
  return months.slice(index*12,index*12+12);
 }
 if(!baseMonths.has(route)){
  const scenario=routeDefs.find(r=>r.id===route.id);
  // Month zero of the real move / sale / retirement clock is NEXT January.
  // This isolated run starts one year earlier, at uninflated input rates.
  const inputs={...p,start:year-1,years:1,currentAge:p.currentAge-1,
   move:p.move+12,sellNZ:p.sellNZ+12,sellAU:p.sellAU+12,chinaSellYear:0};
  baseMonths.set(route,simulate({...inputs,bonus:0},scenario).months);
 }
 return baseMonths.get(route);
}
export function plannedInvestment(month){
 // Model dca is net new IBKR principal after tax, deficit repayment and
 // voluntary Super. It excludes growth, rollovers and sale proceeds.
 if(!month)return null;
 if(month.retired)return 0;
 const net=month.dca-month.kiwiPension-month.superPension-month.dividendCash;
 return Number.isFinite(net)?Math.max(0,net):null;
}
// Sum the full year before rounding, including months still ahead.
export function annualInvestment(year,route,p){
 const values=ibkrMonths(year,route,p).map(plannedInvestment);
 return values.length===12&&!values.includes(null)?Math.round(values.reduce((a,b)=>a+b,0)*100)/100:null;
}
const readMeta=()=>{try{return JSON.parse(localStorage.getItem(cacheKey))??{}}catch{logDiagnostic("storage-read");return {}}};
let directChallenge=null;
const endpoint=new URL("./api/plan",typeof location==="undefined"?"https://example.test/":location.href);
const ordered=x=>x&&typeof x==="object"&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,ordered(x[k])])):x;
const same=(a,b)=>JSON.stringify(ordered(a))===JSON.stringify(ordered(b));
// Cache-integrity hint, not authentication. A missing or changed local
// snapshot requests the full authoritative document, even at the same revision.
export function planCacheSignature(settings,actuals){
 const value=JSON.stringify(ordered({settings,actuals}));let hash=2166136261;
 for(let i=0;i<value.length;i++)hash=Math.imul(hash^value.charCodeAt(i),16777619);
 return value.length+":"+(hash>>>0).toString(16);
}
const currencies=["NZD","AUD","RMB","USD"];
const validAmount=x=>typeof x==="number"&&Number.isFinite(x)&&Math.abs(x)<=1e15;
export const validActual=x=>validAmount(x)||!!(x&&typeof x==="object"&&!Array.isArray(x)&&Object.keys(x).length===2&&Object.hasOwn(x,"amount")&&Object.hasOwn(x,"currency")&&validAmount(x.amount)&&currencies.includes(x.currency));
export const validActuals=x=>!!(x&&typeof x==="object"&&!Array.isArray(x)&&Object.entries(x).every(([year,amount])=>/^\d{4}$/.test(year)&&+year>=2000&&+year<=2300&&validActual(amount)));
// Numeric v1 values are always NZD, irrespective of current base currency.
export const actualRecord=value=>validAmount(value)?{amount:value,currency:"NZD"}:validActual(value)?{...value}:null;
export function roadmapFx(p,currency){
 const rate={NZD:1,AUD:1/p?.fx,RMB:p?.rmbfx,USD:p?.usdfx}[currency];
 return Number.isFinite(rate)&&rate>0?rate:null;
}
export function actualInNzd(value,p){
 const record=actualRecord(value),factor=record&&roadmapFx(p,record.currency);
 const converted=factor?record.amount/factor:null;
 return Number.isFinite(converted)?converted:null;
}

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
 }catch(error){logDiagnostic("plan-network");throw error;}finally{clearTimeout(timer)}
}
function viaWorker(worker,method,body,knownRevision){
 return new Promise((resolve,reject)=>{
  const channel=new MessageChannel();let timer,done=false;
  const finish=(value,error)=>{if(done)return;done=true;clearTimeout(timer);channel.port1.onmessage=null;channel.port1.close();error?reject(error):resolve(value);};
  timer=setTimeout(()=>{logDiagnostic("plan-timeout");finish(null,Error("Plan unavailable"));},6500);
  channel.port1.onmessage=e=>{
   const {status,value}=e.data??{};
   if(status===409){logDiagnostic("plan-conflict");finish({conflict:true});}
   else if(status===200)finish(value);
   else{logDiagnostic(status===401||status===403?"plan-auth":status?"plan-http":"plan-network");finish(null,Error("Plan unavailable"));}
  };
  try{worker.postMessage({kind:"wealth-private-plan",method,body:body?JSON.stringify(body):null,knownRevision},[channel.port2]);}
  catch(error){logDiagnostic("plan-network");finish(null,error);}
 });
}
async function request(method="GET",body,knownRevision=null){
 const worker=await planWorker();
 if(worker)return viaWorker(worker,method,body,knownRevision);
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),5000);
 try{
  const get=()=>fetch(endpoint,{cache:"no-store",credentials:"same-origin",mode:"same-origin",signal:controller.signal,...(knownRevision!=null?{headers:{"X-Wealth-Plan-Known-Revision":String(knownRevision)}}:{})});
  if(method==="PUT"&&!directChallenge){const r=await get();if(r.ok)directChallenge=r.headers.get("X-Wealth-Plan-CSRF");}
  if(method==="PUT"&&!directChallenge){logDiagnostic("plan-auth");throw Error("Plan challenge unavailable");}
  const response=method==="GET"?await get():await fetch(endpoint,{method,cache:"no-store",credentials:"same-origin",mode:"same-origin",signal:controller.signal,
   headers:{"Content-Type":"application/json","X-Wealth-Plan-CSRF":directChallenge},body:JSON.stringify(body)});
  if(method==="GET"&&response.ok)directChallenge=response.headers.get("X-Wealth-Plan-CSRF");
  if(response.status===403)directChallenge=null;
  if(response.status===409){logDiagnostic("plan-conflict");return {conflict:true};}
  if(!response.ok){logDiagnostic(response.status===401||response.status===403?"plan-auth":"plan-http");throw Error("Plan unavailable");}
  try{return await response.json();}catch(error){logDiagnostic("plan-invalid");throw error;}
 }catch(error){if(controller.signal.aborted)logDiagnostic("plan-timeout");else if(error instanceof TypeError)logDiagnostic("plan-network");throw error;}finally{clearTimeout(timer)}
}

// One source of truth when online. Browser storage is a cache plus explicit
// pending offline edits; a stale device cannot replace unseen server changes.
export function connectPlan({onChange=()=>{},status=()=>{},hadLocal=false}={}){
 const meta=readMeta();
 let revision=Number.isSafeInteger(meta.revision)&&meta.revision>=0?meta.revision:null;
 let actuals=validActuals(meta.actuals)?{...meta.actuals}:{};
 let pending=meta.pending===true,applying=false,busy=false,conflict=null,timer=null;
 let lastLocal=serializeSettings(loadSettings());
 let verified=revision>0&&hadLocal&&!pending&&validActuals(meta.actuals)&&meta.signature===planCacheSignature(lastLocal,actuals);
 function knownRevision(){
  if(!verified||pending||!(revision>0))return null;
  const stored=readMeta();
  return stored.revision===revision&&stored.signature===planCacheSignature(serializeSettings(loadSettings()),actuals)?revision:null;
 }
 const get=()=>({...actuals});
 const remember=()=>{try{localStorage.setItem(cacheKey,JSON.stringify({revision,actuals,pending,signature:verified&&!pending?planCacheSignature(serializeSettings(loadSettings()),actuals):null}));}catch{logDiagnostic("storage-write");}};
 const notify=(message,kind="")=>status(message,kind);
 function apply(remote){
  applying=true;
  revision=remote.revision;actuals={...remote.actuals};pending=false;conflict=null;verified=revision>0;
  if(remote.settings){
   const quote=readFxCache(),p=remote.settings.parameters;
   // Cached public reference quote cannot silently reprice newly loaded DB
   // settings. Preserve matching FX metadata, invalidate differing cached rates.
   if(quote&&["fx","rmbfx","usdfx"].some(k=>p[k]!==quote[k]))try{localStorage.removeItem(fxCacheKey);}catch{}
   if(!storeSettings(importSettings(remote.settings,loadSettings())))verified=false;
  }
  lastLocal=serializeSettings(loadSettings());remember();
  applying=false;onChange();
  notify(revision?"数据库已同步":"尚未保存到数据库","saved");
 }
 async function pull(known=null){
  const remote=await request("GET",undefined,known);
  if(remote?.unchanged===true){
   if(known===null||remote.revision!==known||Object.keys(remote).length!==2)throw Error("Invalid plan revision");
   return remote;
  }
  if(!Number.isSafeInteger(remote.revision)||remote.revision<0||!validActuals(remote.actuals)||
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
    const remote=await pull(force?null:knownRevision());
    if(remote.unchanged===true){
     // The exact verified cache is still current; no full document download
     // and no render, storage rewrite or database write are needed.
    }else if(remote.settings){
     if((pending&&revision!==remote.revision)||(force&&revision!==null&&revision!==remote.revision)){
      conflict=remote;notify("数据库有较新版本，未覆盖任何记录。","conflict");return;
     }
     if(!pending&&(remote.revision!==revision||!same(remote.actuals,actuals)||!same(normalized(remote.settings),serializeSettings(loadSettings()))))apply(remote);
     else if(!pending){revision=remote.revision;verified=true;remember();}
    }else{
     if(!pending&&(hadLocal||force)){pending=true;hadLocal=false;}
     revision=0;verified=false;remember();
    }
   }
   if(force)pending=true;
   if(!pending){notify(revision?"数据库已同步":"尚未保存到数据库","saved");return;}
   notify("正在保存到数据库…","saving");
   const sent={revision,settings:serializeSettings(loadSettings()),actuals:get()};
   const reply=await request("PUT",sent);
   if(reply.conflict){conflict=await pull();notify("另一台设备已修改。未覆盖任何记录。","conflict");return;}
   if(!Number.isSafeInteger(reply.revision)||reply.revision<1)throw Error("Invalid revision");
   revision=reply.revision;
   pending=!same(sent.settings,serializeSettings(loadSettings()))||!same(sent.actuals,actuals);
   verified=!pending;remember();notify(pending?"有待同步的修改":"数据库已保存",pending?"pending":"saved");if(pending)schedule();
  }catch{logDiagnostic("plan-sync");remember();notify(pending?"尚未同步 · 本机待保存，恢复连接后重试":"数据库暂不可用 · 使用本机缓存",pending?"pending":"cached");}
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
  pending=true;verified=false;remember();notify("等待同步…","pending");schedule();
 }
 window.addEventListener("wealth-settings-changed",changed);
 window.addEventListener("storage",e=>{
  if(e.key===cacheKey||e.key===storageKey){
   // Another same-device tab may have saved. Re-read durable metadata before
   // any request and do not convert a server cache update into a new write.
   const next=readMeta();
   if(!busy&&!pending&&Number.isSafeInteger(next.revision)&&next.revision>=0&&validActuals(next.actuals)){
    revision=next.revision;actuals={...next.actuals};pending=next.pending===true;lastLocal=serializeSettings(loadSettings());verified=revision>0&&!pending&&next.signature===planCacheSignature(lastLocal,actuals);onChange();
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
 return {ready,actuals:get,retry:()=>sync(),save:()=>sync({force:true}),useServer:()=>sync({server:true}),overwrite:()=>sync({overwrite:true}),
  replaceActuals(values){
   if(!validActuals(values))throw Error("Invalid roadmap backup");
   actuals={...values};pending=true;remember();onChange();notify("等待同步…","pending");schedule();
  },
  record(year,amount,currency){
   const next={...actuals,[String(year)]:{amount,currency}};
   if(!validActuals(next))throw Error("Invalid year or amount");
   actuals=next;pending=true;remember();onChange();notify("等待同步…","pending");schedule();
  }};
}

// The roadmap compares nominal values on the same calendar-year basis, even
// when other charts are switched to real purchasing power.
export function roadmapPoints(route,start,actuals={},p){
 return (route?.annual??[]).map(row=>{
  const year=start+row.year,record=actualRecord(actuals[year]),actual=actualInNzd(actuals[year],p);
  const target=row.total,difference=actual===null?null:actual-target;
  return {year,target,actual,record,difference,status:!record?"unrecorded":actual===null?"rate-unavailable":difference>=0?"reached":"behind"};
 });
}

// No model projection or previous year's target can masquerade as actual net assets.
export function currentRoadmapSummary(points,actuals,p,year=new Date().getFullYear()){
 const target=points.find(point=>point.year===year)?.target??null;
 const latest=Object.keys(actuals).map(Number).filter(y=>y<=year).sort((a,b)=>b-a)[0]??null;
 const record=latest===null?null:actualRecord(actuals[latest]);
 const actual=record?actualInNzd(record,p):null;
 return {year,target,latest,record,actual,difference:actual===null||target===null?null:actual-target};
}
