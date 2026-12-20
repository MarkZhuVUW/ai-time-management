import {test} from 'node:test';import assert from 'node:assert/strict';
import {calendarPeriods,calendarTotal,rankPnl,reconcilePnl} from '../site/model.js';

// Synthetic account: deposit, MTM gain, dividends, fees, FX, missing day.
const points=[
 {date:'2026-01-01',value:'10000',deposits:'10000'},
 {date:'2026-01-02',value:'10600',deposits:'10000'},
 {date:'2026-01-05',value:'11300',deposits:'11000'}]; // +1000 deposit, +? pnl
const bridge=[
 {date:'2026-01-02',components:{mtm:'550',dividends:'80',withholding_tax:'-12',interest:'5',commissions:'-8',fees:'-2',fx_translation:'-13'}},
 {start:'2026-01-03',date:'2026-01-05',components:{mtm:'-300',dividends:'0',commissions:'-5',fx_translation:'5'}}];
test('calendar total reconciles exactly with ranking net plus bridge',()=>{
 const calendar=calendarTotal(calendarPeriods(points)).amount; // 600 + (11200-10600-1000)=-400 => 200
 assert.equal(calendar,300);
 // Ranking covers only first day stock MTM 500 of 550; second interval missing.
 const ranking=rankPnl([{date:'2026-01-02',rows:[{conid:'1',symbol:'AAA',amount:'700'},{conid:'2',symbol:'BBB',amount:'-200'}]}]);
 assert.equal(ranking.profit+ranking.loss,500);
 const rec=reconcilePnl(calendar,ranking.profit+ranking.loss,bridge,'ALL');
 assert.equal(rec.available,true);
 const sum=rec.ranking+rec.rows.reduce((a,r)=>a+r.amount,0);
 assert.equal(Math.round(sum*100)/100,rec.calendar);
 const byKey=Object.fromEntries(rec.rows.map(r=>[r.key,r.amount]));
 assert.equal(byKey.mtm_not_in_ranking,-250); // (550-300)-500
 assert.equal(byKey.dividends,80);
 assert.equal(byKey.withholding_tax,-12);
 assert.equal(byKey.commissions,-13);
 assert.equal(byKey.fx_translation,-8);
 assert.equal(byKey.residual??0,0);
});
test('matching definitions reconcile with no bridge rows needed beyond mtm',()=>{
 const rec=reconcilePnl(500,500,[{date:'2026-01-02',components:{mtm:'500'}}],'ALL');
 assert.equal(rec.rows.length,0);
 assert.equal(rec.calendar,rec.ranking);
});
test('missing bridge data labels whole difference unattributed',()=>{
 const rec=reconcilePnl(54142,33668,[],'ALL');
 assert.equal(rec.available,false);
 assert.equal(rec.rows[0].key,'unattributed');
 assert.equal(rec.ranking+rec.rows[0].amount,rec.calendar);
});
test('period filter and overlapping intervals never double count',()=>{
 const days=[...bridge,{start:'2026-01-01',date:'2026-01-05',components:{mtm:'9999'}}];
 const rec=reconcilePnl(300,500,days,'2026');
 const sum=rec.ranking+rec.rows.reduce((a,r)=>a+r.amount,0);
 assert.equal(Math.round(sum*100)/100,300);
 const other=reconcilePnl(0,0,bridge,'2025');
 assert.equal(other.available,false);
});
