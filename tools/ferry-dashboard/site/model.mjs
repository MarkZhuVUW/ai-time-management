import {holiday,atHolidayClosure,westHarbourReduced} from './holidays.mjs';
export const zone='Pacific/Auckland';
export const NEXT_DEPARTURE_COUNT=6;
export const routes={WSTH:'West Harbour',HOBS:'Hobsonville Point'};
const whCity='06:30 06:50 07:15 07:40 08:10 08:30 09:15 11:25 13:35 15:05 15:30 15:55 16:20 16:50 17:20 18:00';
const whHome='07:05 07:25 07:50 08:15 10:00 12:00 14:10 15:40 16:05 16:30 16:55 17:25 17:55 18:35';
const hbCity='06:25 07:05 07:45 08:25 09:05 11:05 13:05 15:05 15:45 16:25 17:05 17:45 18:25 19:05 19:45 20:25 21:05 23:05';
const hbHome='06:25 07:05 07:45 08:25 10:25 12:25 14:25 15:05 15:45 16:25 17:05 17:45 18:25 19:05 19:45 20:25 22:25';
const wkCity='08:35 10:35 12:35 14:35 17:35 19:35 21:35';
const wkHome='07:55 09:55 11:55 13:55 16:55 18:55 20:55';
export function localParts(now=new Date()){
 const p=Object.fromEntries(new Intl.DateTimeFormat('en-GB',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(now).map(x=>[x.type,x.value]));
 return {date:[p.year,p.month,p.day].join('-'),minute:Number(p.hour)*60+Number(p.minute),second:Number(p.second),time:p.hour+':'+p.minute};
}
export function addDate(date,n){const d=new Date(date+'T12:00:00Z');d.setUTCDate(d.getUTCDate()+n);return d.toISOString().slice(0,10)}
export function minutes(t){const [h,m]=t.split(':').map(Number);return h*60+m}
export function format(m){return String(Math.floor(m/60)%24).padStart(2,'0')+':'+String(m%60).padStart(2,'0')}
function fallbackRows(route,direction,times,duration){return times.trim().split(/ +/).filter(Boolean).map(t=>({route,direction,departure:t,arrival:format(minutes(t)+duration)}))}
export function fallback(date){
 const day=new Date(date+'T12:00:00Z').getUTCDay(),monthDay=date.slice(5);
 // PDF pattern only. Observed holidays and special events can differ; never label as verified for a specific date.
 const possibleHoliday=['01-01','01-02','02-06','04-25','12-25','12-26','12-27','12-28'].includes(monthDay);
 if(possibleHoliday||holiday(date))return [];
 const weekend=day===0||day===6;
 return [...(weekend?[]:[...fallbackRows('WSTH','city',whCity,35),...fallbackRows('WSTH','home',whHome+(day===5?' 21:00':''),35)]),...fallbackRows('HOBS','city',weekend?wkCity+(day===6?' 23:05':''):hbCity,30),...fallbackRows('HOBS','home',weekend?wkHome+(day===6?' 22:25':''):hbHome,30)];
}
export function scheduleFor(data,date){
 const official=!!data&&Object.hasOwn(data.days??{},date);
 // A date-specific AT shutdown announcement must also apply to cached GTFS
 // and PDF rows, before a fresh download succeeds or while offline.
 let rows=(official?data.days[date]:fallback(date)).filter(r=>!atHolidayClosure(r.route,date));
 if(westHarbourReduced(date)){
  // Dated operator timetable, not the normal PDF pattern. Preserve only unique
  // exact GTFS matches for live updates; unmatched published sailings have no
  // fabricated trip identifier and appear as scheduled, live status unknown.
  const published=[...fallbackRows('WSTH','city','07:40 09:15 11:25 13:35 15:30 16:50',35),
                   ...fallbackRows('WSTH','home','08:15 12:00 14:10 16:05 17:25',35)];
  const reduced=published.map(p=>{
   const matches=official?rows.filter(r=>r.route===p.route&&r.direction===p.direction&&r.departure===p.departure&&r.arrival===p.arrival):[];
   return {...(matches.length===1?matches[0]:p),holidayPublished:true};
  });
  rows=[...rows.filter(r=>r.route!=='WSTH'),...reduced];
 }
 return {rows,official};
}
export function upcoming(data,now,direction,count=NEXT_DEPARTURE_COUNT){
 const p=localParts(now);const rows=[];
 for(let i=0;i<4;i++){const date=addDate(p.date,i),s=scheduleFor(data,date);for(const r of s.rows){const delta=i*1440+minutes(r.departure)-p.minute;if(r.direction===direction&&(delta>0||(delta===0&&p.second===0)))rows.push({...r,date,delta,official:s.official});}}
 return rows.sort((a,b)=>a.delta-b.delta||a.route.localeCompare(b.route)).slice(0,count);
}
export function byDay(data,date,direction){const s=scheduleFor(data,date);return {...s,rows:s.rows.filter(r=>r.direction===direction).sort((a,b)=>minutes(a.departure)-minutes(b.departure)||a.route.localeCompare(b.route))}}
