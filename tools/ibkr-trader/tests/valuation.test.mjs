import {test} from 'node:test';
import assert from 'node:assert/strict';
import {accountValuation,accountDailyPnl,calendarPeriods,calendarTotal,gain,liveHistory,portfolioCurve,range,positionSource,positionSessions,displayQuoteSessions,positionCostReturn} from '../site/model.js';

const seconds=iso=>String(Date.parse(iso)/1000);
const yesterday=seconds('2026-01-04T04:59:50Z');
const today=seconds('2026-01-04T05:00:01Z');
const data={nav_nzd:'250',nav_timestamp:yesterday,quote_timestamp:today,timestamp:today};
const history=[
  {date:'2025-12-31',value:'100',deposits:'100'},
  {date:'2026-01-03',value:'220',deposits:'200'}
];
const through=history.at(-1).date;

test('a quote crosses NY midnight without re-dating the official NAV',()=>{
  assert.deepEqual(accountValuation(data),{nav:'250',estimated:false,date:'2026-01-03',time:'23:59:50'});
  // IBKR Net Liq is verbatim; a local estimate never replaces or re-dates it.
  assert.deepEqual(accountValuation({...data,estimated_nav_nzd:'260'}),
    {nav:'250',estimated:false,date:'2026-01-03',time:'23:59:50'});
  assert.equal(accountValuation({...data,estimated_nav_nzd:'260',nav_timestamp:today,quote_timestamp:yesterday}).date,'2026-01-04');
  assert.deepEqual(accountValuation({estimated_nav_nzd:'260',quote_timestamp:today,timestamp:today}),
    {nav:'260',estimated:true,date:'2026-01-04',time:'00:00:01'});
  assert.equal(accountValuation({timestamp:seconds('2026-06-01T04:01:02Z')}).time,'00:01:02');
  assert.equal(accountValuation(null).date,'');
  assert.equal(accountValuation({nav_timestamp:'bad',timestamp:1e25}).date,'');
  for(const invalid of [null,'','0','-100','NaN',Infinity]){
    assert.equal(accountValuation({...data,estimated_nav_nzd:invalid}).nav,'250');
  }
});

test('IBKR NAV changes move the daily, YTD, inception and chart endpoints together',()=>{
  for(const estimate of [250,260,270,198]){
    const {nav,date}=accountValuation({...data,nav_nzd:String(estimate),nav_timestamp:today,estimated_nav_nzd:'999'});
    const points=liveHistory(history,nav,date,through);
    const daily=accountDailyPnl(history,nav,date,through);
    const calendar=calendarPeriods(points,true);
    assert.equal(daily.amount,estimate-220);
    assert.equal(daily.percent,calendar.at(-1).percent);
    assert.equal(gain(points,true).amount,estimate-200);
    assert.equal(gain(points,true).percent,portfolioCurve(points,true).at(-1).value);
    assert.equal(gain(range(points,'YTD')).percent,calendarTotal(calendar).percent);
  }
  assert.equal(history.length,2);
  assert.equal(history.at(-1).value,'220');
});

test('confirmed deposit replaces intraday P&L exactly once, stale or missing statements stay unavailable',()=>{
  const final=[...history,{date:'2026-01-04',value:'265',deposits:'230'}];
  const date=final.at(-1).date;
  const daily=accountDailyPnl(final,'270',date,date);
  assert.equal(daily.provisional,false);
  assert.equal(daily.amount,15);
  assert.equal(daily.percent,calendarPeriods(final).at(-1).percent);
  assert.equal(liveHistory(final,'270',date,date),final);
  assert.equal(gain(final,true).amount,35);
  for(const [day,through] of [['2026-01-10','2026-01-09'],['2026-01-05','2026-01-05']]){
    assert.equal(liveHistory(history,270,day,through),history);
    assert.equal(accountDailyPnl(history,270,day,through),null);
  }
});

test('missing intervening weekdays are periods, weekends alone can still be a daily move',()=>{
  const friday=[{date:'2026-12-11',value:'200',deposits:'100'}];
  assert.equal(accountDailyPnl(friday,230,'2026-12-14','2026-12-11').multiDay,false);
  assert.equal(accountDailyPnl(friday,230,'2026-12-15','2026-12-11').multiDay,true);
});

test('one selected valuation label distinguishes fresh marks, real-time trades and stale data',()=>{
  const p={quantity:'10',cost_basis_local:'900',marked_value_local:'1080',return_source:'IBKR P&L',
    return_timestamp:today,regular_reference:'100',regular_price:'88',regular_source:'Delayed'};
  assert.equal(positionCostReturn(p),20);
  assert.equal(positionSource(p,today),'IBKR mark');
  assert.equal(positionSource({...p,return_source:'IBKR portfolio'},today),'IBKR mark');
  assert.equal(positionSource({...p,return_source:'Streaming'},today),'Real-time');
  assert.equal(positionSource({...p,return_source:'Delayed'},today),'Delayed');
  assert.equal(positionSource({...p,return_source:'Frozen'},today),'Close');
  assert.equal(positionSource(p,today+61),'Last mark');
  assert.equal(positionSource({},today),'Last mark');
  assert.equal(accountValuation({...data,estimated_nav_nzd:'300',mark_timestamp:yesterday}).date,'2026-01-03');
});

test('RTH and outside-hours changes stay separate and accurately labelled',()=>{
  const regular={quote_phase:'Regular',regular_price:'278.61',regular_change_percent:'1.21',regular_source:'Streaming',market_price:'280.87',change_percent:'0.81'};
  assert.equal(positionSessions(regular).price,'278.61');
  assert.equal(positionSessions(regular).pct,'1.21');
  assert.equal(positionSessions(regular).extended,false);
  for(const [phase,label,source] of [['After-hours','盘后','Delayed'],['Pre-market','盘前','IBKR mark'],['Overnight','24h','Streaming'],['Early','24h','Historical']]){
    const x=positionSessions({...regular,quote_phase:phase,extended_session:phase,extended_price:'280.379',extended_change_percent:'0.63',extended_source:source});
    assert.equal(x.label,label);assert.equal(x.pct,'1.21');assert.equal(x.extendedPct,'0.63');assert.equal(x.extendedPrice,'280.379');
  }
  const closed=positionSessions({...regular,quote_phase:'Closed',extended_session:'After-hours',extended_source:'Last trade',extended_change_percent:'0.63'});
  assert.equal(closed.source,'Closed');assert.equal(closed.label,'盘后');assert.equal(closed.extendedPct,'0.63');
  const estimate=positionSessions({...regular,quote_phase:'Closed',extended_session:'Closed',extended_source:'Last mark',extended_change_percent:'0.81'});
  assert.equal(estimate.label,'闭市估值');assert.equal(estimate.extendedPct,'0.81');
  const missing=positionSessions({...regular,quote_phase:'Closed'});
  assert.equal(missing.label,'闭市');assert.equal(missing.extendedPct,undefined);
  assert.equal(positionSessions({market_price:'100',change_percent:null}).price,'100');
});

test('session source ages without rewriting the original price',()=>{
 const p={quote_phase:'Regular',regular_source:'Streaming',regular_price:'105',regular_change_percent:5,change_timestamp:Number(today)};
 assert.equal(positionSessions(p,Number(today)).source,'Real-time');
 assert.equal(positionSessions(p,Number(today)+61).source,'Last trade');
 assert.equal(positionSessions({...p,regular_source:'IBKR mark'},Number(today)+61).source,'Last mark');
 assert.equal(positionSessions({...p,regular_source:'Delayed'},Number(today)+1261).source,'Last trade');
 assert.equal(positionSessions(p,Number(today)-1).source,'Last trade');
 assert.equal(positionSessions({...p,regular_source:'Delayed'},Number(today)+900).price,'105');
});

test('last available quote survives missing fields without inventing timestamps or crossing lots',()=>{
  const cache=new Map(),p={conid:1,symbol:'AAA',currency:'USD',quantity:'2',cost_basis_local:'100',quote_phase:'Regular',
    regular_price:'110',regular_change_percent:'0',regular_reference:'110',regular_source:'Streaming',change_timestamp:100};
  const read=(rows,now)=>displayQuoteSessions(rows,cache,now).get('1');
  const gap={...p,regular_price:null,regular_change_percent:null,regular_reference:null,regular_source:null,change_timestamp:null};
  assert.deepEqual(read([gap],99).retained,{});
  assert.equal(read([p],100).source,'Real-time');
  const stale=read([gap],10000);
  assert.equal(stale.price,'110');assert.equal(stale.pct,'0');
  assert.equal(stale.source,'Last quote');assert.deepEqual(stale.retained,{price:100,pct:100});
  assert.equal(gap.regular_price,null);
  const partial=read([{...p,regular_price:'112',regular_change_percent:null,change_timestamp:10001}],10001);
  assert.equal(partial.price,'112');assert.equal(partial.pct,'0');assert.deepEqual(partial.retained,{pct:100});
  const next=read([{...p,regular_price:'113',regular_change_percent:'3',change_timestamp:10002}],10002);
  assert.equal(next.pct,'3');assert.deepEqual(next.retained,{});
  assert.equal(next.source,'Real-time');
  const referenceChanged=read([{...gap,regular_reference:'120'}],10003);
  assert.equal(referenceChanged.price,'113');assert.equal(referenceChanged.pct,null);
  assert.equal(read([{...gap,quantity:'3'}],10004).price,null);
  read([p],10005);read([],10006);assert.equal(cache.size,0);assert.equal(read([gap],10007).price,null);
  const after={...p,quote_phase:'After-hours',extended_session:'After-hours',extended_price:'111',extended_change_percent:'1'};
  read([after],10008);
  const extendedGap=read([{...after,extended_price:null,extended_change_percent:null}],10009);
  assert.equal(extendedGap.extendedPrice,'111');assert.equal(extendedGap.extendedPct,'1');
  assert.equal(read([{...gap,quote_phase:'Pre-market',extended_session:'Pre-market'}],10010).extendedPct,undefined);
  assert.equal(read([{...gap,quote_phase:'Regular'}],10011).price,null);
  const legacy={conid:1,symbol:'AAA',quantity:'2',market_price:'100',change_percent:'1'};
  read([legacy],10012);
  assert.equal(read([{...legacy,market_price:null,change_percent:''}],10013).price,'100');
});
