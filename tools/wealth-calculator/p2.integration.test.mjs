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
 const cap=Math.min(2900000,Math.floor(2100000*(1+Math.max(0,cpi)/100)**2/100000)*100000);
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
 let stock=100000,superBalance=50000,gross=0,tax=0,realGross=0,realTax=0;
 for(const [i,row] of r.months.entries()){
  const gain=(stock+superBalance)*(g-1),charge=superBalance*fundTax;
  gross+=gain;tax+=charge;realGross+=gain/1.2**((i+1)/12);realTax+=charge/1.2**((i+1)/12);
  stock*=g;superBalance*=g-fundTax;
  approx(row.cumGrossReturn,gross,"gross");approx(row.cumInvestmentTax,tax,"tax");
 }
 approx(gross,17990.002436,"nominal gross",1e-5);approx(tax,189.381383,"nominal tax",1e-5);
 approx(realGross,16293.107572,"real gross",1e-5);approx(realTax,171.524268,"real tax",1e-5);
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
