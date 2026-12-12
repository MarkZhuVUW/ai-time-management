
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {calendarPeriods,calendarTotal,calendarMonth,calendarSelection,liveHistory,range,gain} from '../site/model.js';
const row=(date,value,deposits=0,provisional=false)=>({date,value,deposits,provisional});
const close=(a,b)=>calendarPeriods([a,b])[0];
const near=(a,b)=>assert.ok(Math.abs(a-b)<1e-9,`${a} != ${b}`);
test('daily gains, losses and flat days with no deposits',()=>{
  for(const [end,amount,ret] of [[1100,100,10],[900,-100,-10],[1000,0,0]]){
    const x=close(row('2026-03-01',1000),row('2026-03-02',end));
    assert.equal(x.amount,amount);near(x.percent,ret);
  }
});
test('cash deposits and withdrawals do not count as profit',()=>{
  for(const [end,flow] of [[1500,500],[700,-300]]){
    const x=close(row('2026-03-01',1000),row('2026-03-02',end,flow));
    assert.equal(x.amount,0);assert.equal(x.percent,0);
  }
  const x=close(row('2026-03-01',1000,250),row('2026-03-02',850,50));
  assert.equal(x.flow,-200);assert.equal(x.amount,50);near(x.percent,6.25);
});
test('zero or negative adjusted capital: return unavailable, amount retained',()=>{
  for(const flow of [-1000,-1100]){
    const x=close(row('2026-03-01',1000),row('2026-03-02',50,flow));
    assert.equal(x.percent,null);assert.equal(x.amount,50-1000-flow);
    assert.equal(calendarTotal([x]).percent,null);
  }
});
test('period totals reconcile with closing NAV and cumulative flows, not sum of percentages',()=>{
  const p=calendarPeriods([row('2026-03-01',1000,50),row('2026-03-02',1300,250),row('2026-03-03',1000,50)]);
  const x=calendarTotal(p);
  assert.equal(x.amount,0);assert.equal(x.flow,0);assert.equal(x.percent,0);
  assert.equal(x.starting,1000);assert.equal(x.ending,1000);assert.equal(x.count,2);
  assert.notEqual(p[0].percent+p[1].percent,x.percent);
});
test('missing days remain intervals, never fabricated daily observations',()=>{
  const x=calendarPeriods([row('2026-03-06',1000),row('2026-03-09',1100)]);
  assert.equal(x.length,1);assert.equal(x[0].days,3);assert.equal(x[0].date,'2026-03-09');
  assert.equal(x[0].amount,100);
});
test('empty, opening-only, provisional and invalid dates are excluded',()=>{
  assert.deepEqual(calendarPeriods([]),[]);
  assert.deepEqual(calendarPeriods([row('2026-03-01',1000)]),[]);
  for(const p of [[row('2026-03-01',1000,true,true),row('2026-03-02',1100)],[row('2026-03-01',1000),row('2026-03-02',1100,0,true)],[row('invalid',1000),row('2026-03-02',1100)],[row('2026-03-02',1000),row('2026-03-01',1100)],[row('2026-03-01',1000),row('2026-03-01',1100)]]){
    assert.deepEqual(calendarPeriods(p),[]);
  }
  assert.equal(calendarTotal([]),null);
});
test('malformed numerical statement data fails closed',()=>{
  for(const invalid of [null,undefined,'',NaN,Infinity,'garbage']){
    assert.throws(()=>close(row('2026-03-01',invalid),row('2026-03-02',1100)));
    assert.throws(()=>close(row('2026-03-01',1000),row('2026-03-02',1100,invalid===undefined?'garbage':invalid)));
  }
});
test('month boundary: previous calendar close accepted, missing boundary excluded',()=>{
  const p=calendarPeriods([row('2026-01-29',1000),row('2026-02-02',1200),row('2026-02-28',1300),row('2026-03-01',1400)]);
  const feb=calendarSelection(p,'2026-02');assert.equal(feb.excluded,1);assert.equal(feb.total.amount,100);
  const mar=calendarSelection(p,'2026-03');assert.equal(mar.excluded,0);assert.equal(mar.total.amount,100);
  assert.equal(calendarSelection(p,'2026').total.amount,400);
  assert.equal(calendarSelection(p,'2027').total,null);
});
test('year boundary does not fabricate annual return',()=>{
  const p=calendarPeriods([row('2025-12-29',1000),row('2026-01-03',1200)]);
  assert.equal(calendarSelection(p,'2026').excluded,1);assert.equal(calendarSelection(p,'2026').total,null);
  const exact=calendarPeriods([row('2025-12-31',1000),row('2026-01-01',1200)]);
  assert.equal(calendarSelection(exact,'2026').total.amount,200);
});
test('calendar grid handles leap years, all months, weekdays and year rollover',()=>{
  for(let y=2023;y<=2028;y++)for(let m=1;m<=12;m++){
    const cells=calendarMonth(y,m),days=cells.filter(Boolean);
    const month=String(m).padStart(2,'0');
    assert.equal(days[0],`${y}-${month}-01`);
    assert.equal(days.length,new Date(Date.UTC(y,m,0)).getUTCDate());
    assert.equal(cells.indexOf(days[0]),new Date(Date.UTC(y,m-1,1)).getUTCDay());
    assert.ok(days.every((d,i)=>d===`${y}-${month}-${String(i+1).padStart(2,'0')}`));
  }
});

test('YTD calendar and Portfolio reconcile with the same year-end baseline and provisional NAV',()=>{
 const confirmed=[row('2025-12-31',10000),row('2026-01-02',12500,2000),row('2026-12-07',15000,3000)];
 const live=liveHistory(confirmed,15521.75,'2026-12-08','2026-12-07');
 const ytd=gain(range(live,'YTD'));
 const total=calendarSelection(calendarPeriods(live,true),'2026').total;
 near(total.amount,ytd.amount);near(total.percent,ytd.percent);
 assert.equal(total.provisional,true);
 near(calendarSelection(calendarPeriods(live,true),'2026-12').total.amount,521.75);
 const final=[...confirmed,row('2026-12-08',15521.75,3500)];
 const corrected=calendarSelection(calendarPeriods(final,true),'2026').total;
 near(corrected.amount,gain(range(final,'YTD')).amount);
 near(total.amount-corrected.amount,500);
 assert.equal(corrected.provisional,undefined);
 // A missing year-end baseline cannot be invented; both use first in-year close.
 const partial=[row('2025-12-29',9000),...confirmed.slice(1),live.at(-1)];
 near(calendarSelection(calendarPeriods(partial,true),'2026').total.amount,gain(range(partial,'YTD')).amount);
 near(calendarSelection(calendarPeriods(partial,true),'2026').total.percent,gain(range(partial,'YTD')).percent);
});
