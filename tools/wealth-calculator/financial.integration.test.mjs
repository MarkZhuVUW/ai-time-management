import test from "node:test";
import assert from "node:assert/strict";
import {calculationReadiness,importSettings,serializeSettings,viewDefaults} from "./site/parameters.mjs";
import {simulate,simulateRetirement,routeDefs} from "./site/model.mjs";
import {taxPolicy} from "./site/tax.mjs";
import {renderAssetAnalytics,moneyScale} from "./site/view.mjs";

import {fictional,simple,scenarios} from "./financial.mock.mjs";
import {ibkrMonths,plannedInvestment} from "./site/plan.mjs";
import {investmentYear} from "./site/expense-model.mjs";

test("fixed NZ budget recalculates progressive tax, ACC and employee KiwiSaver before the IBKR gap",()=>{
 const p=ready({start:2026,fiRoute:0,base:160000,bonus:46000,ksEmp:4,
  loan:500000,rate:4,pay:2300,freq:26,fiWorkYears:2,fiYears:1},simple);
 const normal=simulateRetirement(p),route={id:"A",months:normal.fullMonths};
 for(const year of [2026,2027]){
  const report=investmentYear(year,route,p,{months:Array.from({length:12},()=>({actual:3500}))},year+"-12-23");
  let expected=-2300*26;
  for(let i=0;i<12;i++){
   const policy=taxPolicy({...p,start:year-1},i);
   expected+=(p.base-policy.nzIncome(p.base)-policy.acc(p.base)-p.base*.04)/12;
  }
  assert.equal(report.target,Math.round(expected*100)/100);
  assert.equal(report.gap,Math.round((expected-42000)*100)/100);
  assert.equal(report.average,report.gap);
 }
 assert.equal(normal.fullMonths[0].gross,(p.base+p.bonus)/12);
 assert.notEqual(normal.fullMonths[0].total,simulateRetirement({...p,bonus:0}).fullMonths[0].total);
});

test("selected NZ / AU route replays payroll without bonus, including migration, job gap, Super and retirement",()=>{
 for(const [fiRoute,def] of routeDefs.entries()){
  const p={...ready({start:2026,fiRoute,base:155000,bonus:105000,auuplift:22,
   move:2,gap:1,sellAU:2,sellNZ:2,home:850000,fiWorkYears:2,fiYears:1},simple),auNcc:0};
  const original=simulateRetirement(p),reference=simulateRetirement({...p,bonus:0});
  const route={id:def.id,months:original.fullMonths},snapshot=structuredClone(original);
  for(const y of [2027,2028]){
   const plan=ibkrMonths(y,route,{...p,fiRoute:(fiRoute+1)%4});
   const start=(y-2027)*12;
   assert.deepEqual(plan,reference.fullMonths.slice(start,start+12));
   assert.deepEqual(ibkrMonths(y,{id:def.id,months:reference.fullMonths},{...p,bonus:0}),plan);
   if(def.au&&y===2027){
    assert.equal(plan[2].gross,0);
    assert.ok(plan[3].gross>0&&plan[3].gross<original.fullMonths[3].gross);
    assert.ok(plan.some(m=>m.sacrifice>0));
    assert.ok(plan.some(m=>plannedInvestment(m)>0));
   }
  }
  assert.deepEqual(original,snapshot);
  assert.deepEqual(ibkrMonths(2029,route,p).map(plannedInvestment),Array(12).fill(0));
 }
});

test("IBKR from January of start year, uninflated and independent of the closing assets and future events",()=>{
 for(const [fiRoute,def] of routeDefs.entries()){
  const p=ready({start:2026,fiRoute,other:60000,nzLife:1000,fiWorkYears:1,fiYears:2,
   inflation:15,move:0,sellNZ:0,sellAU:0,chinaAsset:200000,chinaSellYear:1},simple);
  const original=simulateRetirement(p),route={id:def.id,months:original.fullMonths};
  const before=structuredClone(original);
  const today="2026-12-23",actuals={months:Array.from({length:12},()=>({actual:3500}))};
  const base=investmentYear(2026,route,p,actuals,today);
  assert.equal(base.target,48000);
  assert.equal(base.actual,42000);
  assert.equal(base.rows.length,12);
  assert.equal(base.gap,6000);assert.equal(base.average,6000);
  assert.ok(base.rows.every(r=>r.actual===3500&&!Object.hasOwn(r,"target")));
  assert.equal(ibkrMonths(2026,route,p),ibkrMonths(2026,route,p));
  const next=investmentYear(2027,route,p,null,"2027-12-31");
  assert.equal(next.target,def.au?0:48000);
  assert.equal(investmentYear(2028,route,p,null,"2028-01-02").target,0);
  assert.deepEqual(original,before);
  assert.deepEqual(simulateRetirement(p),before);
 }
});
test("starting-year payroll uses the actual fiscal bands, mortgage, rent and current costs",()=>{
 const p=ready({start:2026,move:0,sellAU:0,fiRoute:2,base:96000,bonus:0,other:0,ksEmp:4,
  rentIn:100,holdingCost:3600,loan:120000,rate:4,pay:800,freq:12,nzLife:1000,gift:0,
  stock:0,cash:0,return:0,dividendYield:0});
 const months=ibkrMonths(2026,{id:"C"},p);
 for(const i of [0,3,11]){
  const policy=taxPolicy({...p,start:2025},i);
  const cash=(96000-policy.nzIncome(96000)-policy.acc(96000)-3840)/12+390-300-800-1000;
  assert.ok(Math.abs(plannedInvestment(months[i])-cash)<1e-7);
 }
});
test("annual targets retain 52, 26 or 12 payments, and stop at sale or payoff",()=>{
 for(const [freq,pay] of [[52,1150],[26,2300],[12,4900]]){
  for(const [loan,sellNZ] of [[0,12],[850,12],[24000,12],[500000,4],[500000,0],[500000,12]]){
   const p=ready({start:2026,fiWorkYears:1,fiYears:1,fiRoute:1,loan,home:600000,bonus:36000,
    pay,freq,rate:0,other:108000,sellNZ},simple);
   const original=simulateRetirement(p),route={id:"B",months:original.fullMonths};
   for(const year of [2026,2027]){
    const months=ibkrMonths(year,route,p);
    const due=Math.min(loan,Math.floor((year===2026?12:sellNZ)*freq/12)*pay);
    assert.equal(months.reduce((sum,m)=>sum+m.mortgage,0),due);
    assert.ok(months.every(m=>m.extra===0));
    if(year===2027)assert.ok(months.slice(sellNZ).every(m=>m.mortgage===0));
    const result=investmentYear(year,route,p,null,year+"-01-01");
    assert.equal(result.target,108000-due);
   }
   assert.deepEqual(original,simulateRetirement(p));
  }
 }
});
const ready=(patch,base=fictional)=>{
 const p=calculationReadiness({...base,...patch},{retirement:true});
 assert.equal(p.ready,true,p.missing.join(","));
 return Object.freeze(p.parameters);
};
const close=(got,want,label)=>{
 assert.ok(Number.isFinite(got)&&Number.isFinite(want),label+": nonfinite");
 assert.ok(Math.abs(got-want)<=Math.max(.00001,Math.abs(want)*2e-10),label+": "+got+" vs "+want);
};
const nonnegative=["stock","housingCash","ks","au","home","debt","short","superTax","div296","ncc","nccRemaining","ccCarryRemaining","withdrawal","kiwiPension","superPension","auPension","auAccumulation","auLockedNZ"];
function checkLedger(p,r,workYears=Infinity){
 const timeline=r.fullAnnual?r.fullAnnual:r.annual;
 const rows=r.fullAnnual?simulate({...p,years:p.fiWorkYears+p.fiYears,fiYear:p.start+p.fiWorkYears+1},{id:"E",name:"test",au:true,sale:"sellAU"}).months:r.months;
 assert.equal(rows.length,(timeline.length-1)*12);
 if(r.fullAnnual){assert.deepEqual(r.fullMonths,rows);assert.deepEqual(r.months,rows.slice(workYears*12));}
 let liquidLedger=p.stock+p.cash,investmentTax=0;
 const age0=p.currentAge;
 const stop=workYears*12;
 for(const [i,m] of rows.entries()){
  const label=r.id+" month "+(i+1);
  for(const [k,v] of Object.entries(m))if(typeof v==="number")assert.ok(Number.isFinite(v),label+" "+k);
  for(const k of nonnegative)assert.ok(m[k]>=-1e-7,label+" "+k+" "+m[k]);
  close(m.total,m.stock+m.housingCash+m.ks+m.au+m.home+m.china-m.debt-m.short,label+" net worth");
  const age=age0+Math.floor((i+1)/12);
  const accessible=age>=65?m.ks+m.au:age>=60&&(i+1)>=stop?m.au-m.auLockedNZ:0;
  close(m.liquid,m.stock+m.housingCash-m.short+accessible,label+" liquid");
  close(m.au,m.auPension+m.auAccumulation,label+" Super split");
  assert.ok(m.auLockedNZ<=m.auAccumulation+1e-6,label+" NZ lock");
  investmentTax+=m.ibkrTax+m.nzPensionTax+m.superTax+m.div296;
  close(m.cumInvestmentTax,investmentTax,label+" investment tax");
  liquidLedger+=m.stockGrowth+m.surplus-m.purchaseEquity+m.chinaTransfer+(r.sale?.month===i?r.sale.proceeds:0);
  close(m.stock+m.housingCash-m.short,liquidLedger,label+" cash ledger");
  close(m.mortgage,m.principal+m.interest,label+" mortgage");
  if(i<stop&&r.au)assert.ok(m.withdrawal<=Math.max(0,m.ibkrTax-Math.max(0,m.preInvestmentTaxCash))+1e-6,label+" working AU tax-only shares sold");
  if(i>=stop){
   for(const k of ["gross","net","employer","employee","ncc"])close(m[k],0,label+" retired "+k);
  }
  if(age0+Math.floor(i/12)<65)assert.equal(m.kiwiPension,0,label+" KiwiSaver still locked");
  if((i+1)%12===0)close(timeline[(i+1)/12].total,m.total,label+" annual reconciliation");
 }
 if(r.purchase)assert.equal(r.purchase.loan,0,"official all-cash apartment");
}
// Distinct business expectations from the scenario inputs, in addition to
// reconciliation. These are deliberately not computed by rerunning the engine.
function judge(name,p,working,retired){
 const [a,b,c,d]=working;
 const [ra,,rc]=retired, end=r=>r.annual.at(-1);
 switch(name){
 case "all zero / no funding":
  for(const r of [...working,...retired])close(end(r).total,0,"zero case cannot create wealth");
  assert.equal(d.purchase,null);break;
 case "small balance, no income, retirement at 64":
  assert.equal(ra.firstRetirementShortfall,3);
  close(ra.months[12].kiwiPension,p.fiLife*1.02,"age-65 living cash");
  break;
 case "high income and large employer base":
  assert.ok(c.months.some(m=>m.division293>0));
  assert.ok(c.months.every(m=>m.ccUsed<=m.ccFiscalCap+1e-5));
  break;
 case "negative equity, zero mortgage payments":
  close(end(a).debt,p.loan*(1+p.rate/100/p.freq)**(p.freq*p.years),"capitalised unpaid mortgage interest");
  assert.ok(b.sale.proceeds<0&&c.sale.proceeds<0&&end(a).short>0);assert.equal(d.purchase,null);break;
 case "interest-only payment and delayed sale":
  close(end(a).debt,p.loan,"interest-only loan balance");
  assert.equal(c.sale.month,p.sellAU);break;
 case "sell before migration, jobless gap":
  assert.equal(c.sale.month,3);
  assert.ok(c.months.slice(20,32).every(m=>m.gross===0)&&c.months[32].gross>0);
  assert.equal(d.purchase.month,20);break;
 case "migrate before sale":
  assert.equal(c.sale.month,18);assert.ok(c.months.slice(0,5).every(m=>m.gross===0));
  assert.ok(c.months[17].home>0&&c.months[18].home===0);break;
 case "sell or move beyond horizon":
  for(const r of working){assert.equal(r.sale,null);assert.equal(end(r).au,0);}
  break;
 case "minus 95% equities and home decline":
  close(end(a).home,p.home*.7**p.years,"home decline");
  assert.ok(c.months.every(m=>m.withdrawal===0&&m.ibkrTax===0));break;
 case "strong returns, high dividend setting, FX variation":
  assert.ok(c.months.slice(p.move,p.move+48).every(m=>m.ibkrTax===0));
  assert.ok(c.months.slice(p.move+48).some(m=>m.ibkrTax>0));break;
 case "zero investment returns, very low salary":
  assert.ok(c.months.every(m=>m.stockGrowth===0&&m.ibkrTax===0));break;
 case "Chinese property settlement after retirement":
  close(a.annual[1].china,p.chinaAsset*.94/p.rmbfx,"China first-year decline");
  close(a.annual[3].chinaProceeds,p.chinaAsset*.94**3/p.rmbfx,"China net sale");
  assert.equal(a.months.filter(m=>m.chinaTransfer>0).length,1);break;
 case "large retirement accounts including transfer above NCC":
  assert.equal(c.months[0].kiwiToSuper,0);assert.ok(c.months[0].kiwiOverflow>0);
  assert.ok(rc.months.slice(0,72).every(m=>m.kiwiPension===0));break;
 case "age 95, annual pension minimum and depleted liquid portfolio":
  close(rc.months[0].superPension,p.ausuper*p.fx*.14/12,"age-95 minimum payout before migration");
  close(ra.months[0].superPension,p.ausuper*p.fx*.14/12,"age-95 payout while residing in NZ");break;
 case "long horizon and pension return inheritance":
  assert.equal(p.pensionReturn,p.return);assert.equal(p.superDividendYield,p.dividendYield);
  close(end(a).home,p.home*.988**p.years,"50-year home price decline");break;
 case "full supported planning horizon and falling wages relative to NZ":
  close(end(a).home,p.home,"zero nominal house growth after 100 years");
  close(end(a).home/1.02**100,p.home/1.02**100,"100-year real house value");break;
 case "family gift ends after 20 years and no recurring salary":
  for(const r of working)close(end(r).total,20*p.gift/p.rmbfx,"gift accumulation with no returns");
  assert.equal(ra.firstRetirementShortfall,0);break;
 case "lost principal in transferred NZ savings":
  assert.ok(rc.months.slice(0,60).every(m=>m.auLockedNZ>=0&&m.au>=m.auLockedNZ-1e-7));
  assert.ok(rc.months[59].auLockedNZ<p.ks);break;
 case "weekly repayments, no dividends, high currency variation":{
  let debt=p.loan;for(let i=0;i<4;i++)debt=debt*(1+p.rate/100/52)-p.pay;
  close(a.months[0].debt,debt,"four weekly repayments in first month");break;
 }
 case "high but finite asset stress":
  assert.ok(end(c).total>p.stock*(1+p.return/100)**p.years*.8);
  assert.ok(c.months.some(m=>m.superTax>0));break;
 default:assert.fail("Every mock must have an independent business judgement: "+name);
 }
}
for(const [name,patch] of scenarios)test("independent scenario — "+name,()=>{
 const p=ready(patch),working=[],retired=[];
 for(const [i,route] of routeDefs.entries()){
  const run=simulate(p,route);working.push(run);checkLedger(p,run);
  const q=Object.freeze({...p,fiRoute:i}),ret=simulateRetirement(q);
  retired.push(ret);
  assert.equal(ret.months.length,q.fiYears*12);
  assert.equal(ret.annual.length,q.fiYears+1);
  checkLedger(q,ret,q.fiWorkYears);
 }
 judge(name,p,working,retired);
});

test("closed-form cash, investment and mortgage oracles",()=>{
 let p=ready({stock:95000,return:-20,years:3},simple);
 let a=simulate(p,routeDefs[0]);
 for(let y=0;y<=3;y++)close(a.annual[y].stock,95000*.8**y,"NZ negative CV/no tax");
 assert.ok(a.months.every(m=>m.ibkrTax===0));
 p=ready({stock:73000,return:13,years:6},simple);
 let c=simulate(p,routeDefs[2]);
 for(let y=0;y<=6;y++)close(c.annual[y].stock,73000*1.13**y,"AU buy/hold without dividends or disposal");
 assert.ok(c.months.every(m=>m.ibkrTax===0&&m.withdrawal===0));
 p=ready({home:310000,loan:1550,pay:600,freq:12,years:1,stock:10000},simple);
 a=simulate(p,routeDefs[0]);
 assert.deepEqual(a.months.slice(0,4).map(m=>m.mortgage),[600,600,350,0]);
 assert.deepEqual(a.months.slice(0,4).map(m=>m.debt),[950,350,0,0]);
 close(a.annual[1].stock,8450,"mortgage cash paid once");
});

test("retirement access: KiwiSaver 65, transferred NZ component 65, AU component from 60",()=>{
 let p=ready({currentAge:64,ks:24000,stock:0,fiYears:3,fiLife:1000},simple);
 let r=simulateRetirement({...p,fiRoute:0});
 assert.ok(r.months.slice(0,12).every(m=>m.kiwiPension===0&&m.short>0));
 assert.equal(r.annual[0].liquid,0);
 close(r.annual[1].liquid,24000*(1-.05*.105/12)**12-r.annual[1].short,"KS unlocked net of PIE/arrears");
 close(r.months[12].kiwiPension,1020,"first eligible KiwiSaver withdrawal matches CPI-adjusted monthly spend");
 assert.equal(r.months[12].withdrawal,0);
 assert.ok(r.months[12].ks<r.months[11].ks);
 p=ready({currentAge:60,ks:34000,ausuper:8000,fiYears:6,fiLife:1600},simple);
 r=simulateRetirement({...p,fiRoute:2});
 close(r.months[0].kiwiToSuper,34000,"transfer whole balance");
 close(r.months[0].auLockedNZ,34000,"NZ principal locked");
 assert.ok(r.months.slice(0,60).every(m=>m.auLockedNZ>=34000-1e-6&&m.au>=m.auLockedNZ-1e-6));
 close(r.months.slice(0,60).reduce((v,m)=>v+m.superPension,0),8000*p.fx,"only Australian source paid");
 assert.equal(r.months[60].auLockedNZ,0);
 assert.ok(r.months[60].superPension>0);
 const loss=simulateRetirement({...p,pensionReturn:-55,ausuper:0,fiRoute:2});
 assert.ok(loss.months.slice(0,60).every(m=>m.au>=m.auLockedNZ-1e-7&&m.superPension===0));
 assert.ok(loss.months[59].auLockedNZ<34000);
 assert.equal(loss.months[60].auLockedNZ,0);

});

test("backup input validation and local/real presentation have independent oracles",()=>{
 const p=ready({home:510000,stock:62500,fx:1.31,rmbfx:4.53,usdfx:.48,years:3});
 const state={parameters:p,baseline:null,views:viewDefaults};
 const imported=importSettings(serializeSettings(state),state);
 const restored=ready(imported.parameters);
 const a=simulate(p,routeDefs[0]);
 assert.deepEqual(simulate(restored,routeDefs[0]),a);
 for(const cur of ["NZD","AUD","RMB","USD"]){
  const fx={NZD:1,AUD:1/p.fx,RMB:p.rmbfx,USD:p.usdfx}[cur];
  for(const real of [false,true])for(const y of [0,1,3]){
   close(moneyScale(p,cur,real)(a.annual[y].total,y,10000),a.annual[y].total*fx/(real?1.02**y:1)/10000,"currency and inflation");
   const target={};renderAssetAnalytics(target,a,p,{currency:cur,real,snapshotYear:y});
   assert.doesNotMatch(target.innerHTML,/NaN|Infinity|undefined/);
  }
 }
 for(const patch of [{stock:-1},{return:101},{housegrowth:-31},{superDividendYield:31},{years:0},{fx:0}]){
   assert.throws(()=>importSettings(patch,state));
 }
});

test("Australian employment, tax residency and fiscal contribution bound checks",()=>{
 const p=ready({currentAge:41,base:140321,bonus:8937,move:0,sellAU:0,gap:0,loan:0,
 stock:217000,home:0,ks:0,ausuper:120000,dividendYield:3,years:7,nzLife:0,auLife:900,auRent:100},fictional);
 const c=simulate(p,routeDefs[2]);
 assert.ok(c.months.slice(0,48).every(m=>m.auTaxable===0&&m.ibkrTax===0));
 assert.equal(c.months[48].auTaxBasisReset,c.months[47].stock);
 assert.ok(c.months.slice(48).some(m=>m.ibkrTax>0));
 for(const [i,m] of c.months.entries()){
  const policy=taxPolicy(p,i);
  assert.ok(m.ccUsed<=m.ccFiscalCap+1e-5);
  assert.ok(m.sgUsed<=policy.sgBase+1e-5);
  assert.ok(m.ncc>=0&&m.nccRemaining>=0);
  assert.ok(m.employer>=0&&m.employee>=0);
 }
});

test("fixed real retirement spending and family-gift expiry use independent time bases",()=>{
 const p=ready({currentAge:40,gift:26400,fiLife:740,fiYears:22,rmbfx:4.4},simple);
 const r=simulateRetirement({...p,fiRoute:0});
 for(const [i,m] of r.months.entries()){
   close(m.gift,i<240?500:0,"gift ends after 240 months");
   close(m.life,740*1.02**Math.floor(i/12),"fixed real monthly spending");
 }
});

test("cash flow chart reconciles each signed monthly average to the household ledger across synthetic routes and FX/CPI",async()=>{
 const {cashAllocationData}=await import("./site/view.mjs");
 for(const [name,patch] of scenarios){
  const p=ready(patch),results=routeDefs.map(r=>simulate(p,r));
  for(const [currency,fx] of [["NZD",1],["AUD",1/p.fx],["RMB",p.rmbfx],["USD",p.usdfx]])for(const real of [false,true]){
   const data=cashAllocationData(results,p,{currency,real});
   for(const [i,r] of results.entries()){
    assert.equal(data[i].annual.length,p.years+1);
    assert.ok([data[i].annual[0],data[i].received[0],data[i].spent[0]].every(row=>row.every(v=>v===0)));
    for(let y=1;y<=p.years;y++){
     const rows=r.months.slice((y-1)*12,y*12),total=f=>rows.reduce((n,m)=>n+f(m)*fx/(real?(1+p.inflation/100)**m.year:1),0)/12;
     const [salary,employer,rent,other,tax,mortgage,housing,life,kiwi,superIn,stock,short]=data[i].annual[y],label=name+" "+r.id+" "+y;
     close(salary,total(m=>m.gross),label+" gross");
     close(employer,total(m=>m.employer),label+" employer");
     close(rent,total(m=>m.rent),label+" actual rental income");
     close(other,total(m=>m.net-m.gross+m.tax+m.employee+m.gift+m.dividendCash+m.kiwiPension+m.superPension),label+" other income");
     if(rows.every(m=>m.otherIncome===0&&m.gift===0&&m.dividendCash===0&&m.kiwiPension===0&&m.superPension===0))assert.equal(other,0,label+" no phantom negative-zero income after AU migration");
     close(tax+kiwi+superIn,-total(m=>m.tax+m.ibkrTax+m.employee+m.employer+m.ncc),label+" contributions and tax counted once");
     close(kiwi+superIn,-total(m=>m.superIn),label+" actual fresh retirement-account deposits");
     close(mortgage,-total(m=>m.mortgage+m.extra),label+" mortgage exactly once");
     close(housing,-total(m=>m.propertyCost+m.ownRent),label+" housing costs");
     close(life,-total(m=>m.life+m.cashSpecial),label+" living and cash-funded one-off");
     close(stock,-total(m=>m.dca),label+" actual stock net flow");
     close(short,total(m=>m.cashShort),label+" unfunded or repaid cash balance");
     close(data[i].annual[y].reduce((a,b)=>a+b,0),0,label+" income equals allocated cash");
     const inFlow=data[i].received[y],outFlow=data[i].spent[y];
     assert.ok([...inFlow,...outFlow].every(v=>v>=0&&Number.isFinite(v)));
     close(inFlow.reduce((a,b)=>a+b,0),outFlow.reduce((a,b)=>a+b,0),label+" incoming plus unfunded equals expense and deposits");
     // Independent gross-side references ensure netting does not hide an investment
     // withdrawal, tax refund or previous gap repayment in a mixed year.
     const amounts=[m=>m.gross,m=>m.employer,m=>m.rent,m=>m.otherIncome+m.gift+m.dividendCash+m.kiwiPension+m.superPension,
       m=>-(m.tax+m.ibkrTax+m.employee+m.employer+m.ncc-m.kiwiIn-m.auIn),m=>-m.mortgage-m.extra,
       m=>-m.propertyCost-m.ownRent,m=>-m.life-m.cashSpecial,m=>-m.kiwiIn,m=>-m.auIn,m=>-m.dca,m=>m.cashShort];
     amounts.forEach((amount,j)=>{
       close(inFlow[j],total(m=>Math.max(0,amount(m))),label+" gross source "+j);
       close(outFlow[j],total(m=>Math.max(0,-amount(m))),label+" gross use "+j);
       close(inFlow[j]-outFlow[j],data[i].annual[y][j],label+" signed monthly trend "+j);
     });
    }
   }
  }
 }
});

test("cash allocation uses closed-form monthly averages, keeps sale proceeds and internal retirement taxes separate",async()=>{
 const {cashAllocationData}=await import("./site/view.mjs");
 const p=ready({home:310000,loan:1550,pay:600,freq:12,years:1,stock:10000,rentIn:100,nzLife:250,ks:45000},simple);
 const results=routeDefs.map(r=>simulate(p,r));
 const values=cashAllocationData(results,p,{currency:"NZD",real:false})[0].annual[1];
 close(values[2],100*52*.9/12,"actual rent after vacancy");
 close(values[5],-1550/12,"three mortgage installments");
 close(values[7],-3000/12,"twelve payments for living");
 close(values[8],0,"existing KiwiSaver balance not fresh contribution");
 close(values[4],0,"existing KiwiSaver internal investment tax not household cash expense");
 close(values[10],-(100*52*.9-1550-3000)/12,"cash-funded investment");
 const transfer=ready({home:560000,loan:0,years:2,sellNZ:0,sellAU:0,move:0,nzRent:0,auRent:0,ks:40000,stock:0},simple);
 const moved=routeDefs.map(r=>simulate(transfer,r));
 const totals=cashAllocationData(moved,transfer,{currency:"NZD",real:false});
 assert.ok(moved[1].sale.proceeds>0);
 close(totals[1].annual[1][10],0,"sale invested as asset transfer, not paycheck DCA");
 assert.ok(moved[2].months.some(m=>m.kiwiToSuper>0));
 close(totals[2].annual[1][9],0,"retirement transfer isn't fresh Super contribution");
});


test("monthly cash allocation separates deposits, withdrawals and unfunded bills, including retirement",async()=>{
 const {cashAllocationData,renderCash}=await import("./site/view.mjs");
 const p=ready({years:1,fiYears:1,fiWorkYears:0,fiRoute:0,fiLife:1000,stock:3500},simple);
 const retired=simulateRetirement(p),data=cashAllocationData([retired],p,{currency:"NZD",real:false})[0];
 close(data.received[1][0],0,"retired no wages");
 close(data.received[1][10],3500/12,"retirement portfolio withdrawals");
 close(data.received[1][11],8500/12,"remaining bills unfunded");
 close(data.spent[1][7],1000,"monthly living expense");
 close(data.spent[1][10],0,"withdrawals never counted as allocation outflow");
 const zero={gross:0,employer:0,rent:0,otherIncome:0,gift:0,dividendCash:0,kiwiPension:0,superPension:0,tax:0,ibkrTax:0,employee:0,ncc:0,kiwiIn:0,auIn:0,mortgage:0,extra:0,ownRent:0,propertyCost:0,life:100,cashSpecial:0,cashShort:0};
 const mixed={id:"A",annual:[{year:0},{year:1}],months:Array.from({length:12},(_,i)=>({...zero,year:(i+1)/12,gross:i<6?300:0,dca:i<6?200:-100}))};
 const flows=cashAllocationData([mixed],p,{currency:"NZD",real:false})[0];
 close(flows.spent[1][10],100,"six monthly deposits spread across the full year");
 close(flows.received[1][10],50,"six monthly withdrawals remain visible as income source");
 close(flows.annual[1][10],-50,"signed net is available but never used for pie");
 const {cashYearBreakdown}=await import("./site/view.mjs");
 const target={cashVisuals:{}};
 const pos={...mixed,months:mixed.months.map((m,i)=>({...m,kiwiIn:20,auIn:30,kiwiPension:i===11?10:0,superPension:i===11?50:0,employee:45,ncc:5}))};
 const options={currency:"NZD",real:false,detailRoute:0};
 const breakdown=cashYearBreakdown(pos,1,p,options);
 close(breakdown.incomeTotal,1800,"salary; pension withdrawals excluded");
 close(breakdown.deposits[0].value,240,"Kiwi deposits");
 close(breakdown.deposits[1].value,300,"Super concessional net");
 close(breakdown.deposits[2].value,60,"Super NCC");
 close(breakdown.deposits[3].value,1200,"IBKR deposits");
 close(breakdown.withdrawals[0].value,10,"Kiwi withdrawals");
 close(breakdown.withdrawals[1].value,50,"Super withdrawals");
 close(breakdown.withdrawals[2].value,600,"IBKR withdrawals");
 close(breakdown.investmentTotal,1140,"net annual investment");
 renderCash(target,[pos],1,p,options);
 assert.match(target.cashVisuals.innerHTML,/年度现金流/);assert.match(target.cashVisuals.innerHTML,/月均现金流/);
 assert.match(target.cashVisuals.innerHTML,/1,140\.0/);assert.match(target.cashVisuals.innerHTML,/95\.0/);
 assert.match(target.cashVisuals.innerHTML,/投资提款（非收入）/);
 assert.match(target.cashVisuals.innerHTML,/税前工资/);

});

test("categorical chart palette separates all cash, asset, route and tax categories with 3:1 contrast in all themes",async()=>{
 const {amountScale,seriesColor}=await import("./site/chart-colors.mjs");
 const {renderCash,taxComparisonMarkup}=await import("./site/view.mjs");
 const plots=html=>[...html.matchAll(/data-scrub="([^"]+)"/g)].map(m=>JSON.parse(m[1].replaceAll("&quot;",'"')));
 const month={year:1,gross:500,employer:20,rent:100,otherIncome:10,gift:0,dividendCash:0,kiwiPension:0,superPension:0,
  tax:100,ibkrTax:10,employee:30,ncc:0,kiwiIn:20,auIn:30,mortgage:120,extra:0,ownRent:40,propertyCost:0,life:50,cashSpecial:0,cashShort:0,dca:60,
  nzPensionTax:1,superTax:2,div296:3,division293:4,fundTax:5};
 const route={id:"A",annual:[{year:0},{year:1}],months:Array.from({length:12},(_,i)=>({...month,cashShort:i<6?10:-10}))};
 const target={cashVisuals:{}},options={currency:"NZD",real:false,snapshotYear:1};
 renderCash(target,[route],1,{years:1},options);
 const [annual,monthly]=plots(target.cashVisuals.innerHTML);
 const [tax,breakdown]=plots(taxComparisonMarkup([route],{years:1},options));
 const colors=Object.fromEntries(annual.points.map(([,name],j)=>[name,annual.colors[j][0]]));
 const neutral=amountScale([0])(0);
 assert.ok(Object.keys(colors).includes("IBKR 定投"));
 assert.equal(colors["税前工资（含奖金）"],colors["房租收入"]);
 assert.notEqual(colors["税费"],colors["IBKR 定投"]);
 assert.deepEqual(annual.colors,monthly.colors);
 assert.deepEqual(annual.points.map(p=>p[1]),monthly.points.map(p=>p[1]));
 annual.points.forEach((p,i)=>close(p[2][0][1]/12,monthly.points[i][2][0][1],"annual/12"));
 assert.equal(breakdown.colors[0].length,7);
 assert.equal(new Set(breakdown.colors[0]).size,7);
 assert.equal(tax.colors[1][0],seriesColor("A"));
 const assets=["IBKR / 股票","KiwiSaver","AU Super","当地房产","中国资产","购房预留现金"].map(name=>seriesColor(name));
 assert.equal(new Set(assets).size,6);
 const routes=["A","B","C","D"].map(name=>seriesColor(name));
 assert.equal(new Set(routes).size,4);
 const categorical=[...Object.values(colors),...breakdown.colors[0],...assets,...routes,seriesColor("税费退回")];
 const themes=color=>color.match(/#[0-9a-f]{6}/gi);
 const channels=color=>color.match(/\w{2}/g).map(v=>parseInt(v,16));
 const luminance=color=>channels(color).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((n,v,i)=>n+v*[.2126,.7152,.0722][i],0);
 const contrast=(a,b)=>(Math.max(luminance(a),luminance(b))+.05)/(Math.min(luminance(a),luminance(b))+.05);
 for(const [mode,surfaces] of [["light",["#f2f5e6","#f6f8ed","#ffffff"]],["dark",["#102117","#13231a","#151c27","#1c222b","#131923"]]]){
  const themed=value=>themes(value).at(mode==="light"?0:-1);
  for(const sign of [-1,1]){
   const amounts=Array.from({length:101},(_,i)=>sign*(i+1));
   const shades=amounts.map(amountScale(amounts)).map(themed);
   assert.ok(shades.every((c,i)=>!i||luminance(c)<luminance(shades[i-1])),mode+" darker for larger amounts");
   assert.ok(contrast(shades[0],shades.at(-1))>=3,mode+" small vs large");
   for(const color of [...shades,...[...categorical,neutral].map(themed)]){
    for(const surface of surfaces)assert.ok(contrast(color,surface)>=3,[color,surface,contrast(color,surface)].join(" "));
   }
  }
 }
});

test("annual and monthly-average cash breakdown reconciles transfers, taxes and net investments across routes and currencies",async()=>{
 const {cashYearBreakdown}=await import("./site/view.mjs");
 const p=ready({years:12,move:6,sellAU:6,sellNZ:6},fictional);
 for(const route of routeDefs){
  const r=simulate(p,route);
  for(const real of [false,true])for(const [currency,factor] of [["NZD",1],["AUD",1/p.fx],["USD",p.usdfx],["RMB",p.rmbfx]])for(let y=0;y<=p.years;y++){
   const rows=y?r.months.slice((y-1)*12,y*12):[];
   const total=fn=>rows.reduce((sum,m)=>sum+fn(m)*factor/(real?(1+(p.inflation??2)/100)**m.year:1),0);
   const d=cashYearBreakdown(r,y,p,{currency,real});
   close(d.investmentTotal,total(m=>m.dca+m.kiwiIn-m.kiwiPension+m.auIn-m.superPension),"net investment");
   close(d.deposits[2].value,total(m=>m.ncc??0),"actual NCC");
   close(d.difference-d.investmentTotal+d.unfunded-d.repaid,0,"household cash reconciliation");
   close(d.incomeTotal-d.expenseTotal,d.difference,"income minus expense");
  }
 }
});

test("Sankey flow widths conserve cash and labels are separated in zero, mixed and extreme cases",async()=>{
 const {cashFlowLayout}=await import("./site/view.mjs");
 const row=(label,value)=>({label,value,color:"#333"});
 for(const [income,expenses,deposits,withdrawals,unfunded,repaid] of [
  [[10,20,30],[20,10],[30],[],0,0],
  [[0,0,0],[0,0],[0,0],[],0,0],
  [[10000000000,1,0],[1,2],[9999999998],[],0,0],
  [[50,0],[100],[0],[30],20,0],
  [[100],[30],[50,0],[],0,20],
  [[50],[25],[0],[],0,0]
 ]){
  const map=(xs,prefix)=>xs.map((v,i)=>row(prefix+i,v));
  const layout=cashFlowLayout({income:map(income,"income"),expenses:map(expenses,"cost"),deposits:map(deposits,"investment"),withdrawals:map(withdrawals,"draw"),unfunded,repaid});
  const {left,right,height,band}=layout;
  for(const side of [left,right]){
   close(side.reduce((n,r)=>n+r.h,0),band,"ribbon widths conserved");
   for(const [i,node] of side.entries()){
    assert.ok(Number.isFinite(node.y)&&node.y-node.h/2>=0&&node.y+node.h/2<=height);
    if(i)assert.ok(node.y-side[i-1].y>=28,"node labels have enough separation");
    if(node.width>0)close(node.h/node.width,band/layout.amount,"shared scale");
   }
  }
  assert.ok(left.length>0&&right.length>0);
  if(income[0]===50&&expenses[0]===25)assert.ok(right.some(r=>r.label==="未对账差额"));
 }
});
