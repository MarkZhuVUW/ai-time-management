import test from 'node:test';import assert from 'node:assert/strict';
import {holiday,holidayCoverage,monthCells,shiftMonth} from './site/holidays.mjs';
import {scheduleFor} from './site/model.mjs';
test('Auckland actual and observed holidays 2026 and 2027',()=>{assert.equal(holiday('2026-12-25'),'Christmas Day');assert.equal(holiday('2026-12-28'),'Boxing Day (observed)');assert.equal(holiday('2027-02-01'),'Auckland Anniversary Day');assert.equal(holiday('2027-02-08'),'Waitangi Day (observed)');assert.equal(holiday('2027-06-25'),'Matariki');assert.equal(holiday('2027-12-28'),'Boxing Day (observed)');assert.equal(holiday('2027-02-02'),null);assert.equal(holidayCoverage('2028-01-01'),false)});
test('Monday-first month grid and year boundary',()=>{const c=monthCells('2027-02');assert.equal(c[0].date,'2027-02-01');assert.equal(c.length,28);assert.equal(c.filter(x=>x.holiday&&x.inMonth).length,3);assert.equal(shiftMonth('2026-12',1),'2027-01');assert.equal(shiftMonth('2027-01',-1),'2026-12')});
test('public holiday fallback is unknown; official GTFS unchanged',()=>{assert.deepEqual(scheduleFor(null,'2027-02-01'),{rows:[],official:false});const row={departure:'08:00'};assert.deepEqual(scheduleFor({days:{'2027-02-01':[row]}},'2027-02-01'),{rows:[row],official:true})});

test("AT-confirmed holiday closures are distinct from unknown dates",async()=>{
 const {emptyFerrySchedule}=await import('./site/holidays.mjs');
 for(const route of ['WSTH','HOBS']){
  assert.deepEqual(emptyFerrySchedule(route,'2026-12-25',false),{
   showCount:true,message:'No service · Christmas Day (confirmed by AT).'
  });
  assert.equal(emptyFerrySchedule(route,'2027-12-25',false).showCount,false);
 }
 assert.match(emptyFerrySchedule('WSTH','2027-01-10',false).message,/confirmed by AT/);
 assert.equal(emptyFerrySchedule('WSTH','2027-01-11',false).showCount,false);
 assert.equal(emptyFerrySchedule('HOBS','2026-12-26',false).showCount,false);
 assert.match(emptyFerrySchedule('HOBS','2026-12-26',true).message,/No departures listed/);
});

test('confirmed holiday shutdown filters stale GTFS and PDF rows without modifying the source',async()=>{
 const {byDay,upcoming}=await import('./site/model.mjs');
 const {liveUpcoming}=await import('./site/realtime.mjs');
 const row={route:'HOBS',direction:'city',departure:'08:35',arrival:'09:05'};
 const other={...row,route:'WSTH'};
 const data={days:{'2026-12-25':[row,other],'2026-12-26':[row,other],'2026-12-29':[row,other],'2027-01-05':[row,other],'2027-01-11':[row,other]}};
 const before=structuredClone(data);
 assert.deepEqual(byDay(data,'2026-12-25','city'),{rows:[],official:true});
 assert.deepEqual(byDay(data,'2026-12-26','city').rows,[row]);
 assert.equal(byDay(data,'2026-12-29','city').rows.filter(r=>r.route==='WSTH').length,6);
 assert.equal(byDay(data,'2027-01-05','city').rows.filter(r=>r.route==='WSTH').length,6);
 assert.deepEqual(byDay(data,'2027-01-11','city').rows,[row,other]);
 assert.equal(scheduleFor(null,'2027-01-05').rows.filter(r=>r.route==='WSTH').length,11);
 const now=new Date('2026-12-24T18:00:00Z');
 for(const result of [upcoming(data,now,'city'),liveUpcoming(data,now,'city',null)]){
  assert.ok(result.length>0);
  assert.ok(result.every(r=>r.date!=='2026-12-25'&&(r.route!=='WSTH'||r.date>'2026-12-28')));
 }
 assert.deepEqual(data,before);
});

test('published reduced timetable on all seven dates, no service on the six January closure days',async()=>{
 const {byDay,upcoming}=await import('./site/model.mjs');
 const {liveUpcoming,tripStatus}=await import('./site/realtime.mjs');
 const {atHolidayClosure}=await import('./site/holidays.mjs');
 const city=['07:40','09:15','11:25','13:35','15:30','16:50'],home=['08:15','12:00','14:10','16:05','17:25'];
 const exact={route:'WSTH',direction:'city',departure:'07:40',arrival:'08:15',tripId:'exact',routeId:'w',originStop:'a',destStop:'b'};
 const obsolete={...exact,departure:'06:30',arrival:'07:05',tripId:'obsolete'};
 const hob={route:'HOBS',direction:'city',departure:'08:35',arrival:'09:05'};
 for(const date of ['2026-12-29','2026-12-30','2026-12-31','2027-01-05','2027-01-06','2027-01-07','2027-01-08']){
  assert.equal(atHolidayClosure('WSTH',date),null);
  for(const input of [null,{days:{[date]:[]}},{days:{[date]:[exact,obsolete,hob]}}]){
   const before=structuredClone(input);
   const outward=byDay(input,date,'city').rows.filter(r=>r.route==='WSTH');
   const inward=byDay(input,date,'home').rows.filter(r=>r.route==='WSTH');
   assert.deepEqual(outward.map(r=>r.departure),city);
   assert.deepEqual(inward.map(r=>r.departure),home);
   assert.equal(outward[0].arrival,'08:15');
   assert.equal(inward.at(-1).arrival,'18:00');
   assert.ok([...outward,...inward].every(r=>r.holidayPublished));
   assert.equal(outward[0].tripId,input?.days[date]?.length?'exact':undefined);
   assert.equal(outward[1].tripId,undefined);
   assert.ok(!outward.some(r=>r.tripId==='obsolete'));
   if(input?.days[date]?.length)assert.deepEqual(byDay(input,date,'city').rows.filter(r=>r.route==='HOBS'),[hob]);
   assert.deepEqual(input,before);
  }
 }
 for(const date of ['2027-01-01','2027-01-02','2027-01-03','2027-01-04','2027-01-09','2027-01-10']){
  assert.ok(atHolidayClosure('WSTH',date));
  assert.equal(scheduleFor({days:{[date]:[exact,hob]}},date).rows.filter(r=>r.route==='WSTH').length,0);
 }
 const day='2027-01-05',now=new Date(day+'T07:00:00+13:00'),data={days:{[day]:[exact,obsolete]}};
 for(const result of [upcoming(data,now,'city'),liveUpcoming(data,now,'city',null)]){
  assert.equal(result[0].departure,'07:40');assert.equal(result[0].delta,40);
 }
 const duplicate={days:{[day]:[exact,{...exact,tripId:'ambiguous'}]}};
 assert.equal(byDay(duplicate,day,'city').rows[0].tripId,undefined);
 const feed={header:{timestamp:now.getTime()/1000},entity:[{trip_update:{trip:{trip_id:'exact',start_date:'20270105',schedule_relationship:3}}}]};
 assert.equal(tripStatus(byDay(data,day,'city').rows[0],day,feed,now).status,'cancelled');
 assert.ok(!liveUpcoming(data,now,'city',feed).some(r=>r.tripId==='exact'));
 assert.equal(byDay(null,'2027-01-11','city').rows.filter(r=>r.route==='WSTH').length,16);
});
