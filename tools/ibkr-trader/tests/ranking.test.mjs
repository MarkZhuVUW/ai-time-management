import {test} from 'node:test';
import assert from 'node:assert/strict';
import {rankPnl,rankOpenPositions,rankLatestPnl} from '../site/model.js';
const row=(conid,symbol,amount)=>({conid,symbol,amount});
const a={date:'2025-12-31',rows:[row('1','ABC',100),row('2','DEF',-500),row('3','XYZ',0)]};
const b={date:'2026-01-01',rows:[row('1','ABC',-20),row('2','DEF',100),row('4','ABC',90),row('5','GHI',-500)]};
test('rank by net per-contract P&L, not symbol, excludes flat',()=>{
 const r=rankPnl([a,b,a]);assert.deepEqual(r.gains.map(x=>x.conid),['4','1']);assert.deepEqual(r.losses.map(x=>x.conid),['5','2']);assert.equal(r.profit,170);assert.equal(r.loss,-900);assert.equal(r.flat,1);assert.equal(r.days.length,2);
});
test('month/year selection, unavailable empty range, invalid values fail closed',()=>{
 assert.equal(rankPnl([a,b],'2026').profit,190);assert.equal(rankPnl([a,b],'2026-01').loss,-520);assert.deepEqual(rankPnl([a,b],'2027').days,[]);assert.throws(()=>rankPnl([{date:'2026-01-01',rows:[row('1','A','NaN')]}]));
});
test('deterministic ties and rounding',()=>{
 const r=rankPnl([{date:'2026-01-01',rows:[row('3','A',10),row('1','A',10),row('2','B',10),row('4','C',-0.001),row('5','D',-10),row('6','E',-10)]}]);assert.deepEqual(r.gains.map(x=>x.conid),['1','3','2']);assert.deepEqual(r.losses.map(x=>x.conid),['5','6']);assert.equal(r.flat,1);
});

test('open holdings ranking excludes unavailable P&L and never counts market value as profit',()=>{const result=rankOpenPositions([{conid:'1',symbol:'A',unrealized_pnl_nzd:'50',value_nzd:'10000'},{conid:'2',symbol:'B',unrealized_pnl_nzd:'-30'},{conid:'3',symbol:'C',unrealized_pnl_nzd:null},{conid:'4',symbol:'D',unrealized_pnl_nzd:'NaN'}]);assert.equal(result.profit,50);assert.equal(result.loss,-30);assert.equal(result.available,2);assert.equal(result.missing,2);assert.equal(rankOpenPositions([]).available,0);});

test('multi-day MTM totals never double count overlap or split cross-month reports',()=>{const report={start:'2026-01-01',date:'2026-01-03',rows:[row('1','ABC',100)]};const prior={start:'2025-12-28',date:'2025-12-31',rows:[row('1','ABC',20)]};const overlap={date:'2026-01-03',rows:[row('1','ABC',40)]};assert.equal(rankPnl([report,prior,overlap]).profit,120);assert.equal(rankPnl([report,prior,overlap],'2026-01').profit,100);assert.equal(rankPnl([{...report,start:'2025-12-31'}],'2026-01').days.length,0);});

test('latest daily P&L automatically extends history and is replaced by a settled report',()=>{
 const now=Date.parse('2026-12-18T17:35:00Z')/1000,day='2026-12-18';
 const history=[{date:'2026-12-17',rows:[row('1','A',100),row('2','B',-20)]}];
 const live=(conid,symbol,amount,time=now,date=day)=>({conid,symbol,daily_pnl_nzd:amount,daily_pnl_timestamp:time,daily_pnl_date:date,unrealized_pnl_nzd:900});
 const positions=[live('1','A',12),live('2','B',-3),live('3','C',null),live('4','D',44,now-61),live('5','E',500,now,'2026-12-17'),live('6','F',4,now+1)];
 for(const period of ['ALL','2026','2026-12']){
   const r=rankLatestPnl(history,positions,period,now);
   assert.equal(r.profit,112);assert.equal(r.loss,-23);assert.equal(r.provisional,true);
   assert.equal(r.liveMissing,4);assert.equal(r.ranges.at(-1).end,day);
 }
 assert.equal(rankLatestPnl(history,positions,'2026-11',now).days.length,0);
 assert.equal(rankLatestPnl(history,positions,'ALL',now+62).profit,100);
 assert.equal(rankLatestPnl(history,[],'ALL',now).provisional,false);
 assert.equal(rankLatestPnl([],positions,'ALL',now).profit,12);
 const settled=[...history,{date:day,rows:[row('1','A',30),row('2','B',-5)]}];
 const r=rankLatestPnl(settled,positions,'ALL',now);
 assert.equal(r.profit,130);assert.equal(r.loss,-25);assert.equal(r.provisional,false);
 const overlapping=[{start:'2026-11-30',date:day,rows:[row('1','A',100)]}];
 assert.equal(rankLatestPnl(overlapping,positions,'2026-12',now).days.length,0);
});

test('persisted estimates bridge weekends and multiple unreported days without double counting',()=>{
 const friday='2026-12-18',monday='2026-12-21',now=Date.parse(monday+'T18:00:00Z')/1000;
 const snapshot={date:friday,as_of:Date.parse(friday+'T20:59:00Z')/1000,missing:1,rows:[row('1','A',12)]};
 const older={date:'2026-12-17',as_of:Date.parse('2026-12-17T20:59:00Z')/1000,missing:0,rows:[row('1','A',9)]};
 const official=[{date:'2026-12-17',rows:[row('1','A',100)]}];
 const live=[{conid:'1',symbol:'A',daily_pnl_nzd:30,daily_pnl_timestamp:now,daily_pnl_date:monday}];
 let r=rankLatestPnl(official,[], 'ALL', now,[older,snapshot]);
 assert.equal(r.profit,112);assert.equal(r.estimate.date,friday);assert.equal(r.liveMissing,1);
 r=rankLatestPnl(official,live,'2026-12',now,[older,snapshot]);
 assert.equal(r.profit,142);assert.equal(r.estimateDays,2);assert.equal(r.estimate.live,true);
 assert.equal(rankLatestPnl(official,live,'2026-11',now,[snapshot]).profit,0);
 const confirmed=[{start:'2026-12-17',date:friday,rows:[row('1','A',125)]}];
 r=rankLatestPnl(confirmed,live,'ALL',now,[older,snapshot]);
 assert.equal(r.profit,155);assert.equal(r.estimateDays,1);
 const olderToday={date:monday,as_of:now-1,missing:0,rows:[row('1','A',2)]};
 assert.equal(rankLatestPnl([],live,'ALL',now,[olderToday]).profit,30);
});
