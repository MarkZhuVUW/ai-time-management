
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
  // Jan 29 is the month-end statement close: the short interval into
  // February is February P&L, consistent with Portfolio YTD baselines.
  const feb=calendarSelection(p,'2026-02');assert.equal(feb.excluded,0);assert.equal(feb.total.amount,300);
  const mar=calendarSelection(p,'2026-03');assert.equal(mar.excluded,0);assert.equal(mar.total.amount,100);
  assert.equal(calendarSelection(p,'2026').total.amount,400);
  assert.equal(calendarSelection(p,'2027').total,null);
});
test('year boundary does not fabricate annual return',()=>{
  // Dec 29 year-end close opens the new year (short holiday interval).
  const p=calendarPeriods([row('2025-12-29',1000),row('2026-01-03',1200)]);
  assert.equal(calendarSelection(p,'2026').excluded,0);assert.equal(calendarSelection(p,'2026').total.amount,200);
  // A long cross-year interval is still excluded, never allocated.
  const sparse=calendarPeriods([row('2025-11-03',1000),row('2026-01-03',1200)]);
  assert.equal(calendarSelection(sparse,'2026').excluded,1);assert.equal(calendarSelection(sparse,'2026').total,null);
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

import {topMover,rankPnl} from '../site/model.js';
const rday=(date,rows,start)=>({date,...(start?{start}:{}),rows:rows.map(([conid,symbol,amount])=>({conid,symbol,amount}))});
test('top mover: largest absolute contributor, gainer or loser',()=>{
  const days=[rday('2026-03-02',[['1','AAA',500],['2','BBB',-900]]),
              rday('2026-03-03',[['1','AAA',300],['2','BBB',100]])];
  assert.deepEqual(topMover(days,'2026-03'),{symbol:'AAA',amount:800});
  assert.deepEqual(topMover(days,'2026-03-02'),{symbol:'BBB',amount:-900});
});
test('top mover: all-negative period shows top loser',()=>{
  const days=[rday('2026-03-02',[['1','AAA',-50],['2','BBB',-700]])];
  assert.deepEqual(topMover(days,'2026-03'),{symbol:'BBB',amount:-700});
});
test('top mover: deterministic tie-break and empty period',()=>{
  const days=[rday('2026-03-02',[['2','ZZZ',400],['1','AAA',-400]])];
  assert.equal(topMover(days,'2026-03').symbol,'AAA');
  assert.equal(topMover(days,'2026-04'),null);
  assert.equal(topMover([],'2026-03'),null);
});
test('top mover: long ticker retained for CSS truncation; month vs year scope',()=>{
  const days=[rday('2025-12-31',[['1','VERYLONGTICKER',9999]]),
              rday('2026-01-05',[['2','BBB',10]])];
  assert.equal(topMover(days,'2025-12').symbol,'VERYLONGTICKER');
  assert.equal(topMover(days,'2026-01').symbol,'BBB');
  assert.equal(topMover(days,'ALL').symbol,'VERYLONGTICKER');
});
test('full-history calendar total equals sum of year selections',()=>{
  const points=[row('2023-12-29',1000,1000),row('2024-01-02',1100,1000),row('2024-12-31',1200,1000),
    row('2025-12-30',2000,1500),row('2026-01-02',1950,1500),row('2026-03-02',1900,1500)];
  const periods=calendarPeriods(points);
  const all=calendarTotal(periods).amount;
  const years=['2024','2025','2026'].map(y=>calendarSelection(periods,y).total?.amount||0);
  assert.equal(all,400);
  assert.equal(years.reduce((a,b)=>a+b,0),all);
  // Sparse history: a long cross-year interval is excluded from the year
  // selection and surfaced, never silently allocated.
  const sparse=calendarPeriods([row('2024-06-28',1300,1000),row('2025-12-30',2000,1500)]);
  assert.equal(calendarSelection(sparse,'2025').excluded,1);
});
test('ranking all-history net equals sum over full history; missing days surfaced as gaps',()=>{
  const days=[rday('2024-06-28',[['1','AAA',300]]),rday('2025-12-30',[['1','AAA',-100],['2','BBB',50]])];
  const all=rankPnl(days,'ALL');
  assert.equal(all.profit+all.loss,250);
  assert.deepEqual(all.days,['2024-06-28','2025-12-30']);
  assert.equal(rankPnl(days,'2026').days.length,0);
});
test('YTD range keeps last prior-year statement point as opening',()=>{
  const points=[row('2025-12-30',1000),row('2026-01-02',1100),row('2026-03-02',1200)];
  assert.deepEqual(range(points,'YTD').map(p=>p.date),['2025-12-30','2026-01-02','2026-03-02']);
});

test('all-history includes the opening gain only for a verified zero opening NAV',()=>{
  const points=[row('2025-12-30',1050,1000),row('2025-12-31',1075,1000),
    row('2026-01-02',1375,1200),row('2026-01-03',1400,1200,true)];
  const complete=calendarPeriods(points,true,'2025-12-30');
  const all=calendarSelection(complete,'ALL').total;
  assert.equal(all.amount,200);
  assert.equal(all.amount,gain(points,true).amount);
  assert.equal(all.provisional,true);
  assert.equal(all.amount,calendarSelection(complete,'2025').total.amount+calendarSelection(complete,'2026').total.amount);
  assert.equal(calendarTotal(calendarPeriods(points,true)).amount,150);
  assert.equal(calendarTotal(calendarPeriods(points,false,'2025-12-30')).amount,175);
  assert.equal(calendarSelection([],'ALL').total,null);
});
test('a spanning interval contributes once to the full total without inventing a year split',()=>{
  const periods=calendarPeriods([row('2025-12-01',250),row('2026-01-31',290)]);
  assert.equal(calendarSelection(periods,'ALL').total.amount,40);
  assert.equal(calendarSelection(periods,'2026').excluded,1);
  assert.equal(calendarSelection(periods,'2026').total,null);
});

// Execute the actual calendar renderer with synthetic report values and
// minimal DOM identity semantics; dual browser tests cover native focus.
test('calendar selection and live valuation updates retain date buttons and year options', async()=>{
  const {readFileSync}=await import('node:fs');
  const {runInNewContext}=await import('node:vm');
  class Element{
    constructor(tag='div',text='',className=''){Object.assign(this,{tag,textContent:text,className,children:[],dataset:{},attrs:{},listeners:{},classList:{toggle(){}}});}
    replaceChildren(...nodes){this.children=nodes;}
    append(...nodes){this.children.push(...nodes);}
    addEventListener(name,fn){(this.listeners[name]||=[]).push(fn);}
    setAttribute(name,value){this.attrs[name]=String(value);}
    removeAttribute(name){delete this.attrs[name];}
    closest(){return this;}
    get options(){return this.children;}
    click(){for(const fn of this.listeners.click||[])fn();}
  }
  const elements=new Map(),$=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const source=readFileSync(new URL('../site/app.js',import.meta.url),'utf8');
  const start=source.indexOf('function renderCalendar(){'),end=source.indexOf('function shiftCalendar(',start);
  assert.ok(start>=0&&end>start);
  const history={portfolio:[row('2026-03-01',1000),row('2026-03-02',1100)],inception:false};
  let points=[...history.portfolio,row('2026-03-03',1200,0,true)];
  const ctx={$,history,calendarDate:'2026-03',calendarView:'month',calendarMetric:'both',privacyMode:false,calendarSelected:'',calendarPoints:null,calendarSignature:'',
    performancePoints:()=>({all:points}),statementPeriods:ps=>calendarPeriods(ps,true,null,true),
    calendarSelection,calendarMonth,previousValues:new Map(),updateValue(){},node:(...args)=>new Element(...args),
    pnlMoney:v=>String(v??'—'),pnlPercent:v=>String(v??'—'),pnlTone:()=>'',monthLabel:k=>k,
    topMover:()=>null,renderReconciliation(){},calendarDetail(){},remember(){},reveal(){},document:{querySelectorAll:()=>[]}};
  runInNewContext(source.slice(start,end),ctx);
  ctx.renderCalendar();
  const cell=key=>$('pnl-grid').children.find(e=>e.dataset.date===key);
  const date=cell('2026-03-02'),live=cell('2026-03-03'),option=$('pnl-year').options[0];
  date.click();
  assert.equal(cell('2026-03-02'),date,'selecting a date must retain the focused button');
  assert.equal(date.attrs['aria-pressed'],'true');
  points=[...history.portfolio,row('2026-03-03',1250,0,true)];
  ctx.renderCalendar();
  assert.equal(cell('2026-03-02'),date);
  assert.equal(cell('2026-03-03'),live);
  assert.equal($('pnl-year').options[0],option,'existing native year options must remain');
  assert.equal(live.listeners.click.length,1);
  ctx.calendarMetric='amount';ctx.privacyMode=true;ctx.renderCalendar();
  assert.equal(cell('2026-03-02'),date,'privacy must preserve date button identity');
  assert.equal(date.children.some(e=>e.className==='pnl-cell-amount'),false);
  assert.equal(date.children.some(e=>e.className==='pnl-cell-return'),true);
  assert.equal(date.attrs['aria-label'].includes('NZD'),false);
  ctx.privacyMode=false;ctx.renderCalendar();
  assert.equal(date.children.some(e=>e.className==='pnl-cell-amount'),true);
  assert.equal(date.children.some(e=>e.className==='pnl-cell-return'),false);

  history.portfolio=[];points=[];
  ctx.renderCalendar();
  assert.equal(date.disabled,true);
  assert.equal(date.attrs['aria-pressed'],undefined);
  assert.equal(date.children.some(e=>e.className==='pnl-cell-amount'),false,'cleared account must not retain old values');
});
