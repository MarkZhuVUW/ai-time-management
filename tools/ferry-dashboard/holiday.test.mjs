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
