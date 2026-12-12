import {SOURCE,extract,versionOf,covers} from './gtfs.mjs';

// The public Mobility Database catalog identifies mdb-1029 as the AT feed.
// The current public datasets bucket explicitly permits cross-origin GET/HEAD.
export const MIRROR='https://storage.googleapis.com/mobilitydata-datasets-prod/mdb-1029/latest.zip';
const MAX_BYTES=150_000_000;
const HOUR=3600000;
const candidates=[{url:SOURCE,label:'AT direct'},{url:MIRROR,label:'AT mirror'}];

async function request(fetcher,url,options,ms,consume){
 const controller=new AbortController();
 const timeout=setTimeout(()=>controller.abort(),ms);
 try{
  const response=await fetcher(url,{mode:'cors',cache:'no-store',signal:controller.signal,...options});
  if(!response.ok)throw Error('HTTP '+response.status);
  return await consume(response);
 }finally{clearTimeout(timeout)}
}

export async function refresh({cached,today,force=false},{fetcher=fetch,parse=extract,now=()=>Date.now(),headTimeout=8000,downloadTimeout=45000}={}){
 const covered=covers(cached,today);
 const checked=Date.parse(cached?.checkedAt||cached?.directFetchedAt||'');
 if(!force&&covered&&Number.isFinite(checked)&&now()-checked>=0&&now()-checked<HOUR){
  return {kind:'throttled'};
 }
 const errors=[];
 for(const {url,label} of candidates){
  try{
   // A validator belongs to exactly one URL. Never compare a mirror's ETag
   // with an official ETag, or claim a failed HEAD proves the data current.
   if(covered&&cached.validator&&cached.validatorSource===url){
    let version=null;
    try{version=await request(fetcher,url,{method:'HEAD'},headTimeout,r=>versionOf(r.headers))}catch{}
    if(version&&version===cached.validator){
     return {kind:'unchanged',label,checked:new Date(now()).toISOString()};
    }
   }
   const {buffer,validator,modified}=await request(fetcher,url,{},downloadTimeout,async r=>{
    if(Number(r.headers.get('content-length'))>MAX_BYTES)throw Error('Feed too large');
    const buffer=await r.arrayBuffer();
    if(buffer.byteLength>MAX_BYTES)throw Error('Feed too large');
    return {buffer,validator:versionOf(r.headers),modified:r.headers.get('last-modified')};
   });
   const schedule=await parse(buffer,today);
   if(!covers(schedule,today)||!Object.values(schedule.days).some(rows=>Array.isArray(rows)&&rows.length)){
    throw Error('Feed does not cover today');
   }
   // An older mirror must not replace a demonstrably newer cached feed.
   const previous=Date.parse(cached?.sourceModifiedAt||'');
   const next=Date.parse(modified||'');
   if(url===MIRROR&&covered&&Number.isFinite(previous)&&Number.isFinite(next)&&next<previous){
    throw Error('Mirror older than cached feed');
   }
   const stamp=new Date(now()).toISOString();
   return {kind:'fresh',label,schedule:{...schedule,validator,validatorSource:url,sourceModifiedAt:modified,transportSource:label,checkedAt:stamp,directFetchedAt:stamp}};
  }catch(e){errors.push(label+': '+String(e?.message||e))}
 }
 return {kind:'failed',message:errors.join(' | ')};
}

if(typeof self!=='undefined'&&typeof self.postMessage==='function'){
 self.onmessage=async ({data})=>{
  try{self.postMessage(await refresh(data))}
  catch(e){self.postMessage({kind:'failed',message:String(e?.message||e)})}
 };
}
