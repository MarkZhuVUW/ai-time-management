import {addDate,localParts} from './model.mjs';
export const SOURCE='https://gtfs.at.govt.nz/gtfs.zip';
const ROUTES=new Set(['HOBS','WSTH']);
const dec=new TextDecoder();
export function zipEntries(buffer){
 const v=new DataView(buffer),bytes=new Uint8Array(buffer);let e=bytes.length-22;
 for(;e>=Math.max(0,bytes.length-65557);e--)if(v.getUint32(e,true)===0x06054b50&&e+22+v.getUint16(e+20,true)===bytes.length)break;
 if(e<Math.max(0,bytes.length-65557))throw Error('Invalid ZIP');
 let pos=v.getUint32(e+16,true),count=v.getUint16(e+10,true);const out=new Map();
 for(let i=0;i<count;i++){
  if(v.getUint32(pos,true)!==0x02014b50)throw Error('Invalid central directory');
  const method=v.getUint16(pos+10,true),size=v.getUint32(pos+20,true),raw=v.getUint32(pos+24,true),n=v.getUint16(pos+28,true),extra=v.getUint16(pos+30,true),comment=v.getUint16(pos+32,true),offset=v.getUint32(pos+42,true);
  const name=dec.decode(bytes.subarray(pos+46,pos+46+n));
  if(v.getUint32(offset,true)!==0x04034b50)throw Error('Invalid local header');
  const start=offset+30+v.getUint16(offset+26,true)+v.getUint16(offset+28,true);
  if(start+size>bytes.length||raw>350_000_000||![0,8].includes(method))throw Error('Unsupported ZIP entry');
  out.set(name,{method,bytes:bytes.subarray(start,start+size)});pos+=46+n+extra+comment;
 }return out;
}
export function csvLine(line){
 const a=[];let s='',q=false;
 for(let i=0;i<line.length;i++){const c=line[i];if(c==='"'){if(q&&line[i+1]==='"'){s+='"';i++}else q=!q}else if(c===','&&!q){a.push(s);s=''}else s+=c}
 a.push(s);return a;
}
async function* lines(entry){
 if(!entry)return;
 let stream=new Blob([entry.bytes]).stream();
 if(entry.method===8)stream=stream.pipeThrough(new DecompressionStream('deflate-raw'));
 const reader=stream.pipeThrough(new TextDecoderStream()).getReader();let tail='';
 try{while(true){const {value,done}=await reader.read();if(done)break;const parts=(tail+value).split('\n');tail=parts.pop();for(const s of parts)yield s.replace(/\r$/,'')}if(tail)yield tail.replace(/\r$/,'')}finally{reader.releaseLock()}
}
async function* rows(entries,name){
 let header=null;for await(const line of lines(entries.get(name))){if(!line)continue;const a=csvLine(line);if(!header){header=a;header[0]=header[0].replace(/^\uFEFF/,'');continue}yield Object.fromEntries(header.map((k,i)=>[k,a[i]??'']))}
}
export function stopKind(name){
 const n=name.toLowerCase().replaceAll('-',' ');
 if(n.includes('hobsonville')&&/ferry|wharf|point/.test(n))return 'HOBS';
 if(n.includes('west harbour')&&/ferry|wharf|marina/.test(n))return 'WSTH';
 if(n.includes('downtown')&&/ferry|pier|terminal/.test(n))return 'CBD';return '';
}
function time(t){if(!/^(?:[0-3]\d|4[0-7]):[0-5]\d:[0-5]\d$/.test(t))throw Error('Invalid GTFS time');return t.slice(0,5)}
export async function extract(buffer,today=localParts().date,horizon=36){
 const z=zipEntries(buffer),routeIds=new Map(),trips=new Map(),stops=new Map(),seq=new Map(),journeys=[];
 for await(const r of rows(z,'routes.txt'))if(r.route_type==='4'&&ROUTES.has(r.route_short_name.trim().toUpperCase()))routeIds.set(r.route_id,r.route_short_name.trim().toUpperCase());
 if(new Set(routeIds.values()).size!==2)throw Error('Missing ferry routes');
 for await(const r of rows(z,'trips.txt'))if(routeIds.has(r.route_id))trips.set(r.trip_id,{route:routeIds.get(r.route_id),routeId:r.route_id,service:r.service_id});
 for await(const r of rows(z,'stops.txt'))stops.set(r.stop_id,stopKind(r.stop_name));
 for await(const r of rows(z,'stop_times.txt'))if(trips.has(r.trip_id)){if(!seq.has(r.trip_id))seq.set(r.trip_id,[]);seq.get(r.trip_id).push(r)}
 for(const [id,list] of seq){const {route,routeId,service}=trips.get(id);list.sort((a,b)=>Number(a.stop_sequence)-Number(b.stop_sequence));
  for(const [direction,origin,dest] of [['city',route,'CBD'],['home','CBD',route]]){
   const pairs=[];for(let i=0;i<list.length;i++){const r=list[i];if(stops.get(r.stop_id)!==origin||r.pickup_type==='1')continue;const target=list.slice(i+1).find(s=>stops.get(s.stop_id)===dest&&s.drop_off_type!=='1');if(target)pairs.push([r,target])}
   if(pairs.length){const [r,s]=direction==='city'?pairs.at(-1):pairs[0];journeys.push({service,row:{route,routeId,tripId:id,originStop:r.stop_id,destStop:s.stop_id,originSequence:Number(r.stop_sequence),destSequence:Number(s.stop_sequence),direction,departure:time(r.departure_time),arrival:time(s.arrival_time)}})}
  }
 }
 if(new Set(journeys.map(j=>j.row.route+j.row.direction)).size!==4)throw Error('Missing directions');
 const calendar=[],exceptions=new Map();for await(const r of rows(z,'calendar.txt'))calendar.push(r);
 for await(const r of rows(z,'calendar_dates.txt')){if(!exceptions.has(r.date))exceptions.set(r.date,new Map());exceptions.get(r.date).set(r.service_id,r.exception_type)}
 const days={};for(let i=0;i<horizon;i++){const date=addDate(today,i),key=date.replaceAll('-',''),dow=['sunday','monday','tuesday','wednesday','thursday','friday','saturday'][new Date(date+'T12:00:00Z').getUTCDay()];
  const covered=calendar.filter(r=>r.start_date<=key&&key<=r.end_date);if(!covered.length&&!exceptions.has(key))continue;
  const active=new Set(covered.filter(r=>r[dow]==='1').map(r=>r.service_id));for(const [s,f] of exceptions.get(key)??[]){if(f==='1')active.add(s);else if(f==='2')active.delete(s)}
  days[date]=[...new Map(journeys.filter(j=>active.has(j.service)).map(j=>[JSON.stringify(j.row),j.row])).values()].sort((a,b)=>a.departure.localeCompare(b.departure)||a.route.localeCompare(b.route)||a.direction.localeCompare(b.direction));
 }
 if(!Object.hasOwn(days,today)||!Object.values(days).some(d=>d.length))throw Error('Feed does not cover today');
 let feedVersion=null;for await(const r of rows(z,'feed_info.txt')){feedVersion=r.feed_version||null;break}
 return {generated:new Date().toISOString(),source:SOURCE,feedVersion,days};
}
export function versionOf(headers){return headers.get('etag')||headers.get('last-modified')||null}
export function covers(data,date){return !!data&&Object.hasOwn(data.days??{},date)}
