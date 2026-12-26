// Bounded device-local operational event counters, never user data or raw errors.
export const diagnosticStorageName='wealth-diagnostics-v1';
const DAY=86400000;
const codes=new Set(['error','resource','rejection','startup','storage-read','storage-write','settings-import','plan-http','plan-auth','plan-network','plan-timeout','plan-invalid','plan-sync','plan-conflict','expense-http','expense-network','expense-timeout','expense-invalid','expense-mount','fx-http','fx-network','fx-timeout','fx-invalid','release-failed','release-timeout']);
const utcDay=time=>new Date(time).toISOString().slice(0,10);
function clean(input,time){
 const first=utcDay(time-14*DAY),last=utcDay(time),out={};
 for(const [day,events] of Object.entries(input&&typeof input==='object'&&!Array.isArray(input)?input:{})){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day)||day<first||day>last||!events||typeof events!=='object')continue;
  const valid={};
  for(const [code,row] of Object.entries(events)){
   if(!codes.has(code)||!Number.isInteger(row?.count)||row.count<1||!Number.isFinite(row.last)||Math.abs(row.last)>8640000000000000||utcDay(row.last)!==day||row.last>time)continue;
   valid[code]={count:Math.min(row.count,9999),last:row.last};
  }
  if(Object.keys(valid).length)out[day]=valid;
 }
 return out;
}
export function createDiagnostics({storage=()=>globalThis.localStorage,clock=Date.now,warn=()=>console.warn('Wealth diagnostic storage unavailable')}={}){
 let degraded=false,memory={};
 const fail=()=>{if(!degraded){degraded=true;warn()}};
 const load=()=>{if(degraded)return clean(memory,clock());let raw;try{raw=storage().getItem(diagnosticStorageName)}catch{fail();return clean(memory,clock())}
  try{return clean(raw&&raw.length<=64000?JSON.parse(raw):memory,clock())}catch{return clean(memory,clock())}};
 const save=data=>{memory=data;if(degraded)return false;try{storage().setItem(diagnosticStorageName,JSON.stringify(data));return true}catch{fail();return false}};
 return {record(code){if(!codes.has(code))return false;const time=clock(),data=load(),day=utcDay(time),events=data[day]??={};events[code]={count:Math.min(9999,(events[code]?.count??0)+1),last:time};data[day]=events;return save(data);},read(){const data=load();save(data);return data;}};
}
const diagnostics=createDiagnostics();
export function logDiagnostic(code){if(typeof window!=='undefined')diagnostics.record(code);}
export function startDiagnostics(target,doc,log=diagnostics){
 log.read();
 target.addEventListener('error',e=>log.record(e.target===target?'error':'resource'),true);
 target.addEventListener('unhandledrejection',()=>log.record('rejection'));
 target.addEventListener('pageshow',()=>log.read());
 doc?.addEventListener('visibilitychange',()=>{if(!doc.hidden)log.read()});
}
if(typeof window!=='undefined'){startDiagnostics(window,document);window.wealthDiagnostic=logDiagnostic;}
