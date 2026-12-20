import {test} from 'node:test';
import assert from 'node:assert/strict';
import {strategyFigures} from '../site/model.js';

const flat={id:'a',currency:'USD',net_allocated_capital:'800',cash_balance:'880',position:{quantity:0}};
const open={id:'b',currency:'USD',net_allocated_capital:'200',cash_balance:'40',position:{quantity:2},
  valuation:{mark_price:'70',as_of:'1000'}};

test('open strategy uses a fresh bid and combined return is weighted by allocated capital',()=>{
  const result=strategyFigures([flat,open],1001);
  assert.equal(result.capital,1000);
  assert.equal(result.equity,1060);
  assert.equal(result.pnl,60);
  assert.equal(result.percent,6);
  assert.equal(result.byId.get('a'),10);
  assert.equal(result.byId.get('b'),-10);
  assert.equal(result.expires,1015);
});
test('missing, future, expired and invalid bids cannot become a zero-valued position',()=>{
  for(const valuation of [null,{mark_price:null,as_of:1015},{mark_price:'0',as_of:1015},
      {mark_price:'70',as_of:1016},open.valuation]){
    const result=strategyFigures([flat,{...open,valuation}],1015);
    assert.equal(result.equity,null);
    assert.equal(result.percent,null);
    assert.equal(result.byId.get('a'),10);
    assert.equal(result.byId.get('b'),null);
    assert.equal(result.unpriced,1);
  }
  assert.throws(()=>strategyFigures([{...flat,cash_balance:null}],1015));
});
test('no strategies, zero capital and mixed currencies never produce a combined percentage',()=>{
  assert.equal(strategyFigures([],1000).capital,null);
  const mixed=strategyFigures([flat,{...open,currency:'AUD'}],1000);
  assert.equal(mixed.equity,null);
  assert.equal(mixed.byId.get('b'),-10);
  assert.equal(mixed.percent,null);
  assert.equal(strategyFigures([{...flat,net_allocated_capital:'0'}],1000).percent,null);
});
