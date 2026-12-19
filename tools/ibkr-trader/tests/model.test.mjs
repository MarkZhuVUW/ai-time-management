import {test} from 'node:test';import assert from 'node:assert/strict';
import {finite,range,gain,portfolioCurve,comparison,benchmarkNzd,benchmarkSummary,nearest,path,benchmarkNames,liveHistory,sortPositions,netLiqPercent,accountDailyPnl,positionCostReturn,calendarPeriods,calendarTotal,calendarMonth} from '../site/model.js';
const p=[{date:'2025-12-31',value:'10000',deposits:'0'},{date:'2026-01-15',value:'12500',deposits:'2000'},{date:'2026-03-01',value:'13000',deposits:'2000'}];
test('cash adjusted deposits withdrawals and nonpositive denominator',()=>{
 assert.equal(gain(p).amount,1000);assert.equal(gain(p).percent,1000/12000*100);
 assert.equal(gain([p[0],{date:'2026-01-01',value:'10000',deposits:'-1000'}]).amount,1000);
 assert.equal(gain([p[0],{date:'2026-01-01',value:'100',deposits:'-10000'}]).percent,null);
 assert.equal(gain([]),null);assert.equal(portfolioCurve([]).length,0);
 assert.equal(portfolioCurve(p)[0].value,0);
 assert.equal(portfolioCurve([p[0],{...p[1],deposits:'-12000'}]).length,1);
});
test('date ranges use last actual NAV date and shared observed days',()=>{
 assert.equal(range([],30).length,0);assert.equal(range(p,'ALL'),p);assert.equal(range(p,'YTD').length,3);
 assert.equal(range(p,'30').length,1);assert.equal(range(p,'365').length,3);
 const b=[{date:p[0].date,value:100},{date:p[1].date,value:100},{date:p[2].date,value:110}];
 const c=comparison(p,b);assert.equal(c.length,3);assert.ok(Math.abs(c.at(-1).benchmark-10)<1e-10);
 assert.equal(comparison(p,[]).length,0);assert.throws(()=>comparison(p,b.map(x=>({...x,value:0}))));
 assert.equal(gain(p).amount,1000);
});
test('interactive chart calculations reject invalid values',()=>{
 for(const v of ['',null,undefined,'NaN',Infinity])assert.throws(()=>finite(v));
 assert.equal(finite('1.5'),1.5);assert.equal(nearest([],0),null);assert.equal(nearest(p,-1),p[0]);assert.equal(nearest(p,1.5),p[2]);
 assert.equal(path([],'value'),'');assert.match(path([{value:0}],'value'),/^M20.00,20.00$/);
 assert.match(path([{value:-1},{value:1}],'value',100,100),/L80.00,20.00/);
 assert.ok(path([{value:2}],'value',900,300,[0,4]));assert.equal(Object.keys(benchmarkNames).length,9);
});

test('only fresh confirmed flow history receives a provisional live point',()=>{
 const dated=liveHistory(p,'14000','2026-03-02','2026-03-01');
 assert.equal(dated.length,4);assert.equal(dated.at(-1).provisional,true);
 assert.equal(gain(dated).amount,2000);
 assert.equal(gain(liveHistory(p,'15000','2026-03-02','2026-03-01')).amount,3000);
 assert.equal(liveHistory(p,'14000','2026-03-02',undefined),p);
 assert.equal(liveHistory(p,'14000','2026-12-08','2026-03-01'),p);
 assert.equal(liveHistory(p,'14000','2026-03-01','2026-03-01'),p);
 assert.equal(liveHistory(p,'NaN','2026-03-02','2026-03-01'),p);
 const b=[{date:p[0].date,value:100},{date:p[1].date,value:100},{date:p[2].date,value:110}];
 const c=comparison(dated,b);assert.equal(c.length,4);
 assert.equal(c.at(-1).benchmark,undefined);
 assert.equal(c.at(-1).provisional,true);
 assert.match(path(c.filter(x=>x.benchmark!==undefined),'benchmark',900,300,[0,20],c.length),/L593.33,/);
});

test('positions sort by displayed NZD market value descending, unknown last',()=>{
 const a=[{symbol:'A',value_nzd:'900',marked_value_nzd:'100'},{symbol:'B',value_nzd:'200'},{symbol:'C',value_nzd:null},{symbol:'D',value_nzd:'-50'},{symbol:'E',value_nzd:'0'},{symbol:'F',value_nzd:'200'}];
 assert.deepEqual(sortPositions(a).map(x=>x.symbol),['B','F','A','E','D','C']);
 assert.equal(a[0].symbol,'A');
 a[0].marked_value_nzd='300';
 assert.equal(sortPositions(a)[0].symbol,'A');
});

test('net liq allocation uses displayed market value and actual NAV',()=>{
 assert.equal(netLiqPercent({marked_value_nzd:'210',value_nzd:'200'},'250'),84);
 assert.equal(netLiqPercent({value_nzd:'200'},'400'),50);
 assert.equal(netLiqPercent({value_nzd:'-50'},'200'),-25);
 assert.equal(netLiqPercent({value_nzd:'300'},'200'),150);
 assert.equal(netLiqPercent({value_nzd:null},'200'),null);
 for(const nav of [null,'',0,-1,'NaN'])assert.equal(netLiqPercent({value_nzd:'20'},nav),null);
 assert.equal(netLiqPercent({value_nzd:'0'},'100'),0);
});

test('calendar subtracts cash flows and never fabricates missing dates or intraday profits',()=>{
 const rows=[{date:'2026-01-01',value:10000,deposits:0},{date:'2026-01-02',value:12500,deposits:2000},{date:'2026-01-05',value:11500,deposits:1000},{date:'2026-01-06',value:12000,deposits:1000,provisional:true}];
 const r=calendarPeriods(rows);assert.equal(r.length,2);assert.equal(r[0].amount,500);assert.equal(r[0].percent,500/12000*100);assert.equal(r[1].amount,0);assert.equal(r[1].flow,-1000);assert.equal(r[1].days,3);
 assert.equal(calendarTotal(r).amount,500);assert.equal(calendarTotal(r).percent,500/11000*100);assert.equal(calendarTotal([]),null);
 assert.equal(calendarPeriods([rows[0],{date:'2026-01-02',value:1,deposits:-10000}])[0].percent,null);
 assert.equal(calendarMonth(2024,2).filter(Boolean).length,29);assert.equal(calendarMonth(2026,2).filter(Boolean).length,28);assert.equal(calendarMonth(2026,2)[0],'2026-02-01');assert.equal(calendarMonth(2026,1).slice(0,4).every(x=>x===null),true);
});

test('benchmark summary shares chart dates and excludes unmatched or provisional NAV',()=>{
 const b=[{date:p[0].date,value:100},{date:p[1].date,value:100},{date:p[2].date,value:110}];
 const live=liveHistory(p,'14000','2026-03-02','2026-03-01');
 const summary=benchmarkSummary(comparison(live,b),false,'2026-03-02');
 assert.equal(summary.start,p[0].date);assert.equal(summary.end,p[2].date);
 assert.ok(Math.abs(summary.benchmark-10)<1e-9);assert.ok(Math.abs(summary.portfolio-gain([p[0],p[2]]).percent)<1e-9);
 const matchedLive=comparison(live,[...b,{date:'2026-03-02',value:130}]);
 assert.equal(benchmarkSummary(matchedLive,false,'2026-03-02').end,p[2].date);
 assert.equal(benchmarkSummary([],false),null);
 assert.equal(benchmarkSummary([{date:p[0].date,value:0,benchmark:0}]),null);
 assert.deepEqual(benchmarkSummary([{date:p[0].date,value:0},{date:p[2].date,value:-4}],true),{start:p[0].date,end:p[2].date,benchmark:-4,portfolio:null});
});

test('account day P&L uses total NZD NAV, including FX-only moves and pending flows',()=>{
 const p=[{date:'2026-12-10',value:'100000',deposits:'90000'},{date:'2026-12-11',value:'102000',deposits:'91000'}];
 const fxOnly=accountDailyPnl(p,'104040','2026-12-13','2026-12-11');
 assert.equal(fxOnly.amount,2040);assert.equal(fxOnly.percent,2);assert.equal(fxOnly.cashFlowsPending,true);
 const confirmed=accountDailyPnl(p,'102000','2026-12-11','2026-12-11');
 assert.equal(confirmed.amount,1000);assert.equal(confirmed.provisional,false);assert.equal(confirmed.percent,1000/101000*100);
 assert.equal(accountDailyPnl(p,'100980','2026-12-14','2026-12-11').percent,-1);
 for(const day of ['','2026-12-20','2026-12-09'])assert.equal(accountDailyPnl(p,104040,day,'2026-12-11'),null);
 for(const nav of [null,'',0,'NaN'])assert.equal(accountDailyPnl(p,nav,'2026-12-13','2026-12-11'),null);
 assert.equal(accountDailyPnl(p,104040,'2026-12-13',null),null);
});
test('position return uses open cost and current mark, not day price change or allocation',()=>{
 assert.equal(positionCostReturn({cost_basis_local:100,marked_value_local:125,change_percent:1}),25);
 assert.equal(positionCostReturn({cost_basis_local:100,marked_value_local:90}),-10);
 assert.equal(positionCostReturn({cost_basis_local:100,marked_value_local:0}),-100);
 for(const cost of [null,'',0,-1,'bad'])assert.equal(positionCostReturn({cost_basis_local:cost,marked_value_local:125}),null);
 assert.equal(positionCostReturn({cost_basis_local:100,marked_value_local:null}),null);
});

test('benchmark uses identical cash-flow simple return across unmatched NAV dates',()=>{
 const points=[{date:'2026-01-01',value:100,deposits:100},{date:'2026-01-02',value:110,deposits:100},{date:'2026-01-03',value:231,deposits:200}];
 const benchmark=[{date:'2026-01-01',value:100},{date:'2026-01-03',value:120}];
 const result=comparison(points,benchmark);
 assert.equal(result.length,3);
 assert.ok(Math.abs(result.at(-1).value-15.5)<1e-9);
 assert.ok(Math.abs(result.at(-1).benchmark-10)<1e-9);
});

test('inception with zero opening capital does not truncate the chart and matches headline',()=>{
 const dates=['2022-03-21','2022-03-22','2022-03-23','2022-03-24','2022-03-25'];
 const portfolio=dates.map((date,i)=>({date,value:[0,0,100,240,210][i],deposits:[0,0,100,200,170][i]}));
 const levels=dates.map((date,i)=>({date,value:[100,100,100,120,125][i]}));
 const curve=comparison(portfolio,levels,true),summary=benchmarkSummary(curve);
 assert.equal(summary.start,dates[0]);assert.equal(summary.end,dates[4]);
 assert.equal(summary.portfolio,gain(portfolio,true).percent);
 const hypothetical=(100/100+100/120-30/125)*125;
 assert.ok(Math.abs(summary.benchmark-(hypothetical-170)/170*100)<1e-9);
});
test('FX aligns local-currency benchmarks across different holiday calendars without extrapolation',()=>{
 const index={method:'INDEX_LEVEL_LOCAL',currency:'USD',points:[{date:'2026-01-01',value:100},{date:'2026-01-05',value:110}]};
 assert.deepEqual(benchmarkNzd(index),[]);
 const fx_points=[{date:'2026-01-01',value:2},{date:'2026-01-02',value:1.9},{date:'2026-01-05',value:1.8},{date:'2026-01-06',value:1.7}];
 const nzd=benchmarkNzd({...index,fx_points});
 assert.deepEqual(nzd.map(({date,value})=>[date,value]),[['2026-01-01',200],['2026-01-02',190],['2026-01-05',198]]);
 const p=nzd.map(({date,value})=>({date,value,deposits:200}));
 const s=benchmarkSummary(comparison(p,nzd,true));
 assert.ok(Math.abs(s.benchmark+1)<1e-9);assert.equal(s.portfolio,-1);
 assert.equal(benchmarkNzd({...index,currency:'NZD'}),index.points);
 assert.equal(benchmarkNzd({...index,method:'TOTAL_RETURN_NZD'}),index.points);
});
test('uncovered cash flows are not priced until the next observation and the missing tail never erases actual NAV',()=>{
 const levels=[{date:'2026-01-01',value:100},{date:'2026-01-02',value:101},{date:'2026-01-20',value:110}];
 const p=[{date:'2026-01-01',value:100,deposits:100},{date:'2026-01-02',value:101,deposits:100},{date:'2026-01-10',value:200,deposits:200},{date:'2026-01-20',value:220,deposits:200},{date:'2026-01-21',value:221,deposits:200,provisional:true}];
 const c=comparison(p,levels,true);
 assert.equal(benchmarkSummary(comparison(p.slice(0,3),levels,true)).end,'2026-01-02');
 assert.equal(c[2].benchmark,undefined);
 assert.equal(benchmarkSummary(c).end,'2026-01-20');
 assert.equal(c.at(-1).value,gain(p,true).percent);
 assert.equal(c.at(-1).benchmark,undefined);
 assert.ok(Math.abs(c[3].benchmark-5)<1e-9);
 assert.equal(benchmarkSummary(c).deferredFlows,true);
 assert.match(path([{value:1},{value:2},{benchmark:3,value:3},{benchmark:4,value:4}], 'benchmark'),/^M593.33,.*L880.00,/);
 assert.equal(path([{value:0}],'benchmark'),'');
 assert.equal(comparison(p,levels.slice(0,1)).length,0);
});

test('NZD benchmark conversion is reused only for the same immutable series',()=>{
 const series={currency:'USD',points:[{date:'2026-01-02',value:100}],fx_points:[{date:'2026-01-02',value:2}]};
 const levels=benchmarkNzd(series);
 assert.equal(benchmarkNzd(series),levels);
 assert.equal(levels[0].value,200);
 assert.equal(benchmarkNzd({...series,fx_points:[{date:'2026-01-02',value:3}]} )[0].value,300);
});

test('benchmark resumes after a full withdrawal at a loss and years of inactivity',()=>{
 const points=[
  {date:'2023-01-03',value:0,deposits:0},
  {date:'2023-01-04',value:1000,deposits:1000},
  {date:'2023-01-05',value:1000,deposits:1000},
  {date:'2023-01-06',value:0,deposits:0},
  {date:'2024-06-03',value:0,deposits:0},
  {date:'2025-01-02',value:2000,deposits:2000},
  {date:'2025-01-03',value:2400,deposits:2000}
 ];
 const levels=[100,100,90,90,300,200,220].map((value,i)=>({date:points[i].date,value}));
 const series=comparison(points,levels,true);
 const summary=benchmarkSummary(series);
 // Withdraw 1000 after the index lost 100. Sell all units, carry the
 // unfunded 100 as a cash adjustment, then repay it from the next deposit.
 // 1900 buys 9.5 units at 200; 9.5 * 220 = 2090.
 assert.equal(summary.end,points.at(-1).date);
 assert.equal(summary.portfolio,20);
 assert.ok(Math.abs(summary.benchmark-4.5)<1e-9);
 assert.equal(summary.cashShortfall,true);
 assert.deepEqual(series.find(p=>p.date==='2024-06-03'),{date:'2024-06-03'});
 assert.equal(path(series,'benchmark').split('M').length-1,2);
});

test('a deposit during a genuine data gap waits for the next observed price',()=>{
 const portfolio=[
  {date:'2025-01-02',value:100,deposits:100},
  {date:'2025-01-03',value:110,deposits:100},
  {date:'2025-01-15',value:220,deposits:200},
  {date:'2025-01-16',value:200,deposits:180},
  {date:'2025-01-20',value:220,deposits:180},
  {date:'2025-01-21',value:240,deposits:180}
 ];
 const levels=[{date:'2025-01-02',value:100},{date:'2025-01-03',value:110},{date:'2025-01-20',value:200},{date:'2025-01-21',value:220}];
 const curve=comparison(portfolio,levels,true);
 assert.equal(curve.find(p=>p.date==='2025-01-15').benchmark,undefined);
 assert.equal(curve.find(p=>p.date==='2025-01-16').benchmark,undefined);
 const summary=benchmarkSummary(curve);
 // The net 80 remains cash until Jan 20. 1 existing unit + 0.4 new units.
 assert.equal(summary.end,'2025-01-21');
 assert.ok(Math.abs(summary.benchmark-(308-180)/180*100)<1e-8);
 assert.equal(summary.deferredFlows,true);
 assert.equal(summary.cashShortfall,undefined);
});
