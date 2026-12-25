import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {filterTrades,tradeHistoryDateRange,effectivePositionCost,formatTradeAmount} from '../site/model.js';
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
test('blank execution date fields resolve to five inclusive market days through Present',()=>{
  const now=new Date('2026-01-05T02:00:00Z'); // Jan 4 in New York
  assert.deepEqual(tradeHistoryDateRange('','',now),{from:'2025-12-31',to:'2026-01-04'});
  assert.deepEqual(tradeHistoryDateRange('','2026-01-03',now),{from:'2025-12-30',to:'2026-01-03'});
  assert.deepEqual(tradeHistoryDateRange('2025-11-01','',now),{from:'2025-11-01',to:'2026-01-04'});
  assert.deepEqual(tradeHistoryDateRange('2025-10-02','2025-10-04',now),{from:'2025-10-02',to:'2025-10-04'});
  assert.deepEqual(tradeHistoryDateRange('','',new Date('2026-03-09T04:00:00Z')),{from:'2026-03-05',to:'2026-03-09'});
  const samples=['2025-12-30','2025-12-31','2026-01-04','2026-01-05'].map(date=>({...rows[0],date}));
  assert.deepEqual(filterTrades(samples,tradeHistoryDateRange('','',now)).map(row=>row.date),['2026-01-04','2025-12-31']);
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


// Use the actual app renderer with minimal DOM node identity semantics.
// The browser regression additionally verifies native focus and disclosure.
test('unchanged trade history preserves native currency options and row nodes',()=>{
  class Element {
    constructor(tag='div'){this.tag=tag;this.children=[];this.dataset={};this.value='';this.textContent='';}
    replaceChildren(...children){this.children=children;if(this.tag==='select')this.value=children[0]?.value||'';}
    append(...children){this.children.push(...children);}
    querySelectorAll(){return this.children.filter(el=>el.tag==='details'&&el.open);}
    get options(){return this.children;}
    setAttribute(name,value){this[name]=value;}
  }
  class Option extends Element{constructor(label,value){super('option');this.textContent=label;this.value=value;}}
  const elements=new Map();
  const document={
    getElementById(id){if(!elements.has(id))elements.set(id,new Element(id==='trade-history-currency'?'select':'div'));return elements.get(id);},
    createElement(tag){return new Element(tag);}
  };
  const source=readFileSync(new URL('../site/app.js',import.meta.url),'utf8');
  const start=source.indexOf('function renderTradeHistory('),end=source.indexOf('\nimport {strategyFigures',start);
  assert.ok(start>=0&&end>start);
  const context={document,Option,filterTrades,tradeHistoryDateRange,formatTradeAmount,recentTradeReport:null,recentTradeLoading:false,recentTradeError:'',account:{authenticated:true}};
  runInNewContext(source.slice(start,end),context);
  const get=id=>document.getElementById('trade-history-'+id);
  const report={trade_history:{status:'complete',rows:[{...rows[0],quantity:'2',price:'25',commission:'-1',commission_currency:'USD',net_cash:'-51'}]}};
  get('sort').value='date-asc';
  get('from').value='2026-01-01';get('to').value='2026-01-03';
  context.renderTradeHistory(report,true);
  const option=get('currency').options[1],row=get('results').children[0];
  get('currency').value='USD';
  row.open=true;
  context.recentTradeLoading=true;
  context.renderTradeHistory(structuredClone(report),true);
  assert.equal(get('currency').options[1],option,'native dropdown option must not be replaced');
  assert.equal(get('currency').value,'USD');
  assert.equal(get('results').children[0],row,'unchanged execution DOM must retain identity');
  assert.equal(row.open,true);
  assert.match(get('recent-status').textContent,/Checking recent/);
  context.recentTradeLoading=false;
  report.trade_history.rows[0].commission='-2';
  context.renderTradeHistory(report,true);
  assert.notEqual(get('results').children[0],row,'changed execution must update');
  assert.equal(get('currency').options[1],option);
  context.renderTradeHistory(null,false);
  assert.equal(get('currency').options.length,1);
  assert.equal(get('currency').value,'');
  assert.notEqual(get('results').children[0],row);
  assert.match(get('results').children[0].textContent,/No confirmed executions/);
  get('from').value='';get('to').value='2026-01-03';
  context.renderTradeHistory(report,true);
  assert.equal(get('from-default').textContent,'2025-12-30');
  assert.equal(get('from')['aria-label'],'From (default 2025-12-30)');
  assert.equal(get('from').value,'','rolling default must not become an explicit filter');
  get('to').value='2026-01-04';
  context.renderTradeHistory(report,true);
  assert.equal(get('from-default').textContent,'2025-12-31');
  get('from').value='2026-01-01';
  context.renderTradeHistory(report,true);
  assert.equal(get('from')['aria-label'],'From');
  assert.equal(get('from').value,'2026-01-01');

});

test('recent execution download does not enqueue a competing dashboard poll',()=>{
  const source=readFileSync(new URL('../site/app.js',import.meta.url),'utf8');
  const start=source.indexOf('async function refresh(withHistory'),end=source.indexOf('async function action(fn)',start);
  const calls=[],el={open:false,dataset:{}};
  const context={pageLeaving:false,csrf:'TEST',$:()=>el,strategyReconciliation:false,
    manualPermissionBusy:false,manualPreviewSession:null,recentTradeLoading:true,
    manualHistoryPending:false,refreshRunning:false,clearTimeout(){},poll:null,
    brokerGeneration:1,strategyReconciliationEpoch:1,viewGeneration:1,
    account:{authenticated:true,paper:true},displayAccount:{authenticated:true},
    performance:{now:()=>0},dashboardSeq:0,api(url){calls.push(url);return new Promise(()=>{});},
    document:{hidden:false},navigator:{onLine:true}};
  runInNewContext(source.slice(start,end)+'\nrefresh(false);',context);
  assert.deepEqual(calls,[],'slow execution read shares the broker lane');
  context.recentTradeLoading=false;
  runInNewContext('refresh(false);',context);
  assert.deepEqual(calls,['/api/dashboard'],'normal account refresh must resume');
});
