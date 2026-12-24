import {localParts,minutes,format,addDate,NEXT_DEPARTURE_COUNT} from './model.mjs';
const cancelled=x=>x===3||x==='3'||x==='CANCELED'||x==='CANCELLED';
const skipped=x=>cancelled(x)||x===1||x==='1'||x==='SKIPPED';
const number=x=>(typeof x==='number'||(typeof x==='string'&&x.trim()!==''))&&Number.isFinite(Number(x))?Number(x):null;
const list=x=>Array.isArray(x)?x:[];
export function fresh(feed,now=new Date(),limit=120){
 const stamp=number(feed?.header?.timestamp),age=now.getTime()/1000-stamp;
 return !!feed&&Array.isArray(feed.entity)&&stamp!==null&&age>=-30&&age<=limit;
}
export function tripStatus(row,date,feed,now=new Date()){
 const unknown={status:'unknown'};
 if(!row.tripId||!fresh(feed,now))return unknown;
 const today=localParts(now).date;
 const candidates=feed.entity.map(e=>e?.trip_update).filter(u=>{
  if(!u||u.trip?.trip_id!==row.tripId)return false;
  if(u.trip.route_id&&row.routeId&&u.trip.route_id!==row.routeId)return false;
  if(u.trip.start_date)return u.trip.start_date===date.replaceAll('-','');
  // Without a service date, only consider today's normal-hour service.
  return date===today&&minutes(row.departure)<1440;
 });
 if(candidates.length!==1)return unknown;
 const u=candidates[0];
 // A fresh full feed explicitly carrying a cancellation remains authoritative even if the cancellation was recorded hours ago.
 if(cancelled(u.trip.schedule_relationship))return {status:'cancelled'};
 if(u.timestamp!=null&&!fresh({header:{timestamp:u.timestamp},entity:[]},now))return unknown;
 const stops=list(u.stop_time_update).filter(s=>s&&typeof s==='object');
 const match=(s,id,seq)=>s.stop_sequence!=null&&Number.isFinite(seq)?Number(s.stop_sequence)===seq:s.stop_id===id;
 const origin=stops.find(s=>match(s,row.originStop,row.originSequence));
 const dest=stops.find(s=>match(s,row.destStop,row.destSequence));
 if(skipped(origin?.schedule_relationship)||skipped(dest?.schedule_relationship))return {status:'cancelled'};
 const dep=origin?.departure,arr=dest?.arrival;
 function prediction(event,scheduled){
  const epoch=number(event?.time);
  const instant=epoch!==null&&epoch>0?new Date(epoch*1000):null;
  if(instant&&!Number.isNaN(instant.getTime())){
   const p=localParts(instant);
   const dayDiff=Math.round((Date.parse(p.date)-Date.parse(date))/86400000);
   return dayDiff*1440+p.minute;
  }
  const delay=number(event?.delay);
  return delay===null?null:minutes(scheduled)+Math.round(delay/60);
 }
 const depMinute=prediction(dep,row.departure),arrMinute=prediction(arr,row.arrival);
 if(depMinute===null&&arrMinute===null)return unknown;
 return {status:'live',depMinute,arrMinute,delay:depMinute===null?null:depMinute-minutes(row.departure)};
}
export function alertsFor(data,feed,now=new Date()){
 if(!fresh(feed,now,300))return [];
 const rows=Object.values(data?.days??{}).flat(),ids=new Set(rows.map(r=>r.routeId).filter(Boolean)),trips=new Set(rows.map(r=>r.tripId).filter(Boolean));
 const t=now.getTime()/1000;
 const translation=x=>{
  const texts=list(x?.translation).filter(t=>typeof t?.text==='string'&&t.text.trim());
  return texts.find(t=>t.language==='en')?.text??texts[0]?.text??'';
 };
 return feed.entity.map(e=>e?.alert).filter(a=>a&&(a.active_period==null||
  (Array.isArray(a.active_period)&&(!a.active_period.length||a.active_period.some(p=>p&&
   (p.start==null||(number(p.start)!==null&&number(p.start)<=t))&&
   (p.end==null||(number(p.end)!==null&&number(p.end)>=t)))))))
 .filter(a=>list(a.informed_entity).some(e=>e&&(ids.has(e.route_id)||trips.has(e.trip?.trip_id)||number(e.route_type)===4)))
 .map(a=>({title:translation(a.header_text),description:translation(a.description_text)})).filter(a=>a.title||a.description);
}
export function liveUpcoming(data,now,direction,feed,count=NEXT_DEPARTURE_COUNT){
 const p=localParts(now),rows=[];
 // Include the preceding service day for GTFS departures after midnight.
 for(let i=-1;i<4;i++){
  const date=addDate(p.date,i),s=data?.days?.[date];
  if(i===-1&&!s)continue;
  // Fallback uses the same model as the regular timetable.
  const info=scheduleForLive(data,date);
  for(const r of info.rows){
   if(r.direction!==direction)continue;
   const rt=tripStatus(r,date,feed,now);
   if(rt.status==='cancelled')continue;
   const delta=i*1440+(rt.depMinute??minutes(r.departure))-p.minute;
   if(delta>0||(delta===0&&p.second===0))rows.push({...r,date,delta,official:info.official,rt});
  }
 }
 return rows.sort((a,b)=>a.delta-b.delta||a.route.localeCompare(b.route)).slice(0,count);
}
import {scheduleFor as scheduleForLive} from './model.mjs';
export function displayTime(value,scheduled){return value==null?scheduled:format((value%1440+1440)%1440)}
