import {test} from 'node:test';import assert from 'node:assert/strict';
import {calendarPeriods,calendarTotal,rankPnl,reconcilePnl,rankAccountPnl} from '../site/model.js';

const points=[
 {date:'2026-01-01',value:'10000',deposits:'10000'},
 {date:'2026-01-02',value:'10600',deposits:'10000'},
 {date:'2026-01-05',value:'11300',deposits:'11000'}];
// First security total already includes dividends and commissions, second
// interval has account components only. No duplicate charges or dividends.
const bridge=[
 {date:'2026-01-02',components:{mtm:'550',dividends:'80',withholding_tax:'-12',interest:'5',commissions:'-8',fees:'-2',fx_translation:'-13'}},
 {start:'2026-01-03',date:'2026-01-05',components:{mtm:'-300',dividends:'10',commissions:'-5',fx_translation:'5'}}];
const stock=rankPnl([{date:'2026-01-02',rows:[{conid:'1',symbol:'AAA',amount:'700'},{conid:'2',symbol:'BBB',amount:'-200'}]}]);
test('net stock totals and distinct account contributions reconcile without duplicating stock dividends or commissions',()=>{
 const calendar=calendarTotal(calendarPeriods(points)).amount;
 assert.equal(calendar,300);
 const rec=reconcilePnl(calendar,stock,bridge,'ALL');
 assert.equal(rec.available,true);
 assert.equal(rec.stockNet,500);
 const byKey=Object.fromEntries(rec.rows.map(r=>[r.key,r.amount]));
 assert.equal(byKey.mtm,-300);
 assert.equal(byKey.dividends,10);
 assert.equal(byKey.withholding_tax,undefined);
 assert.equal(byKey.commissions,-5);
 assert.equal(byKey.fx_translation,-8);
 assert.equal(byKey.interest,5);
 assert.equal(byKey.fees,-2);
 const result=rankAccountPnl(stock,rec);
 assert.equal(result.gains[0].symbol,'AAA');
 assert.ok(result.losses.some(r=>r.symbol==='FX translation'&&r.amount===-8));
 assert.ok(result.gains.some(r=>r.symbol==='Cash interest'&&r.amount===5));
 assert.equal(result.profit+result.loss,rec.ranking);
 assert.equal(rec.ranking+rec.residual,rec.calendar);
});
test('matching definitions reconcile with no added account components',()=>{
 const rec=reconcilePnl(500,stock,[{date:'2026-01-02',components:{mtm:'500'}}],'ALL');
 assert.equal(rec.rows.length,0);assert.equal(rec.residual,0);
 assert.equal(rec.calendar,rec.ranking);
 assert.deepEqual(rankAccountPnl(stock,rec),stock);
});
test('missing bridge data leaves whole difference unattributed; no invented contribution',()=>{
 const rec=reconcilePnl(54142,stock,[],'ALL');
 assert.equal(rec.available,false);
 assert.equal(rec.rows.length,0);
 assert.equal(rec.ranking+rec.residual,rec.calendar);
 assert.equal(reconcilePnl(null,stock,[]).residual,null);
});
test('period filter and overlapping intervals never double count',()=>{
 const days=[...bridge,{start:'2026-01-01',date:'2026-01-05',components:{mtm:'9999',fx_translation:'12',dividends:'100'}}];
 const rec=reconcilePnl(300,stock,days,'2026');
 assert.deepEqual(rec.rows,[{key:'fx_translation',label:'FX translation',amount:12}]);
 assert.equal(rec.ranking+rec.residual,rec.calendar);
 const other=reconcilePnl(0,rankPnl([]),bridge,'2025');
 assert.equal(other.available,false);
});
test('account-only interval and zero-flow or negative components are ranked correctly',()=>{
 const empty=rankPnl([]);
 const rec=reconcilePnl(-5,empty,[{date:'2026-01-03',components:{mtm:'0',fx_translation:'-10',interest:'5',fees:'0'}}]);
 const result=rankAccountPnl(empty,rec);
 assert.equal(result.profit,5);assert.equal(result.loss,-10);assert.equal(rec.residual,0);
 assert.equal(result.days.length,0);assert.equal(rec.available,true);
});

test('large overlapping report is retained; matched FX rows and positive fee credits are attributed without duplicate trading FX',()=>{
 const stock=rankPnl([
  {start:'2025-01-01',date:'2025-12-31',rows:[{conid:'1',symbol:'AAA',amount:1200},{conid:'fx:USD',symbol:'FX cash MTM USD',amount:200}]},
  {start:'2025-12-30',date:'2026-01-02',rows:[{conid:'1',symbol:'AAA',amount:15}]},
  {start:'2026-01-01',date:'2026-01-02',rows:[{conid:'1',symbol:'AAA',amount:10}]}
 ]);
 assert.equal(stock.profit,1410);
 const rec=reconcilePnl(1470,stock,[{start:'2025-01-01',date:'2025-12-31',components:{mtm:'1200',net_fx_trading:'200',fx_translation:'5',fees:'15'}}]);
 assert.equal(rec.fx,205);assert.equal(rec.stockNet,1210);assert.equal(rec.ranking,1430);assert.equal(rec.residual,40);
 assert.equal(rec.rows.find(r=>r.key==='fees').label,'Fee credits / adjustments');
 assert.equal(rec.rows.some(r=>r.key==='net_fx_trading'),false);
});
test('principal return uses cumulative deposited principal, not previously accrued investment gain',()=>{
 const points=[{date:'2026-01-01',value:15000,deposits:10000},{date:'2026-01-02',value:15500,deposits:10000},{date:'2026-01-03',value:18000,deposits:12000}];
 const p=calendarPeriods(points,true,'2026-01-01',true);
 assert.equal(p[1].percent,5);
 assert.equal(calendarTotal(p).percent,50);
 assert.equal(calendarPeriods(points,true,null,true)[0].percent,null);
});

test('no FX field means unavailable, zero-valued verified FX remains zero',()=>{
 const stock=rankPnl([]);
 assert.equal(reconcilePnl(0,stock,[]).fx,null);
 assert.equal(reconcilePnl(0,stock,[{date:'2026-01-01',components:{mtm:'0',fx_translation:'0'}}]).fx,0);
});

test('cash-only archive before first stock purchase contributes verified FX, not missing stock profit',()=>{
 const dates=['2023-01-02','2024-01-02','2025-01-02'];
 const ranked=rankPnl([
  {date:dates[0],rows:[{conid:'fx:USD',symbol:'FX cash MTM USD',amount:'1000'}]},
  {date:dates[1],rows:[{conid:'fx:USD',symbol:'FX cash MTM USD',amount:'-200'}]},
  {date:dates[2],rows:[{conid:'1',symbol:'SYNTH',amount:'500'},{conid:'fx:USD',symbol:'FX cash MTM USD',amount:'100'}]}
 ]);
 assert.equal(ranked.days.length,3);
 const rec=reconcilePnl(1425,ranked,[{date:dates[2],components:{mtm:'600',fees:'25'}}]);
 assert.equal(rec.stockNet,500);assert.equal(rec.fxCash,900);assert.equal(rec.ranking,1425);assert.equal(rec.residual,0);
 assert.equal(rankAccountPnl(ranked,rec).gains[0].symbol,'FX cash MTM USD');
});

test('verified dividend accrual changes are account-level gains outside security MTM, while dividends and commissions remain included once',()=>{
 const stocks=rankPnl([{date:'2026-01-02',rows:[{conid:'1',symbol:'S',amount:1120},{conid:'fx:USD',symbol:'FX cash MTM USD',amount:51}]}]);
 const rec=reconcilePnl(1206,stocks,[{date:'2026-01-02',components:{mtm:'1150',dividends:'25',commissions:'-4',withholding_tax:'0',dividend_accruals:'30',fees:'5'}}]);
 assert.equal(rec.rows.find(r=>r.key==='dividend_accruals').amount,30);
 assert.equal(rec.rows.some(r=>r.key==='dividends'||r.key==='commissions'),false);
 assert.equal(rec.ranking,1206);assert.equal(rec.residual,0);
});
test('only a verified raw-total match qualifies a cent difference as rounding',()=>{
 const stock=rankPnl([{date:'2026-02-01',rows:[{conid:'1',symbol:'S',amount:10.004},{conid:'2',symbol:'T',amount:20.004}]}]);
 const exact=reconcilePnl(30.008,stock,[]);
 assert.deepEqual(exact.rows,[{key:'rounding',label:'Rounding adjustment',amount:0.01}]);
 assert.equal(exact.ranking,30.01);assert.equal(exact.residual,0);
 const unknown=reconcilePnl(30.018,stock,[]);
 assert.equal(unknown.rows.length,0);assert.equal(unknown.residual,0.02);
});
