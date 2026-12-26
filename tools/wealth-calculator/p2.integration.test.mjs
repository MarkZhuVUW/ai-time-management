import {test} from "node:test";
import assert from "node:assert/strict";
import {simple,fictional} from "./financial.mock.mjs";
import {simulate,simulateRetirement,routeDefs} from "./site/model.mjs";
import {calculationReadiness} from "./site/parameters.mjs";
import {moneyScale,taxComparisonData} from "./site/view.mjs";

const approx=(v,e,label,t=1e-7)=>assert.ok(Number.isFinite(v)&&Math.abs(v-e)<=Math.max(t,Math.abs(e)*1e-9),label+" "+v+" != "+e);
const ready=patch=>{
 const r=calculationReadiness({...simple,...patch},{retirement:true});
 assert.equal(r.ready,true,r.missing.join(","));return r.parameters;
};

// All profiles are invented. Closed-form budget arithmetic, not a second run of
// the same algorithm, is the oracle. Check every month, every route and display.
for(const entered of [null,-5,-2,0,.1,2,5,10,20])test("CPI independent budget ledger "+entered,()=>{
 const inflation=entered??2,p=ready({stock:310000,nzLife:640,auLife:810,fx:1.18,
   inflation:entered,years:4,fiWorkYears:2,fiYears:3,fiLife:570,
   return:0,pensionReturn:0,dividendYield:0});
 for(const [i,route] of routeDefs.entries()){
  const working=simulate(p,route),retired=simulateRetirement({...p,fiRoute:i});
  const isAu=i>=2;let accumulated=0;
  for(const [m,row] of working.months.entries()){
   const year=Math.floor(m/12),expense=isAu?810*1.18*(1+(inflation+.5)/100)**year:640*(1+inflation/100)**year;
   accumulated+=expense;
   approx(row.life,expense,route.id+" work life "+m);
   approx(row.total,310000-accumulated,route.id+" work asset "+m);
   for(const [currency,factor] of [["NZD",1],["AUD",1/1.18],["RMB",p.rmbfx],["USD",p.usdfx]]){
    approx(moneyScale(p,currency,true)(row.total,row.year),row.total*factor/(1+inflation/100)**row.year,route.id+" real "+currency);
   }
  }
  accumulated=0;
  const all=[...simulate({...p,years:2},route).months,...retired.months];
  for(const [m,row] of all.entries()){
   const y=Math.floor(m/12),expense=m<24?(isAu?810*1.18*(1+(inflation+.5)/100)**y:640*(1+inflation/100)**y):570*(1+inflation/100)**y;
   accumulated+=expense;
   approx(row.life,expense,route.id+" FI expense "+m);
   approx(row.total,310000-accumulated,route.id+" FI continuous wealth "+m);
   approx(row.cumInvestmentTax,0,route.id+" zero gains tax");
  }
 }
});

for(const cpi of [-5,0,5,20])test("CPI indexed AU pension cap "+cpi,()=>{
 const p=ready({ausuper:2900000,stock:0,fx:1,currentAge:58,fiRoute:2,fiWorkYears:2,fiYears:1,
  pensionReturn:0,return:0,dividendYield:0,superDividendYield:0,inflation:cpi,fiLife:0});
 const s=simulateRetirement(p),row=s.months[0];
 // This fixture starts in January 2028 (FY 2027–28), one fiscal year
 // after the published July 2026 cap; not two years from its plan origin.
 assert.equal(p.start,2025);
 const cap=Math.min(2900000,Math.floor(21*(1+Math.max(0,cpi)/100))*100000);
 // January start is six months before financial year end, 4% annual minimum in model.
 approx(row.superPension,cap*.04/12,"minimum pension");
 approx(row.auPension,cap-cap*.04/12,"pension balance");
 approx(row.auAccumulation,2900000-cap,"accumulation");
 approx(row.total,2900000,"asset transfer and draw are not investment profit");
 approx(row.cumGrossReturn,0,"no investment return");
});

// Independent ledger of tax funding and gross returns for stocks and KiwiSaver.
for(const profile of [
 {name:"positive return and dividends",stock:18000,ks:23000,rate:6,dy:2,pension:4,cpi:5},
 {name:"loss and dividends",stock:11000,ks:14000,rate:-8,dy:1,pension:-3,cpi:-2},
 {name:"zero return no dividend",stock:9000,ks:0,rate:0,dy:0,pension:0,cpi:0},
])test("investment return denominator "+profile.name,()=>{
 const {stock,ks,rate,dy,pension,cpi}=profile;
 const p=ready({stock,ks,return:rate,dividendYield:dy,pensionReturn:pension,inflation:cpi,years:3});
 const r=simulate(p,routeDefs[0]);let sb=stock,kb=ks,gross=0,tax=0,realGross=0,realTax=0;
 for(const [i,row] of r.months.entries()){
  const sg=sb*((1+rate/100)**(1/12)-1),kg=kb*((1+pension/100)**(1/12)-1);
  const st=sb*dy/100/12*.105,kt=kb*.05/12*.105;
  sb+=sg-st;kb+=kg-kt;gross+=sg+kg;tax+=st+kt;
  realGross+=(sg+kg)/(1+cpi/100)**((i+1)/12);realTax+=(st+kt)/(1+cpi/100)**((i+1)/12);
  approx(row.stock,sb,"stock balance");approx(row.ks,kb,"Kiwi balance");
  approx(row.cumGrossReturn,gross,"gross investment return");
  approx(row.cumInvestmentTax,tax,"actual investment taxes");
 }
 const nominal=taxComparisonData([r],p,{currency:"NZD",real:false,snapshotYear:3})[0].investment[3]*10000;
 const real=taxComparisonData([r],p,{currency:"NZD",real:true,snapshotYear:3})[0].investment[3]*10000;
 approx(nominal,tax,"nominal tax");approx(real,realTax,"monthly real tax");
 if(gross>0)approx(tax/gross,nominal/gross,"nominal ratio");
 if(realGross>0)approx(realTax/realGross,real/realGross,"real ratio");
});

test("sale proceeds include fixed and proportional costs",()=>{
 const p=ready({home:125000,stock:0,housegrowth:0,saleFixed:4200,salePct:4,return:0,pensionReturn:0,fiWorkYears:0,fiYears:2,fiLife:0,years:2,fx:1,inflation:0});
 const held=simulateRetirement({...p,fiRoute:0}),sold=simulateRetirement({...p,fiRoute:1});
 approx(held.annual.at(-1).total,125000,"A net");
 approx(sold.annual.at(-1).total,125000*.96-4200,"B net");
});
test("sale delayed beyond year 50 and work continues for 55 years",()=>{
 const p=ready({home:140000,stock:0,housegrowth:0,return:0,pensionReturn:0,sellNZ:600,sellAU:601,move:601,fiWorkYears:55,fiYears:2,fiLife:500,years:60,inflation:0,fx:1});
 const r=simulateRetirement({...p,fiRoute:1});
 assert.equal(r.workYears,55);assert.equal(r.retirementYears,2);
 approx(r.fullAnnual[50].total,140000,"50-year home remains");
});
for(const cpi of [-5,0,5,20])test("CGT CPI index after actual 48-month AU residency change "+cpi,()=>{
 const p=ready({start:2025,stock:100000,return:12,pensionReturn:0,fiRoute:2,fiWorkYears:5,fiYears:1,fiLife:500,fx:1,inflation:cpi});
 const s=simulateRetirement(p),m=s.months[0],value=100000*1.12**(61/12);
 const rebased=100000*1.12**4,indexed=rebased*(1+Math.max(0,cpi)/100)**(13/12);
 const taxFraction=.30*Math.max(0,1-indexed/value),budget=500*(1+cpi/100)**5;
 const sale=budget/(1-taxFraction);
 approx(s.fullAnnual[4].stock,rebased,"value before tax residence rebase");
 approx(m.life,budget,"indexed retirement spending");
 approx(m.withdrawal,sale,"CGT-inclusive sale",1e-5);
 approx(m.ibkrTax,sale-budget,"actual indexed CGT",1e-5);
 approx(m.stock,value-sale,"remaining stock",1e-5);
});
test("AU accumulation/pension gross return excludes payouts and dividends are not double counted",()=>{
 const p=ready({stock:100000,ausuper:50000,return:12,pensionReturn:12,dividendYield:2.4,superDividendYield:2.4,fx:1,inflation:20,years:1,currentAge:60});
 const r=simulate(p,routeDefs[2]),g=1.12**(1/12),fundTax=.024*.15/12;
 let stock=100000,superBalance=50000,basis=50000,gross=0,tax=0,realGross=0,realTax=0;
 for(const [i,row] of r.months.entries()){
  const gain=(stock+superBalance)*(g-1);
  // Independent cost-pool recurrence: dividends add cost, then the
  // minimum gross sale pays the dividend tax and its own realized CGT.
  const grown=superBalance*g, nextBasis=basis+superBalance*.024/12;
  const ratio=Math.max(0,(grown-nextBasis)/grown);
  const charge=superBalance*fundTax/(1-.10*ratio);
  gross+=gain;tax+=charge;realGross+=gain/1.2**((i+1)/12);realTax+=charge/1.2**((i+1)/12);
  stock*=g;superBalance=grown-charge;basis=nextBasis*(superBalance/grown);
  approx(row.superTaxSale,charge,"fund sale incl CGT");approx(row.au,superBalance,"fund balance");
  approx(row.cumGrossReturn,gross,"gross");approx(row.cumInvestmentTax,tax,"tax");
 }
 const data=taxComparisonData([r],p,{currency:"NZD",real:false,snapshotYear:1})[0];
 approx(data.investment[1]*10000,tax,"nominal investment tax",1e-5);
 const realData=taxComparisonData([r],p,{currency:"NZD",real:true,snapshotYear:1})[0];
 approx(realData.investment[1]*10000,realTax,"real investment tax",1e-5);
 assert.ok(gross>0&&realGross>0);
 const retired=simulateRetirement({...p,fiRoute:2,fiWorkYears:0,fiYears:1,fiLife:0}).months[0];
 approx(retired.cumGrossReturn,150000*(g-1),"no double count of draw or dividends");
 approx(retired.superPension,50000*.04/12,"minimum pension draw");
 approx(retired.ibkrTax+retired.div296+retired.superTax,0,"tax-free pension earnings in this scenario");
});

test("independent low-income wage/Super arithmetic",()=>{
 const p=ready({start:2025,base:12000,bonus:0,auuplift:0,ksEmp:0,ksEmployer:0,fx:1,
  fiWorkYears:1,fiYears:2,fiLife:0,return:0,pensionReturn:0,inflation:0});
 const nz=12000*(1-.105-(.0167*3+.0175*9)/12);
 approx(simulateRetirement({...p,fiRoute:1}).annual.at(-1).total,nz,"NZ low-income wages",.001);
 approx(simulateRetirement({...p,fiRoute:2}).annual.at(-1).total,12000*1.102,"AU wages plus net SG",.001);
});
test("house and stock agree at equal tax-free 1% return on a small portfolio",()=>{
 const p=ready({home:20000,stock:0,saleFixed:0,salePct:0,return:1,pensionReturn:0,housegrowth:1,
  fiWorkYears:0,fiYears:50,fiLife:0,fx:1,inflation:0});
 const future=20000*1.01**50;
 approx(simulateRetirement({...p,fiRoute:0}).annual.at(-1).total,future,"held property");
 approx(simulateRetirement({...p,fiRoute:1}).annual.at(-1).total,future,"sold and invested");
});
test("opening retirement deficit remains in the actual asset ledger",()=>{
 const p=ready({stock:0,auLife:100,fx:1,fiWorkYears:1,fiYears:1,fiLife:200,inflation:0,return:0,pensionReturn:0});
 const r=simulateRetirement({...p,fiRoute:2});
 approx(r.annual[0].short,1200,"opening deficit");
 approx(r.annual.at(-1).short,3600,"opening plus retirement spending");
});
test("four retirement routes do not mutate shared inputs; long horizons preserve prior year results",()=>{
 const p={...fictional,fiWorkYears:2,fiYears:4,return:2,pensionReturn:2,inflation:3},before=structuredClone(p);
 for(const [i] of routeDefs.entries()){
  const short=simulateRetirement({...p,fiRoute:i}),long=simulateRetirement({...p,fiRoute:i,fiYears:48});
  assert.deepEqual(short.annual,long.annual.slice(0,5));
  assert.deepEqual(short.months,long.months.slice(0,48));
  assert.equal(long.fullAnnual.length,51);
 }
 assert.deepEqual(p,before);
});
test("empty home and zero flows remain zero in all retirement routes",()=>{
 const p=ready({fiWorkYears:0,fiYears:1,fiLife:0});
 for(const [i] of routeDefs.entries()){
  const r=simulateRetirement({...p,fiRoute:i});
  assert.ok(r.annual.every(x=>x.total===0&&x.short===0));
 }
});
test("tax denominator contains pre-tax returns, not asset sales or contributions",()=>{
 const p={...simple,stock:20000,home:100000,housegrowth:10,return:10,fiWorkYears:0,fiYears:1,fiRoute:0,fiLife:0};
 const r=simulateRetirement(p);
 approx(r.annual[1].cumGrossReturn,2000,"gross return",.0001);
 approx(r.annual[1].total,132000,"net worth",.0001);
});

test("mixed route funding gaps remain exact despite removing the aggregate banner",()=>{
 const p=ready({stock:12000,auLife:1000,nzLife:0,fx:1,years:1,fiYears:1});
 for(const [i,route] of routeDefs.entries()){
  const row=simulate(p,route).annual.at(-1);
  approx(row.stock,12000,"stock remains invested");
  approx(row.short,i<2?0:12000,"route specific gap");
  approx(row.total,i<2?12000:0,"route net worth");
 }
});

// Fictional salary of 80,000. Independent 2025 tax arithmetic: 16% on
// 26,800, 30% on 35,000, 2% Medicare; the next dollar faces 32%.
// A 50% CGT discount gives a 16% effective marginal rate on the gain share.
for(const life of [5100,5301,5500])test("AU work tax funding only, monthly living "+life,()=>{
 const p={...simple,start:2025,stock:100000,base:80000,auuplift:0,auSacrifice:0,auNcc:0,auTemporary:0,
  fx:1,return:12,dividendYield:2,years:1,pensionReturn:0,superDividendYield:0,auLife:life};
 const net=(80000-26800*.16-35000*.30-80000*.02)/12;
 const available=net-life,dividend=100000*.02/12,dividendTax=dividend*.32,grown=100000*1.12**(1/12);
 const gainRatio=(grown-100000-dividend)/grown;
 const sale=Math.max(0,(dividendTax-Math.max(0,available))/(1-.16*gainRatio));
 for(const route of routeDefs.slice(2)){
  const m=simulate(p,route).months[0];
  approx(m.net,net,"after wage tax");
  approx(m.preInvestmentTaxCash,available,"living costs before investment");
  approx(m.withdrawal,sale,"tax-only sale grossed up");
  approx(m.ibkrTax,dividendTax+sale*gainRatio*.16,"dividend and sale CGT");
  approx(m.short,Math.max(0,-available),"only unfunded non-tax costs remain");
  const invested=Math.max(0,available-m.ibkrTax);
  approx(m.stock,grown+invested-sale,"stock after funding");
  approx(m.dca,invested-sale,"net portfolio flow");
 }
});

test("AU temporary exemption, taxable rebase and long-run tax-only disposals",()=>{
 const p=ready({start:2025,stock:4000000,base:85000,auuplift:0,fx:1,return:9,dividendYield:3,
  pensionReturn:0,superDividendYield:0,years:50,auLife:500,basegrowth:0});
 for(const route of routeDefs.slice(2)){
  const r=simulate(p,route);
  assert.ok(r.months.slice(0,48).every(m=>m.ibkrTax===0&&m.withdrawal===0));
  assert.ok(r.months[48].auTaxBasisReset>0);
  assert.ok(r.months.slice(48).some(m=>m.withdrawal>0&&m.ibkrTax>0));
  for(const m of r.months){
   const due=Math.max(0,m.ibkrTax-Math.max(0,m.preInvestmentTaxCash));
   approx(m.withdrawal,due,"fund tax from stock only if necessary",1e-5);
   approx(m.short,0,"available stock prevents tax-only deficit",1e-5);
  }
 }
});

test("loss-making Super sells only the dividend tax; no CGT on a loss",()=>{
 const p=ready({ausuper:100000,stock:0,fx:1,pensionReturn:-10,superDividendYield:4,
  return:0,years:1,fiLife:0});
 const r=simulate(p,routeDefs[2]),factor=.9**(1/12);
 let balance=100000;
 for(const row of r.months){
  const due=balance*.04/12*.15;
  approx(row.superTaxSale,due,"fund pays dividend tax itself");
  approx(row.superTax,due,"no realized gain");
  balance=balance*factor-due;
  approx(row.au,balance,"fund balance after tax-only sale");
  approx(row.short,0,"household untouched");
 }
});

for(const work of [0,2,5])test("FI tax chart independent continuous monthly ledger, work years "+work,()=>{
 const p=ready({stock:20000,return:4,dividendYield:4,pensionReturn:0,fiRoute:0,fx:1,
   inflation:5,fiWorkYears:work,fiYears:3,fiLife:0,years:1});
 const r=simulateRetirement(p),horizon=work+3;
 assert.equal(r.fullMonths.length,horizon*12);assert.equal(r.fullAnnual.length,horizon+1);
 assert.deepEqual(r.months,r.fullMonths.slice(work*12));
 let stock=20000,nominal=0,real=0;const nom=[0],re=[0];
 for(let m=1;m<=horizon*12;m++){
  const tax=stock*.04/12*.105;
  stock=stock*1.04**(1/12)-tax;
  nominal+=tax;real+=tax/1.05**(m/12);
  if(m%12===0){nom.push(nominal);re.push(real);}
 }
 const data={...r,annual:r.fullAnnual,months:r.fullMonths};
 for(const currency of ["NZD","AUD","USD","RMB"]){
  const multiplier={NZD:1,AUD:1,USD:p.usdfx,RMB:p.rmbfx}[currency];
  for(const useReal of [false,true])for(const year of [0,work,horizon]){
   const tax=taxComparisonData([data],p,{currency,real:useReal,snapshotYear:year})[0],expected=useReal?re:nom;
   assert.equal(tax.investment.length,horizon+1);
   for(const [i,v] of tax.investment.entries())approx(v,expected[i]*multiplier/10000,"FI annual tax");
   approx(tax.totals[1],expected[year]*multiplier/10000,"FI selected breakdown");
   approx(tax.totals[0],0,"zero wages");
  }
 }
});
