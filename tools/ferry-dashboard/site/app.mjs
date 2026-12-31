import {diagnostics} from './diagnostics.mjs';
import {localParts,addDate,byDay,routes} from './model.mjs';
import {tripStatus,liveUpcoming,alertsFor,displayTime,fresh} from './realtime.mjs';
import {endpoint} from './realtime-config.mjs';
import {holiday,holidayCoverage,monthCells,shiftMonth,emptyFerrySchedule,westHarbourReduced} from './holidays.mjs';
const log=code=>diagnostics.record(code);
let rt=null,rtAlerts=null,rtBusy=false,rtMessage=endpoint?'Checking live status…':'Live API not configured';
const $=id=>document.getElementById(id);
let data=null,direction='city',selectedDate=localParts().date,refreshState='Checking AT…',inflight=null;
const SCHEDULE_STORAGE_NAME='ferry-schedule-v3';
try{data=JSON.parse(localStorage.getItem(SCHEDULE_STORAGE_NAME)||'null')}catch{log('storage-read')}
function persist(){try{if(data)localStorage.setItem(SCHEDULE_STORAGE_NAME,JSON.stringify(data))}catch{log('storage-write')}}
try{direction=localStorage.getItem('ferry-direction')==='home'?'home':'city'}catch{log('storage-read')}
let minDate=localParts().date,maxDate=addDate(minDate,35);
function el(tag,cls,text){const x=document.createElement(tag);if(cls)x.className=cls;if(text!==undefined)x.textContent=text;return x}
let calendarMonth=selectedDate.slice(0,7), calendarKey='';
function selectDate(date){
 if(date<minDate||date>maxDate)return;
 selectedDate=date;calendarMonth=date.slice(0,7);render();
 // The selected button was replaced when the calendar was rebuilt.
 $('calendarDays').querySelector('.selected')?.focus({preventScroll:true});
}
function changeMonth(delta){
 const first=shiftMonth(calendarMonth,delta)+'-01';
 selectDate(first<minDate?minDate:first);
}
const tableDate=el('time','routehead');
tableDate.id='tableDate';tableDate.setAttribute('role','status');
$('table').before(tableDate);
function renderCalendar(){
 const min=minDate,max=maxDate;
 if(calendarMonth<min.slice(0,7))calendarMonth=min.slice(0,7);if(calendarMonth>max.slice(0,7))calendarMonth=max.slice(0,7);
 const key=[calendarMonth,selectedDate,min,max].join('|');if(calendarKey===key)return;calendarKey=key;
 tableDate.dateTime=selectedDate;
 tableDate.textContent=new Date(selectedDate+'T12:00:00Z').toLocaleDateString('en-NZ',{weekday:'short',day:'numeric',month:'short',year:'numeric',timeZone:'UTC'});
 $('calendarMonth').textContent=new Date(calendarMonth+'-01T12:00:00Z').toLocaleDateString('en-NZ',{month:'long',year:'numeric',timeZone:'UTC'});
 $('prevMonth').disabled=calendarMonth<=min.slice(0,7);$('nextMonth').disabled=calendarMonth>=max.slice(0,7);
 const grid=$('calendarDays');grid.replaceChildren(...['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(d=>el('span','calendarWeekday',d)));
 const names=[];
 for(const c of monthCells(calendarMonth)){
  if(!c.inMonth){grid.append(el('span','calendarBlank',''));continue}
  const b=el('button','calendarDay'+(c.holiday?' publicHoliday':'')+(c.date===selectedDate?' selected':''),String(c.day));b.type='button';b.disabled=c.date<min||c.date>max;b.setAttribute('aria-pressed',String(c.date===selectedDate));b.setAttribute('aria-label',c.date+(c.holiday?' · '+c.holiday:''));b.title=c.holiday??c.date;b.onclick=()=>selectDate(c.date);grid.append(b);
  if(c.holiday)names.push(Number(c.date.slice(-2))+' '+c.holiday);
 }
 const legend=$('holidayLegend');legend.textContent=holidayCoverage(calendarMonth+'-01')?(names.length?'Public holidays · '+names.join(' • '):'No Auckland public holidays this month'):'Holiday dates not yet verified for this year';
 const name=holiday(selectedDate),notice=$('selectedHoliday');notice.hidden=!name;notice.textContent=name?name+' · Check holiday ferry timetable.':'';
}
$('prevMonth').onclick=()=>changeMonth(-1);$('nextMonth').onclick=()=>changeMonth(1);
function choose(d){direction=d;try{localStorage.setItem('ferry-direction',d)}catch{log('storage-write')}render()}
function trip(r,next=false){
 const status=r.rt??tripStatus(r,r.date??selectedDate,rt),card=el('article','trip '+r.direction+' '+status.status);
 const left=el('div'),dep=displayTime(status.depMinute,r.departure),arr=displayTime(status.arrMinute,r.arrival);
 const cancelled=status.status==='cancelled',live=status.status==='live';
 if(next)left.append(el('strong','',routes[r.route]));
 else card.setAttribute('aria-label',routes[r.route]);
 if(next||cancelled||live)left.append(el('div','times',(live?'Scheduled ':'')+r.departure+' → '+r.arrival+(next?' · '+(r.date===localParts().date?'Today':r.date):'')));
 let label=cancelled?'Not boarding':r.holidayPublished?'Holiday timetable · live status unknown':r.official===false?'PDF pattern · live status unknown':'Scheduled · live status unknown';
 if(live){
  label=status.delay>0?'Delayed '+status.delay+'m':status.delay<0?'Early '+(-status.delay)+'m':status.depMinute==null?'Arrival prediction':'Live prediction';
  if(next)label+=' · '+(status.depMinute==null?'Scheduled departure':dep)+' → '+(status.arrMinute==null?'Scheduled arrival':arr);
 }
 left.append(el('div','tripstatus',label));
 const right=el('div','count',cancelled?'✕':next?(r.delta===0?'Now':r.delta<60?r.delta+'m':Math.floor(r.delta/60)+'h '+r.delta%60+'m'):dep);
 if(live&&!next&&status.depMinute==null)right.append(el('small','','scheduled departure'));
 right.append(el('small','',cancelled?'Cancelled':next?'until departure':arr+(live&&status.arrMinute==null?' scheduled arrival':' arrival')));
 card.append(left,right);return card
}
function render(){
 const now=new Date(),p=localParts(now);
 if(minDate!==p.date){
  const followingToday=selectedDate===minDate;
  minDate=p.date;maxDate=addDate(minDate,35);
  if(followingToday||selectedDate<minDate||selectedDate>maxDate){
   selectedDate=minDate;calendarMonth=minDate.slice(0,7);
  }
 }
 renderCalendar();
 $('clock').textContent=p.date+' · '+p.time+' Auckland time';
 for(const d of ['city','home'])$(d).setAttribute('aria-pressed',String(direction===d));
 $('directionLabel').textContent=direction==='city'?'→ Downtown':'→ West Auckland';
 const next=liveUpcoming(data,now,direction,rt);$('next').replaceChildren(...(next.length?next.map(r=>trip(r,true)):[el('div','empty','No known departures. Check AT.')]));
 const full=byDay(data,selectedDate,direction);const status=data&&full.official?'AT GTFS schedule · '+(data.transportSource==='AT mirror'?'mirror downloaded ':data.directFetchedAt?'downloaded ':'snapshot ')+new Date(data.directFetchedAt||data.generated).toLocaleString('en-NZ',{timeZone:'Pacific/Auckland',dateStyle:'short',timeStyle:'short'}):'PDF fallback · regular pattern only, not date-verified';
 $('dataStatus').textContent=(westHarbourReduced(selectedDate)?'West Harbour: Belaire reduced timetable · ':'')+status+' · '+refreshState+' · '+(!navigator.onLine?'Live status unavailable offline':fresh(rt,now)?'Live trip feed available; unreported trips unknown':rt?'Live feed stale · status unknown':rtMessage);
 $('alerts').replaceChildren(...alertsFor(data,rtAlerts,now).map(a=>{const x=el('div','notice servicealert');x.append(el('strong','',a.title),el('p','',a.description));return x}));
 const table=$('table');table.replaceChildren();
 for(const route of Object.keys(routes)){
  const entries=full.rows.filter(r=>r.route===route);
  if(entries.length){
   table.append(el('div','routehead',routes[route]+' · '+entries.length+' sailings'));
   for(const r of entries)table.append(trip({...r,official:full.official}));
  }else{
   const empty=emptyFerrySchedule(route,selectedDate,full.official);
   table.append(el('div','routehead',routes[route]+(empty.showCount?' · 0 sailings':'')),el('div','empty',empty.message));
  }
 }
}
$('city').onclick=()=>choose('city');$('home').onclick=()=>choose('home');
async function snapshot(){
 const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),5000);
 try{const r=await fetch('./schedule.json',{cache:'no-cache',signal:controller.signal});if(!r.ok){if(r.status!==404&&navigator.onLine)log('snapshot-http');return}const j=await r.json();if(!j?.days||typeof j.generated!=='string'){log('snapshot-invalid');return}if((!data||Date.parse(j.generated)>Date.parse(data.generated))){data=j;persist();render()}}catch(error){if(navigator.onLine)log(error?.name==='AbortError'?'snapshot-timeout':error?.name==='SyntaxError'?'snapshot-invalid':'snapshot-network')}finally{clearTimeout(timeout)}
}
async function load(force=false){
 if(inflight)return inflight;
 refreshState='Checking AT…';$('refresh').disabled=true;render();
 inflight=(async()=>{
  await snapshot();
  if(!navigator.onLine){refreshState='Offline · cached data';return}
  await new Promise(resolve=>{
   let worker;let timeout;
   const finish=()=>{clearTimeout(timeout);worker?.terminate();resolve()};
   try{
    worker=new Worker('./gtfs-worker.mjs',{type:'module'});
    worker.onmessage=({data:m})=>{
     if(m.kind==='fresh'){data=m.schedule;persist();refreshState=m.label==='AT mirror'?'AT mirror downloaded · daily mirror, not live':'Downloaded from AT just now'}
     else if(m.kind==='unchanged'){data={...data,checkedAt:m.checked};persist();refreshState=m.label+' version checked · unchanged'}
     else if(m.kind==='throttled'){refreshState='Recently downloaded · next full check within 1 hour'}
     else {refreshState='AT and mirror refresh unavailable · cached/snapshot data';log('gtfs-unavailable')}
     finish();
    };
    worker.onerror=()=>{log('gtfs-worker');refreshState='AT refresh unavailable · cached/snapshot data';finish()};
    timeout=setTimeout(()=>{log('gtfs-timeout');refreshState='AT refresh timed out · cached/snapshot data';finish()},150000);
    worker.postMessage({cached:data,today:localParts().date,force});
   }catch{log('gtfs-worker');refreshState='AT refresh unavailable · cached/snapshot data';finish()}
  });
 })().finally(()=>{inflight=null;$('refresh').disabled=false;render()});return inflight;
}
async function loadRealtime(){
 if(!endpoint||rtBusy||document.hidden||!navigator.onLine)return;
 rtBusy=true;const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),25000);
 try{const response=await fetch(endpoint,{cache:'no-store',signal:controller.signal});if(!response.ok){log('realtime-http');rt=null;rtAlerts=null;rtMessage='Live status unavailable · check AT';return}const payload=await response.json();if(!payload||typeof payload!=='object'||!Object.hasOwn(payload,'trips')){log('realtime-invalid');rt=null;rtAlerts=null;rtMessage='Live status unavailable · check AT';return}if(!navigator.onLine)return;rt=payload.trips;rtAlerts=payload.alerts;rtMessage=fresh(rt)?'Live feed received':'Live feed stale or unavailable';}catch(error){if(navigator.onLine)log(error?.name==='AbortError'?'realtime-timeout':error?.name==='SyntaxError'?'realtime-invalid':'realtime-network');rt=null;rtAlerts=null;rtMessage='Live status unavailable · check AT';}finally{clearTimeout(timer);rtBusy=false;render()}
}
$('refresh').onclick=()=>{load(true);loadRealtime()};
function resume(){
 if(document.hidden)return;
 // A suspended tab may have crossed midnight while a request was pending.
 if(inflight)render();else load();
 loadRealtime();
}
resume();
setInterval(loadRealtime,30000);
setInterval(()=>{if(!document.hidden)render()},15000);
window.addEventListener('online',resume);
document.addEventListener('visibilitychange',resume);
window.addEventListener('offline',()=>{rt=null;rtAlerts=null;rtMessage='Live status unavailable offline';refreshState='Offline · cached data';render()});
import('./pwa.mjs').then(({setupPwa})=>setupPwa()).catch(()=>log('pwa'));
