// Device-local, bounded operational counters. Never store error text, URLs,
// request contents, schedules, account data, or stack frames.
export const diagnosticStorageName='ferry-diagnostics-v1';
const DAY=86400000;
const codes=new Set(['error','rejection','resource','storage-read','storage-write','snapshot-http','snapshot-invalid','snapshot-network','snapshot-timeout','gtfs-unavailable','gtfs-worker','gtfs-timeout','realtime-http','realtime-invalid','realtime-network','realtime-timeout','pwa']);
const utcDay=time=>new Date(time).toISOString().slice(0,10);
function sanitize(input,time){
 const first=utcDay(time-14*DAY),last=utcDay(time),out={};
 for(const [day,events] of Object.entries(input&&typeof input==="object"&&!Array.isArray(input)?input:{})){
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
export function createDiagnostics({storage=()=>globalThis.localStorage,clock=Date.now,warn=()=>console.warn('Ferry diagnostic storage unavailable')}={}){
 let failed=false,memory={};
 const failure=()=>{if(!failed){failed=true;warn()}};
 const load=()=>{if(failed)return sanitize(memory,clock());let value;try{value=storage().getItem(diagnosticStorageName)}catch{failure();return sanitize(memory,clock())}
  try{return sanitize(value?JSON.parse(value):memory,clock())}catch{return sanitize(memory,clock())}};
 const save=data=>{memory=data;if(failed)return false;try{storage().setItem(diagnosticStorageName,JSON.stringify(data));return true}catch{failure();return false}};
 return {
  record(code){if(!codes.has(code))return false;const time=clock(),data=load(),day=utcDay(time),events=data[day]??={};const prev=events[code];events[code]={count:Math.min(9999,(prev?.count??0)+1),last:time};data[day]=events;return save(data);},
  read(){const data=load();save(data);return data;}
 };
}
export const diagnostics=createDiagnostics();
export function startDiagnostics(target=globalThis,document=globalThis.document,log=diagnostics){
 log.read();
 target.addEventListener('error',event=>log.record(event.target===target?'error':'resource'),true);
 target.addEventListener('unhandledrejection',()=>log.record('rejection'));
 target.addEventListener('pageshow',()=>log.read());
 document?.addEventListener('visibilitychange',()=>{if(!document.hidden)log.read()});
}

if(typeof window!=="undefined")startDiagnostics(window,window.document);
