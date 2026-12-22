import {test} from 'node:test';
import assert from 'node:assert/strict';
import {filterTrades,effectivePositionCost,formatTradeAmount} from '../site/model.js';
const rows=[
  {date:'2026-01-01',time:'11:00:00',symbol:'AAA',currency:'USD',side:'BUY',proceeds:'-50'},
  {date:'2026-01-02',time:'12:00:00',symbol:'AAA',currency:'USD',side:'SELL',proceeds:'100'},
  {date:'2026-01-03',symbol:'BBB',currency:'NZD',side:'BUY',proceeds:'-200'},
];
test('filters and sorts without mutating original broker executions',()=>{
  assert.deepEqual(filterTrades(rows,{query:'aaa',side:'SELL',from:'2026-01-02'}),[rows[1]]);
  assert.deepEqual(filterTrades(rows,{sort:'date-asc'}),rows);
  assert.deepEqual(filterTrades(rows,{sort:'amount-desc'}),[rows[2],rows[1],rows[0]]);
  assert.deepEqual(filterTrades(rows,{currency:'USD',sort:'amount-asc'}),[rows[0],rows[1]]);
  assert.equal(rows[0].symbol,'AAA');
});
test('only matching position quantities and complete reports yield effective cost, including negative values',()=>{
  const position={conid:'1',currency:'USD',quantity:'10'};
  const basis={complete_since_inception:true,cost_basis:{'1':{quantity:'10',currency:'USD',effective_cost:'-2.5',confirmed_through:'2026-01-04'}}};
  assert.deepEqual(effectivePositionCost(position,basis),{amount:-2.5,through:'2026-01-04'});
  assert.equal(effectivePositionCost({...position,quantity:'9'},basis),null);
  assert.equal(effectivePositionCost({...position,currency:'NZD'},basis),null);
  assert.equal(effectivePositionCost(position,{...basis,complete_since_inception:false}),null);
  assert.equal(formatTradeAmount(null,'USD'),'—');
  assert.equal(formatTradeAmount('-2.5','USD'),'USD -2.5');
});
