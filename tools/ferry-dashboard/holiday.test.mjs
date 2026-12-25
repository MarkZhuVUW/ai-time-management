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
 assert.deepEqual(byDay(data,'2026-12-29','city').rows,[row,other]);
 assert.deepEqual(byDay(data,'2027-01-05','city').rows,[row]);
 assert.deepEqual(byDay(data,'2027-01-11','city').rows,[row,other]);
 assert.ok(scheduleFor(null,'2027-01-05').rows.every(r=>r.route!=='WSTH'));
 const now=new Date('2026-12-24T18:00:00Z');
 for(const result of [upcoming(data,now,'city'),liveUpcoming(data,now,'city',null)]){
  assert.ok(result.length>0);
  assert.ok(result.every(r=>r.date!=='2026-12-25'&&(r.route!=='WSTH'||r.date>'2026-12-28')));
 }
 assert.deepEqual(data,before);
});
