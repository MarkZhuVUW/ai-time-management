import {test} from 'node:test';
import assert from 'node:assert/strict';
import {rankPnl,rankOpenPositions} from '../site/model.js';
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

 test('live daily ranking excludes missing amounts, uses base currency and never adds history',async()=>{const {rankDailyPositions}=await import('../site/model.js');const result=rankDailyPositions([{conid:'1',symbol:'A',daily_pnl_nzd:'12',daily_pnl_timestamp:100,unrealized_pnl_nzd:'900'},{conid:'2',symbol:'B',daily_pnl_nzd:'-3',daily_pnl_timestamp:101},{conid:'3',symbol:'C',daily_pnl_nzd:null},{conid:'4',symbol:'D',daily_pnl_nzd:'44'}]);assert.equal(result.profit,12);assert.equal(result.loss,-3);assert.equal(result.timestamp,101);assert.equal(result.missing,2);assert.equal(rankDailyPositions([]).timestamp,null);});
