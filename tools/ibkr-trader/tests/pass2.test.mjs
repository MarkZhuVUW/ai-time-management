import {test} from 'node:test';import assert from 'node:assert/strict';
import {path,accountValuation,positionValue,displayPositions,sortPositions,netLiqPercent,twr,twrCurve,gain,dailyPnlFigure,shouldApplySnapshot} from '../site/model.js';

test('IBKR Net Liq verbatim; estimate only marked fallback, never alternating',()=>{
  const base={nav_nzd:'1000.00',nav_timestamp:1767225600,timestamp:1767225600};
  for(const est of ['1005','995',null,undefined,'0','bad']){
    const v=accountValuation({...base,estimated_nav_nzd:est});
    assert.equal(v.nav,'1000.00');assert.equal(v.estimated,false);
  }
  const fallback=accountValuation({estimated_nav_nzd:'1005',timestamp:1767225600});
  assert.equal(fallback.nav,'1005');assert.equal(fallback.estimated,true);
  assert.equal(accountValuation({nav_nzd:'0',estimated_nav_nzd:'5',timestamp:1767225600}).estimated,true);
});

test('position value is IBKR verbatim; marked estimate only when IBKR missing',()=>{
  assert.deepEqual(positionValue({value_nzd:'200',marked_value_nzd:'210'}),{value:200,estimated:false});
  assert.deepEqual(positionValue({value_nzd:null,marked_value_nzd:'210'}),{value:210,estimated:true});
  assert.deepEqual(positionValue({value_nzd:null,marked_value_nzd:null}),{value:null,estimated:false});
  // Alternating marked estimates cannot move sort order or weight.
  const rows=[{symbol:'A',value_nzd:'900',marked_value_nzd:'100'},{symbol:'B',value_nzd:'200',marked_value_nzd:'9999'}];
  assert.deepEqual(sortPositions(rows).map(r=>r.symbol),['A','B']);
  rows[0].marked_value_nzd='1';rows[1].marked_value_nzd='2';
  assert.deepEqual(sortPositions(rows).map(r=>r.symbol),['A','B']);
  assert.equal(netLiqPercent({value_nzd:'200',marked_value_nzd:'210'},'250'),80);
});

test('snapshot gate ignores out-of-order and duplicate responses',()=>{
  assert.equal(shouldApplySnapshot(0,1),true);
  assert.equal(shouldApplySnapshot(5,5),false);
  assert.equal(shouldApplySnapshot(5,4),false);
  assert.equal(shouldApplySnapshot(5,6),true);
  assert.equal(shouldApplySnapshot(null,1),true);
});

test('TWR matches IBKR white-paper daily factor',()=>{
  // BMV 4,629,129.14 EMV 4,197,829.64 CF -225,000 -> -4.68%
  const pts=[{date:'2011-10-03',value:'4629129.14',deposits:'0'},
             {date:'2011-10-04',value:'4197829.64',deposits:'-225000'}];
  assert.ok(Math.abs(twr(pts).percent-(-4.68))<0.005);
});

test('TWR known series: mid-period deposit does not inflate return',()=>{
  // +10%, deposit doubles capital, +10% => TWR 21%; simple return differs.
  const pts=[{date:'2026-01-01',value:'1000',deposits:'1000'},
             {date:'2026-01-02',value:'1100',deposits:'1000'},
             {date:'2026-01-03',value:'2420',deposits:'2100'}];
  const r=twr(pts,true);
  assert.ok(Math.abs(r.percent-21)<1e-9);
  assert.notEqual(Math.round(gain(pts,true).percent*100)/100,21);
  assert.equal(r.start,'2026-01-01');assert.equal(r.end,'2026-01-03');
});

test('TWR flat unfunded lead-in, gaps, FX-denominated NAV, provisional endpoint',()=>{
  const pts=[{date:'2022-03-29',value:'0',deposits:'0'},
             {date:'2022-03-30',value:'0',deposits:'0'},
             {date:'2022-04-01',value:'1050',deposits:'1000'},
             {date:'2022-04-20',value:'1155',deposits:'1000'},
             {date:'2022-04-21',value:'1270.5',deposits:'1000',provisional:true}];
  const r=twr(pts,true);
  assert.ok(Math.abs(r.percent-(1.05*1.10*1.10-1)*100)<1e-9);
  assert.equal(r.provisional,true);
  assert.ok(Math.abs(r.confirmedPercent-(1.05*1.10-1)*100)<1e-9);
  assert.equal(r.confirmedEnd,'2022-04-20');
});

test('TWR withdrawal, invalid capital restart, empty series',()=>{
  assert.equal(twr([],true),null);
  assert.equal(twr([{date:'2026-01-01',value:'0',deposits:'0'}],true),null);
  const pts=[{date:'2026-01-01',value:'1000',deposits:'0'},
             {date:'2026-01-02',value:'0',deposits:'-1000'},
             {date:'2026-01-03',value:'500',deposits:'-500'},
             {date:'2026-01-04',value:'550',deposits:'-500'}];
  const r=twr(pts);
  assert.equal(r.restarted,false);
  assert.ok(Math.abs(r.percent-10)<1e-9);
  const broken=twr([{date:'2026-01-01',value:'100',deposits:'0'},
    {date:'2026-01-02',value:'500',deposits:'-200'},
    {date:'2026-01-03',value:'550',deposits:'-200'}]);
  assert.equal(broken.restarted,true);
  assert.ok(Math.abs(broken.percent-10)<1e-9);
});

test('Daily P&L uses the same NAV movement as Calendar even when IBKR reports the opposite sign',()=>{
  const account={nav_nzd:'1090',daily_pnl_nzd:'100',daily_pnl_timestamp:1767373200,nav_timestamp:Date.parse('2026-01-02T17:00:00Z')/1000};
  const points=[{date:'2026-01-01',value:'1100',deposits:'500'}];
  assert.equal(dailyPnlFigure(account,[],null,true),null);
  const fig=dailyPnlFigure(account,points,'2026-01-01',true);
  assert.equal(fig.amount,-10);assert.equal(fig.percent,-2);assert.equal(fig.provisional,true);
  assert.equal(dailyPnlFigure(account,points,'2026-01-01',false).percent,null);
  assert.equal(dailyPnlFigure(account,points,'2025-12-31',true),null);
  assert.equal(dailyPnlFigure(account,[{...points[0],deposits:'0'}],'2026-01-01',true).percent,null);
  // Statement supersedes intraday estimate; external deposit is not gain.
  const confirmed=[...points,{date:'2026-01-02',value:'1190',deposits:'600'}];
  const settled=dailyPnlFigure(account,confirmed,'2026-01-02',true);
  assert.equal(settled.amount,-10);assert.equal(settled.percent,-10/600*100);
  assert.equal(settled.provisional,false);
  assert.equal(dailyPnlFigure({nav_nzd:'1090',timestamp:account.nav_timestamp},[],null,true),null);
});

test('TWR curve endpoints match headline TWR',()=>{
  const pts=[{date:'2026-01-01',value:'1000',deposits:'1000'},
             {date:'2026-01-02',value:'1100',deposits:'1000'},
             {date:'2026-01-03',value:'2420',deposits:'2100',provisional:true}];
  const curve=twrCurve(pts,true);
  assert.ok(Math.abs(curve.at(-1).value-twr(pts,true).percent)<1e-9);
  assert.equal(curve.at(-1).provisional,true);
  assert.deepEqual(twrCurve([{date:'2026-01-01',value:'0',deposits:'0'}],true),[]);
});

test('position value, sort and weight agree through quote gaps and closed lots',()=>{
  const cache=new Map();
  const a={symbol:'AAA',conid:'1',currency:'USD',quantity:'2',value_nzd:'200'};
  const b={symbol:'BBB',conid:'2',currency:'USD',quantity:'1',value_nzd:'150'};
  const gap={...a,value_nzd:null,marked_value_nzd:'110'};
  displayPositions([a,b],cache,0);
  const temporary=displayPositions([b,gap],cache,1000);
  assert.equal(temporary[0].lastReported,true);
  assert.equal(netLiqPercent(temporary[0],400),50);
  assert.equal(gap.value_nzd,null);
  const stale=displayPositions([gap,b],cache,16000);
  assert.equal(stale[0].symbol,'BBB');
  assert.deepEqual(positionValue(stale[1]),{value:110,estimated:true});
  displayPositions([a],cache,17000);
  assert.equal(displayPositions([{...gap,quantity:'1'}],cache,17100)[0].lastReported,undefined);
  displayPositions([a],cache,18000);
  displayPositions([],cache,18100);
  assert.equal(cache.size,0);
  assert.equal(positionValue(displayPositions([gap],cache,18200)[0]).value,110);
});
test('headline and curve start at the same funded close and label multi-day flows',()=>{
  const points=[{date:'2025-12-31',value:'0',deposits:'0'},
    {date:'2026-01-01',value:'105',deposits:'100'},
    {date:'2026-01-07',value:'231',deposits:'205'}];
  for(const inception of [false,true]){
    const headline=twr(points,inception),curve=twrCurve(points,inception);
    assert.equal(headline.start,curve[0].date);
    assert.equal(headline.start,'2026-01-01');
    assert.equal(headline.approximate,true);
    assert.equal(headline.percent,curve.at(-1).value);
    assert.ok(Math.abs(headline.percent-(inception?15.5:10))<1e-8);
  }
});

test('chart breaks the line when invalid capital starts a new return series',()=>{
  const d=path([{value:0},{value:10},{value:0,restarted:true},{value:5}],'value');
  assert.deepEqual(d.match(/[ML]/g),['M','L','M','L']);
});

test('official IBKR statement TWR replaces only its matching interval, not contributed-capital return',()=>{
  const pts=[{date:'2025-12-31',value:'0',deposits:'0'},
             {date:'2026-01-01',value:'1000',deposits:'1000'},
             {date:'2026-01-02',value:'1100',deposits:'1000'},
             {date:'2026-01-03',value:'2420',deposits:'2100'},
             {date:'2026-01-04',value:'2662',deposits:'2100',provisional:true}];
  const direct=[{start:'2025-12-31',date:'2026-01-03',percent:'19.5'}];
  assert.ok(Math.abs(gain(pts.slice(0,-1),true).percent-320/2100*100)<1e-9);
  const confirmed=twr(pts.slice(0,-1),true,direct);
  assert.equal(confirmed.source,'official');
  assert.ok(Math.abs(confirmed.percent-19.5)<1e-9);
  const live=twr(pts,true,direct);
  assert.equal(live.source,'mixed');assert.equal(live.confirmedSource,'official');
  assert.ok(Math.abs(live.percent-(1.195*1.1-1)*100)<1e-9);
  assert.ok(Math.abs(twrCurve(pts,true,direct).at(-1).value-live.percent)<1e-9);
  const narrower=twr(pts.slice(1,-1),false,direct);
  assert.equal(narrower.source,'estimated');assert.ok(Math.abs(narrower.percent-21)<1e-9);
});
