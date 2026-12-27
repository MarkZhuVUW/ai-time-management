import {testParameters as defaults} from "./test-fixtures.mjs";
import { stampDuty, taxPolicy } from "./site/tax.mjs";
import assert from "node:assert/strict";
import test from "node:test";
import { routeDefs, simulate as simulateModel, auGross, growth, createDivision293Tracker } from "./site/model.mjs";
import {
  defaults as blankDefaults, calculationReadiness, automaticParameters, groups,
  importSettings,
  loadSettings,
  mergeParameters,
  storeSettings,
  serializeSettings, normalizeViews, viewDefaults, storageKey,
  validValue,
} from "./site/parameters.mjs";
import { checkpoints, monthlyCsv } from "./site/view.mjs";

test("automatic housing, citizenship and tax values never become required inputs",()=>{
 const editable=groups.flatMap(g=>g[2].map(([key])=>key));
 assert.ok(Object.keys(automaticParameters).every(k=>!editable.includes(k)));
 const legacy={...defaults};
 for(const key of Object.keys(automaticParameters))delete legacy[key];
 const ready=calculationReadiness(legacy);
 assert.equal(ready.ready,true);
 assert.deepEqual(Object.fromEntries(Object.keys(automaticParameters).map(k=>[k,ready.parameters[k]])),automaticParameters);
 for(const key of ["stock","base","move","nzLife","gap"]){
  assert.ok(calculationReadiness({...legacy,[key]:null}).missing.includes(key));
 }
});

test("old mortgage, price, disabled taxes and citizenship overrides migrate in current and baseline backups",()=>{
 const legacy={...defaults,aptPrice:1,aptDeposit:20,aptRate:99,aptWait:60,aptOC:0,
  aptDutyOverride:0,investmentTax:0,officialTax:0,auCap:0,auCitizenshipMonths:1200,
  fxAnchor:{currency:"NZD",values:{aptPrice:1,aptOC:0,auCap:0,base:120000}}};
 const state={parameters:defaults,baseline:null,views:viewDefaults,baselineViews:null};
 const migrated=importSettings({kind:"wealth-calculator-backup",version:2,parameters:legacy,baseline:legacy,views:viewDefaults,baselineViews:viewDefaults},state);
 for(const p of [migrated.parameters,migrated.baseline]){
  for(const [k,v] of Object.entries(automaticParameters))assert.equal(p[k],v,k);
  assert.deepEqual(p.fxAnchor.values,{base:120000});
 }
 assert.deepEqual(importSettings(serializeSettings(migrated),state),migrated);
});

test("fixed apartment estimates stay in AUD when FX or the input home currency changes",async()=>{
 const {applyFxQuote,anchorParameters}=await import("./site/parameters.mjs");
 const original=mergeParameters({...defaults,aptPrice:999999,home:1400000},blankDefaults);
 const quote={fx:1.25,rmbfx:4,usdfx:.5,date:"2026-12-01",fetchedAt:1};
 for(const base of ["NZD","AUD","RMB","USD"]){
  const next=applyFxQuote(anchorParameters(original,base),base,quote);
  for(const [k,v] of Object.entries(automaticParameters))assert.equal(next[k],v,k);
  assert.ok(Object.keys(automaticParameters).every(k=>!(k in next.fxAnchor.values)));
  const result=simulateModel(calculationReadiness(next).parameters,routeDefs[3]);
  assert.equal(result.purchase.price,390000*quote.fx);
 }
});

test("D buys outright with sufficient earmarked sale proceeds and never liquidates equities",()=>{
 for(const [move,sellAU] of [[0,0],[4,9],[9,4]]){
  const p=calculationReadiness({...defaults,years:2,move,sellAU,stock:1000000,home:1400000,aptDeposit:10,aptWait:80}).parameters;
  const d=simulateModel(p,routeDefs[3]),buy=d.months[Math.max(move,sellAU)];
  assert.equal(d.purchase.month,Math.max(move,sellAU));
  assert.equal(d.purchase.loan,0);assert.equal(buy.purchaseEquity,390000*p.fx);
  assert.equal(buy.special,(stampDuty(390000)+2500)*p.fx+(move===sellAU?p.relocate*p.fx:0));
  for(const [month,row] of d.months.entries()){
   if(month<d.purchase.month)continue;
   assert.equal(row.debt,0);assert.equal(row.mortgage,0);assert.equal(row.interest,0);assert.equal(row.ownRent,0);
   assert.ok(Math.abs(row.propertyCost-5000*p.fx*(1+growth.holding/100)**Math.floor(month/12)/12)<1e-7);
   assert.ok(Math.abs(row.total-(row.stock+row.housingCash+row.ks+row.au+row.home+row.china-row.short))<1e-6);
  }
 }
 const poor=calculationReadiness({...defaults,years:1,stock:0,cash:0,home:0,loan:0,move:0,sellAU:0,base:0,bonus:0}).parameters;
 const unfunded=simulateModel(poor,routeDefs[3]);
 assert.equal(unfunded.purchase,null);assert.ok(unfunded.purchaseFundingGap>390000*poor.fx);
 assert.equal(unfunded.months[0].withdrawal,0);assert.equal(unfunded.months[0].purchaseEquity,0);
 const delayed=simulateModel({...poor,move:12},routeDefs[3]);assert.equal(delayed.purchase,null);
});

test("automatic tax cannot be disabled by saved manual settings and follows published fiscal changes",()=>{
 const p=calculationReadiness({...defaults,move:0,sellAU:0,years:8,stock:1000000,ausuper:0,
  investmentTax:0,officialTax:0,auMedicare:0,auContribTax:0,auTaxIndex:25,auCitizenshipMonths:null}).parameters;
 const before=taxPolicy({...p,start:2025},5),after=taxPolicy({...p,start:2025},6);
 assert.equal(before.auOrdinaryIncome(45000),4288);assert.equal(after.auOrdinaryIncome(45000),4020);
 assert.equal(after.contribRate,15);assert.equal(after.cap,32500);
 assert.equal(after.auIncome(200000)-after.auOrdinaryIncome(200000),7000);
 const nz=simulateModel(p,routeDefs[0]);assert.ok(nz.months.some(x=>x.ibkrTax>0));
 for(const r of routeDefs.slice(2)){
  const au=simulateModel(p,r);
  assert.ok(au.months.slice(0,48).every(x=>x.auTaxable===0&&x.ibkrTax===0));
  assert.equal(au.months[48].auTaxBasisReset,au.months[47].stock);
  assert.ok(au.months.slice(48).some(x=>x.ibkrTax>0));
  assert.ok(au.months.some(x=>x.fundTax>0&&x.superTax>0));
 }
});

test("cash flows and annual asset charts cover every route and horizon with finite values",async()=>{
 const {renderCash,renderAssetAnalytics}=await import("./site/view.mjs");
 for(const years of [1,6,30]){
  const p=calculationReadiness({...defaults,years}).parameters,results=routeDefs.map(r=>simulateModel(p,r));
  for(const currency of ["NZD","AUD","RMB","USD"])for(const real of [false,true]){
   const e={cashVisuals:{}};
   for(const year of [1,years]){
    renderCash(e,results,year,p,{currency,real});
    assert.match(e.cashVisuals.innerHTML,/IBKR/);assert.match(e.cashVisuals.innerHTML,/净投资合计/);
    assert.equal((e.cashVisuals.innerHTML.match(/<svg /g)??[]).length,2);
    assert.match(e.cashVisuals.innerHTML,/data-axis="flow"/);assert.match(e.cashVisuals.innerHTML,/月均现金流/);
    assert.ok(!/NaN|Infinity|undefined/.test(e.cashVisuals.innerHTML));
   }
   for(const r of results){
    const charts={};renderAssetAnalytics(charts,r,p,{currency,real});
    assert.equal((charts.innerHTML.match(/<svg /g)??[]).length,4);
    assert.doesNotMatch(charts.innerHTML,/退休金账户余额|负债及未融资缺口|房产、房贷及资金缺口/);
    for(const title of ["所选年份资产配置","年度正资产构成","净资产与可动用金融资产","累计投资税及税后 Super 供款"])assert.ok(charts.innerHTML.includes("<h3>"+title+"</h3>"));
    const curve=charts.innerHTML.match(/<polyline[^>]* points="([^"]+)"/)?.[1];
    assert.equal(curve?.split(" ").length,years+1);
    assert.match(charts.innerHTML,/KiwiSaver.*AU Super/);
    assert.ok(!/NaN|Infinity|undefined/.test(charts.innerHTML));
   }
  }
 }
});

// Legacy fixtures retain their explicit stock return solely for independent engine tests.
const simulate=(p,r)=>simulateModel({auSacrifice:0,auNcc:0,auTemporary:0,...p},r,p.return===undefined?{}:{stockRate:p.return});

test("cashflows reconcile to assets and liabilities every month on every route", () => {
  const p = {...defaults, investmentTax:0, years: 30, aptDeposit: 30, return: 0};
  for (const route of routeDefs) {
    const result = simulate(p, route);
    let balance = p.stock + p.cash;
    for (const [i,row] of result.months.entries()) {
      balance += row.surplus - row.purchaseEquity;
      if (result.sale?.month === i) balance += result.sale.proceeds;
      assert.ok(Math.abs(balance - (row.stock+row.housingCash-row.short)) < 0.001);
      assert.ok(Math.abs(row.total-(row.stock+row.housingCash+row.ks+row.au+row.home-row.debt-row.short)) < 0.001);
    }
  }
});
test("payoff caps the final payment and releases unused cash for investing", () => {
  for (const frequency of [12,26,52]) {
    const p = {...defaults, investmentTax:0, loan: 1050, rate: 0, freq: frequency, pay: 500};
    const a = simulate(p,routeDefs[0]), cash = simulate({...p, loan: 0},routeDefs[0]);
    assert.equal(a.cleared,3/frequency);
    assert.equal(a.months.reduce((n,m)=>n+m.mortgage,0),1050);
    assert.equal(a.months[3].dca,cash.months[3].dca);
    assert.ok(Math.abs(a.months[12].propertyCost-((p.rates+p.insurance+p.repair)*1.035)/12)<1e-8);
  }
});
test("D sells the NZ home, rents until settlement and buys a Melbourne apartment", () => {
  const p = { ...defaults, years: 2, sellAU: 2, move: 4, aptWait: 2, aptPrice: 200000,
    aptDeposit: 50, aptRate: 0, aptFreq: 12, aptPay: 100000 / 12, aptFees: 1000, aptDutyOverride: 2000, fx: 1.2 };
  const d = simulate(p, routeDefs[3]), c = simulate(p, routeDefs[2]);
  assert.deepEqual(d.months.slice(0,2), c.months.slice(0,2));
  for(let i=2;i<6;i++){assert.equal(d.months[i].housingCash,123600);assert.equal(d.months[i].withdrawal,0);assert.equal(d.months[i].ownRent,c.months[i].ownRent);}
  const buy = d.months[6];
  assert.equal(d.sale.month, 2);
  assert.equal(d.purchase.month, 6);
  assert.equal(d.purchase.price, 240000);
  assert.equal(buy.purchaseEquity, 120000);
  assert.equal(buy.special, 3600);
  assert.equal(buy.home, 240000);
  assert.equal(buy.debt, 110000);
  assert.equal(buy.mortgage, 10000);
  assert.equal(buy.ownRent, 0);
  assert.equal(buy.rent, 0);
  assert.equal(buy.propertyCost, (p.aptOC + p.aptHolding) * p.fx / 12);
  assert.equal(d.months[17].debt, 0);
  assert.equal(d.months[18].mortgage, 0);
  const movedFirst = simulate({ ...p, sellAU: 7, aptWait: 0, aptDeposit: 100 },routeDefs[3]);
  assert.equal(movedFirst.purchase.month, 7);
  assert.equal(movedFirst.months[6].rent, 0);
  assert.equal(movedFirst.months[7].rent, 0);
  assert.equal(movedFirst.months[7].debt, 0);
  assert.equal(movedFirst.months[7].purchaseEquity, 240000);
});

test("insufficient earmarked proceeds defer the purchase without selling shares or inventing debt", () => {
  const p = { ...defaults, move: 0, sellAU: 0, aptWait: 0, aptFees: 0,
    aptDutyOverride: 0, aptOC: 0, aptHolding: 0, auRent: 0, investmentTax:0, return: 0, aptPrice: 1000000 };
  const d = simulate(p, routeDefs[3]).months[0], c = simulate(p, routeDefs[2]).months[0];
  assert.ok(d.purchaseFundingGap > 0);
  assert.equal(d.purchaseEquity,0);assert.equal(d.withdrawal,0);assert.equal(d.home,0);
  assert.ok(Math.abs(d.total - c.total) < 0.000001);
});

test("checkpoints span the whole horizon and exports retain each month's data", () => {
  assert.deepEqual(checkpoints(defaults.years), [0, 5, 10, 15, 20, 25, 30]);
  assert.deepEqual(checkpoints(50), [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50]);
  assert.deepEqual(checkpoints(13), [0, 5, 10, 13]);
  assert.deepEqual(checkpoints(1), [0, 1]);
  const results = routeDefs.map((route) =>
    simulate({ ...defaults, years: 1 }, route),
  );
  const csv = monthlyCsv(results,defaults).split("\n");
  assert.equal(csv.length, 49);
  assert.match(csv[1], /^A,1,/);
  assert.match(csv.at(-1), /^D,12,/);
});

test("saved parameters reload, preserve zeros and accept older partial records", () => {
  const storage = new Map();
  const previous = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      setItem: (key, value) => storage.set(key, value),
      getItem: (key) => storage.get(key) ?? null,
    },
  });
  try {
    assert.deepEqual(loadSettings(), { parameters: blankDefaults, baseline: null, views:viewDefaults, baselineViews:null });
    const profile = importSettings(
      { kind: "personal-defaults", years: 30, stock: 4400 },
      loadSettings(),
    );
    profile.parameters.stock = 0;
    profile.parameters.years = 35;
    assert.equal(storeSettings(profile), true);
    assert.deepEqual(loadSettings(), {
      parameters: { ...blankDefaults, stock: 0, years: 35 },
      baseline: { ...blankDefaults, stock: 4400, years:30 },
      views:viewDefaults,baselineViews:viewDefaults,
    });
    assert.deepEqual(
      importSettings({ cash: 1 }, loadSettings()).baseline,
      profile.baseline,
    );
    const [key] = storage.keys();
    storage.set(key, '{"stock":1,"years":0,"fx":"1.2"}');
    assert.deepEqual(loadSettings(), {
      parameters: { ...blankDefaults, stock: 1 },
      baseline: null,views:viewDefaults,baselineViews:null,
    });
    storage.set(key, "{broken");
    assert.deepEqual(loadSettings(), { parameters: blankDefaults, baseline: null, views:viewDefaults, baselineViews:null });
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      get() {
        throw new Error("Storage blocked");
      },
    });
    assert.equal(
      storeSettings({ parameters: blankDefaults, baseline: null, views:viewDefaults, baselineViews:null }),
      false,
    );
    assert.deepEqual(loadSettings(), { parameters: blankDefaults, baseline: null, views:viewDefaults, baselineViews:null });
  } finally {
    if (previous) Object.defineProperty(globalThis, "localStorage", previous);
    else delete globalThis.localStorage;
  }
});

test("parameter JSON rejects invalid known fields as a whole", () => {
  const saved = { ...defaults, stock: 123456 };
  assert.equal(validValue("years", 25.5), false);
  assert.equal(validValue("return", -10.75), true);
  assert.throws(() =>
    mergeParameters({ stock: 1, years: 120 }, saved, { strict: true }),
  );
  assert.throws(() =>
    mergeParameters({ unknown: true }, saved, { strict: true }),
  );
  assert.equal(saved.stock, 123456);
  assert.deepEqual(mergeParameters({ gift: 180000 }, saved, { strict: true }), {
    ...saved,
    gift: 180000,
  });
});


test("published fiscal-year changes apply in April and July, including the legislated AU cut", () => {
  const p = { ...defaults, start: 2026, hospitalCover: 1 };
  const march = taxPolicy(p, 2), april = taxPolicy(p, 3);
  assert.equal(march.acc(200000), 156641 * 0.0175);
  assert.ok(Math.abs(april.acc(200000) - 160244 * 0.0183) < 1e-8);
  assert.equal(march.nzIncome(15601), 15600 * 0.105 + 0.175);
  assert.equal(march.esct(216001), 0.39);
  assert.equal(march.auIncome(10000), 0);
  assert.equal(march.auIncome(45000), (45000 - 18200) * 0.15 + 900 - 325);
  const july = taxPolicy(p, 6);
  assert.equal(july.auIncome(45000), (45000 - 18200) * 0.14 + 900 - 325);
  assert.equal(march.cap, 32500);
  const uninsured = taxPolicy({ ...p, hospitalCover: 0 }, 0);
  assert.equal(uninsured.auIncome(150000) - march.auIncome(150000), 1875);
});

test("Victorian PPR duty applies the general schedule above the concession ceiling", () => {
  for (const [price, duty] of [[25000,350], [130000,2870], [440000,18370], [550000,24970],
    [550001,28070.06], [1000000,55000]]) {
    assert.ok(Math.abs(stampDuty(price)-duty) < 1e-6);
  }
});

test("personal concessional dollars reduce income and flow into super on C/D only", () => {
  const p = {...defaults, fx: 1, base: 120000, bonus: 0, auuplift: 0, move: 0, hospitalCover: 1};
  for (const route of routeDefs) {
    const first = extra => simulate({...p, auSacrifice: extra},route).months[0];
    const bare = first(0), top = first(6000);
    assert.equal(top.sacrifice, route.au ? 500 : 0);
    if (route.au) {
      assert.equal(top.netTaxSaved, 85);
      assert.equal(top.wageTaxSaved, 160);
      assert.equal(top.superIn - bare.superIn, 425);
      assert.equal(bare.net - top.net, 340);
      assert.equal(first(999999).sacrifice, (32500-14400)/12);
    }
  }
});
test("room income ends on departure even when the house has not sold", () => {
  const p = {...defaults, rentIn: 120, move: 1, sellAU: 3};
  const rows = simulate(p, routeDefs[2]).months;
  assert.equal(rows[0].rent,468);
  assert.equal(rows[1].rent,0);
  assert.equal(rows[1].propertyCost, (p.rates+p.insurance+p.repair)/12);
  assert.equal(rows[3].propertyCost,0);
});

test("sacrificed pay stays in the MLS tier and Division 293 combined income", () => {
  const p = {...defaults, base: 251000, bonus: 0, auEmployer: 0, auuplift: 0, move: 0,
    hospitalCover: 0, fx: 1, auSacrifice: 10000, dividendYield:0, return:0};
  const rows = simulate({...p,investmentTax:0}, routeDefs[2]).months;
  assert.equal(rows[0].division293, 0); // first partial Australian fiscal year
  assert.equal(rows[0].netTaxSaved * 12, 4850 - 1500);
  assert.equal(rows.slice(0,6).reduce((sum,r)=>sum+r.division293,0),0);
  const fy=rows.slice(6,18),sum=key=>fy.reduce((total,row)=>total+row[key],0);
  const expected=Math.min(sum("sacrifice"),Math.max(0,sum("gross")-1000-250000))*.15;
  assert.ok(Math.abs(sum("division293")-expected)<1e-7);
  assert.ok(Math.abs(sum("netTaxSaved")-(sum("wageTaxSaved")-sum("sacrifice")*.15-expected))<1e-7);
  const threshold = simulate({...p, base: 106000},routeDefs[2]).months[0];
  assert.equal(threshold.wageTaxSaved * 12, 3300);
});

test("moving transfers KiwiSaver once, including before first Australian pay", () => {
  const p = {...defaults, investmentTax:0, years:2, move:3, gap:3, ks:20000, ausuper:4000, fx:1.12};
  for (const r of routeDefs) {
    const {months} = simulate(p,r);
    const before = months[2], move = months[3];
    assert.equal(move.kiwiToSuper,r.au ? before.ks : 0);
    if (r.au) {
      assert.equal(move.ks,0);
      assert.equal(move.sacrifice,0);
      assert.ok(Math.abs(move.au - (before.au + before.ks) * (1157598.95/100)**(1/1176)) < 1e-6);
      assert.equal(months[4].kiwiToSuper,0);
    }
  }
});

test("late years have only statutory rounding headroom but retain cumulative savings", () => {
  const {annual, months} = simulate({...defaults, years:30, move:0, base:181000, bonus:0, fx:1, auuplift:0, auSacrifice:32500},routeDefs[2]);
  assert.ok(annual[1].annualNetTaxSaved > 0);
  // Payday Super MCB is A$270,830, leaving exactly A$0.40 CC room at 12%.
  assert.ok(Math.abs(annual[30].annualSacrifice-0.4)<1e-8);
  assert.ok(Math.abs(annual[30].annualNetTaxSaved-0.074)<1e-8);
  assert.equal(annual[30].cumulativeNetTaxSaved,months.reduce((sum,row)=>sum+row.netTaxSaved,0));
  assert.ok(annual[30].cumulativeNetTaxSaved > 0);
});

test("NCC redirects only positive surplus and never exceeds annual cap",()=>{
 const p={...defaults,move:0,sellAU:0,years:3,fx:1,auNcc:130000,investmentTax:0,gift:1000000,giftyears:3,ks:20000};
 const rows=simulate(p,routeDefs[2]).months;
 let used=0;
 for(let i=0;i<rows.length;i++){if(i%12===6)used=0;used+=rows[i].ncc+rows[i].kiwiToSuper;assert.ok(used<=130000+1e-6);assert.ok(rows[i].ncc>=0);}
 assert.ok(rows.some(x=>x.ncc>0));assert.ok(rows.some(x=>x.nccRemaining<1e-7));
});
test("NCC is blocked at previous June total balance threshold",()=>{
 const rows=simulate({...defaults,move:0,ausuper:2200000,auNcc:130000},routeDefs[2]).months;
 assert.equal(rows[0].ncc,0);
});
test("FIF and super investment taxes reduce wealth; temporary resident offshore exemption",()=>{
 const p={...defaults,move:0,sellAU:0,years:2,stock:500000,auNcc:0};
 const regular=simulate(p,routeDefs[2]), temporary=simulate({...p,auTemporary:1},routeDefs[2]), gross=simulate({...p,investmentTax:0},routeDefs[2]);
 assert.ok(regular.annual[2].total<gross.annual[2].total);
 assert.ok(regular.months.some(x=>x.ibkrTax>0));
 assert.ok(temporary.months.every(x=>x.ibkrTax===0));
 assert.ok(regular.months.some(x=>x.superTax>0));
 const nz=simulate(p,routeDefs[0]);assert.ok(nz.months[0].ibkrTax>0);
});
test("55万 zero-flow compound check",()=>{
 const p={...defaults,stock:550000,cash:0,home:0,loan:0,ks:0,base:0,bonus:0,rates:0,insurance:0,repair:0,nzLife:0,investmentTax:0,years:30,return:8};
 assert.ok(Math.abs(simulate(p,routeDefs[0]).annual[30].stock-550000*1.08**30)<1e-5);
});

test("investment gain realization uses cost basis and preserves deferred appreciation", async()=>{
 const {investmentStep,division296}=await import("./site/investment.mjs");
 const x=investmentStep({balance:100000,basis:80000,oldGain:0,rate:0,dividend:0,turnover:0,inflation:0,reform:false,previousReform:false});
 assert.equal(x.realized,0);assert.equal(x.basis,80000);
 const y=investmentStep({balance:100000,basis:80000,oldGain:0,rate:0,dividend:0,turnover:100,inflation:0,reform:false,previousReform:false});
 assert.equal(y.realized,20000);assert.equal(y.basis,100000);
 assert.equal(division296(100000,3000000,3000000,1,2026),0);
 assert.equal(division296(100000,6000000,6000000,1,2026),7500);
});

test("NZ mortgage uses one fixed rate throughout and ignores legacy introductory rates",()=>{
 const p={...defaults,years:2,loan:500000,rate:6,pay:2000,freq:12,investmentTax:0};
 const a=simulate(p,routeDefs[0]),b=simulate({...p,introRate:1,introMonths:24},routeDefs[0]);
 assert.deepEqual(a,b);
 assert.equal(a.months[0].interest,2500);
 assert.ok(Math.abs(a.months[1].interest-2502.5)<1e-8);
 assert.equal(Object.hasOwn(defaults,"introRate"),false);
 assert.equal(Object.hasOwn(defaults,"introMonths"),false);
 const migrated=mergeParameters({rate:4.89,introRate:4.09,introMonths:6},defaults,{strict:true});
 assert.equal(migrated.rate,4.89);
 assert.equal(Object.hasOwn(migrated,"introRate"),false);
});

test("NZ retirement uses only explicit KiwiSaver settings and ignores unknown legacy fields",()=>{
 const p=mergeParameters({ks:8000,ksEmp:3,ksEmployer:3,obsoletePensionBalance:12000,obsoletePensionRate:7,nzPIR:10.5,nzFifMode:0},defaults,{strict:true});
 assert.equal(p.ks,8000);assert.equal(p.ksEmp,3);assert.equal(p.ksEmployer,3);for(const key of ["obsoletePensionBalance","obsoletePensionRate","nzPIR","nzFifMode"])assert.equal(Object.hasOwn(p,key),false);
 assert.deepEqual(mergeParameters(p,defaults),p);
});
test("automatic PIR and NZ investment tax thresholds",async()=>{
 const {prescribedRate,nzInvestmentAssessment}=await import("./site/tax.mjs");
 assert.equal(prescribedRate([{taxable:132000,pie:2500},{taxable:150000,pie:2500}]),28);
 assert.equal(prescribedRate([{taxable:10000,pie:1000},{taxable:100000,pie:1000}]),10.5);
 assert.equal(prescribedRate([{taxable:50000,pie:5000},{taxable:100000,pie:0}]),17.5);
 assert.deepEqual(nzInvestmentAssessment({peakCost:50000,opening:50000,returns:4000,dividends:750,months:12}),{method:"股息",income:750});
 assert.deepEqual(nzInvestmentAssessment({peakCost:50001,opening:50000,returns:4000,dividends:750,months:12}),{method:"FIF FDR",income:2500});
 assert.deepEqual(nzInvestmentAssessment({peakCost:50001,opening:50000,returns:-1000,dividends:750,months:12}),{method:"FIF CV",income:0});
});

test("fixed annual contribution inputs enforce cash and legal limits",async()=>{
 const {contributionLimits}=await import("./site/model.mjs");
 const p={...defaults,years:3,move:0,sellAU:0,fx:1,base:180000,bonus:0,auuplift:0,ks:0,auSacrifice:0,auNcc:0,investmentTax:0};
 const room=contributionLimits(p);assert.equal(room.cc,10900);assert.ok(room.ncc<=130000&&room.ncc>0);
 const rows=simulate({...p,auSacrifice:room.cc,auNcc:12000},routeDefs[2]).months;
 assert.equal(rows[0].sacrifice,10900/12);assert.equal(rows[0].ncc,1000);
 assert.equal(contributionLimits({...p,ausuper:2200000}).ncc,0);
 const noCash=simulate({...p,auNcc:130000,auLife:100000},routeDefs[2]).months;
 assert.ok(noCash.every(x=>x.ncc===0));
});


test("contribution slider ceilings and limiting reasons follow salary and legal limits",async()=>{
 const {contributionLimits}=await import("./site/model.mjs");
 const p={...defaults,years:3,move:0,sellAU:0,fx:1,base:180000,bonus:0,auuplift:0,ks:0,auSacrifice:0,auNcc:0,investmentTax:0};
 const a=contributionLimits(p),b=contributionLimits({...p,base:200000}),c=contributionLimits({...p,auBonusBasis:80});
 assert.equal(a.cc,10900);assert.equal(b.cc,8500);assert.equal(c.cc,10900);assert.equal(a.ccReason,"cc-cap");assert.equal(a.gross,180000);
 assert.equal(contributionLimits({...p,ausuper:2200000}).nccReason,"ncc-cap");
 const cash=contributionLimits({...p,auLife:100000});assert.equal(cash.ncc,0);assert.equal(cash.nccReason,"cash");
 assert.equal(contributionLimits({...p,move:36}).ccReason,"no-work");
});

test("parent gifts have fixed annual amount for exactly 20 years; legacy duration and growth ignored",()=>{
 const p={...defaults,years:22,gift:200000,rmbfx:4,giftyears:1,giftgrowth:30};
 const rows=simulate(p,routeDefs[0]).months;
 assert.ok(Math.abs(rows.slice(0,240).reduce((sum,r)=>sum+r.gift,0)-1000000)<1e-6);
 assert.equal(rows[0].gift,rows[239].gift);assert.equal(rows[240].gift,0);
 assert.equal(Object.hasOwn(defaults,"giftyears"),false);assert.equal(Object.hasOwn(defaults,"giftgrowth"),false);assert.equal(Object.hasOwn(defaults,"auBonusBasis"),false);
});

test("Super realization and short holding assumptions no longer require user inputs",async()=>{
 const {longTermInvestmentAssumptions}=await import("./site/model.mjs");
 assert.equal(longTermInvestmentAssumptions.ibkrRealization,0);
 assert.equal(longTermInvestmentAssumptions.superRealization,0);
 assert.equal(longTermInvestmentAssumptions.shortGainShare,0);
 assert.equal(Object.hasOwn(defaults,"superTurnover"),false);
 assert.equal(Object.hasOwn(defaults,"auShortGain"),false);
 const p={...defaults,years:2,move:0,sellAU:0,ausuper:100000,auTemporary:0};
 const result=simulate(p,routeDefs[2]);
 assert.deepEqual(result,simulate({...p,superTurnover:100,auShortGain:100},routeDefs[2]));
 assert.ok(result.months.some(x=>x.superTax>0));
 assert.ok(result.months.every(x=>Number.isFinite(x.total)));
});

test("KiwiSaver always includes 100% of bonus, and buy-and-hold Super pays dividend tax",()=>{
 const p={...defaults,base:100000,bonus:10000,ksEmp:4,ksEmployer:10,nzBonusBasis:100,years:1};
 const a=simulate(p,routeDefs[0]).months[0];
 assert.ok(Math.abs(a.employee*12-4400)<1e-8);
 assert.ok(Math.abs(a.employer*12-11000)<1e-8);
 const b=simulate({...p,nzBonusBasis:0},routeDefs[0]).months[0];
 assert.ok(Math.abs(b.employee*12-4400)<1e-8);
 assert.ok(Math.abs(b.employer*12-11000)<1e-8);
 assert.equal(calculationReadiness({...p,nzBonusBasis:0}).parameters.nzBonusBasis,100);
 assert.equal(mergeParameters({nzBonusBasis:0},defaults).nzBonusBasis,100);
 const migrated=mergeParameters({bonusEmployer:0,bonusEmployee:100},defaults);
 assert.equal(migrated.nzBonusBasis,100);
 assert.equal(Object.hasOwn(defaults,"bonusEmployer"),false);
 assert.equal(Object.hasOwn(defaults,"bonusEmployee"),false);
 const hold={...defaults,years:5,move:0,sellAU:0,ausuper:100000,dividendYield:0,investmentTax:1};
 assert.ok(simulate(hold,routeDefs[2]).months.every(r=>r.superTax===0));
 assert.ok(simulate({...hold,dividendYield:1.5},routeDefs[2]).months.some(r=>r.superTax>0));
});

test("Australian IBKR buy-and-hold ignores legacy turnover; NZ FIF remains payable",()=>{
 const p={...defaults,years:3,move:0,sellAU:0,stock:500000,dividendYield:0,investmentTax:1};
 const a=simulate(p,routeDefs[2]);
 assert.deepEqual(a,simulate({...p,turnover:100},routeDefs[2]));
 assert.equal(Object.hasOwn(defaults,"turnover"),false);
 assert.ok(a.months.every(x=>x.ibkrTax===0&&x.withdrawal===0));
 assert.ok(simulate(p,routeDefs[0]).months.some(x=>x.ibkrTax>0));
});
test("A/B bridge exactly reconciles differences and audit scenarios",async()=>{
 const {compareAuckland}=await import("./site/model.mjs");
 const p={...defaults,years:30,base:118000,bonus:9000,stock:175000,home:950000,loan:420000,rate:5.2,pay:1450,freq:26,ks:38000,ksEmp:4,ksEmployer:7,gift:80000,rmbfx:4.3,nzLife:1900,nzRent:420,return:8,housegrowth:0.5,sellNZ:12};
 for(const rentIn of [0,680,410]){
  const q={...p,rentIn};
  const a=simulate(q,routeDefs[0]),b=simulate(q,routeDefs[1]);
  for(const year of [5,10,20,30]){
   const d=compareAuckland(a,b,year);
   assert.ok(Math.abs(Object.values(d.bridge).reduce((n,x)=>n+x,0)-d.total)<1e-5);
   
  }
 }
});

test("mortgage never makes extra repayments and ignores legacy lump-sum settings",()=>{
 const p={...defaults,years:3,loan:100000,pay:1000,freq:12,rate:5};
 const a=simulate(p,routeDefs[0]);
 assert.deepEqual(a,simulate({...p,extra:50000,extraYears:3},routeDefs[0]));
 assert.ok(a.months.every(r=>r.extra===0));
 assert.equal(Object.hasOwn(defaults,"extra"),false);
 assert.equal(Object.hasOwn(defaults,"extraYears"),false);
 const merged=mergeParameters({pay:1000,extra:50000,extraYears:3},defaults);
 assert.equal(Object.hasOwn(merged,"extra"),false);
 assert.equal(Object.hasOwn(merged,"extraYears"),false);
});

test("independent closed-form zero-cost sale proceeds compound at the stock return",()=>{
 const p={...defaults,years:30,stock:0,cash:0,home:550000,loan:0,base:0,bonus:0,other:0,gift:0,ks:0,ausuper:0,rentIn:0,nzRent:0,nzLife:0,rates:0,insurance:0,repair:0,saleFixed:0,salePct:0,sellNZ:0,investmentTax:0,housegrowth:0.5,return:8};
 const a=simulate(p,routeDefs[0]),b=simulate(p,routeDefs[1]);
 assert.ok(Math.abs(a.annual[30].total-550000*1.005**30)<1e-5);
 assert.ok(Math.abs(b.annual[30].total-550000*1.08**30)<1e-5);
 assert.equal(b.sale.proceeds,550000);
});

test("independent A/B monthly oracle: taxes, sale proceeds, housing, compounding and pension",()=>{
 const p={...defaults,years:30,base:120000,bonus:0,stock:150000,cash:0,home:900000,loan:450000,rate:5,pay:1600,freq:26,ks:0,ksEmp:0,ksEmployer:0,gift:0,nzLife:1500,nzRent:400,rentIn:450,return:8,housegrowth:0.5,sellNZ:12,dividendYield:0,rates:3000,insurance:1000,repair:2000,other:0,ausuper:0,saleFixed:25000,salePct:0};
 // Standalone ledger using tax bands and known forecast assumptions, not simulate/taxPolicy/compareAuckland.
 const tax=x=>Math.min(x,15600)*.105+Math.max(0,Math.min(x,53500)-15600)*.175+Math.max(0,Math.min(x,78100)-53500)*.30+Math.max(0,Math.min(x,180000)-78100)*.33+Math.max(0,x-180000)*.39;
 for(const sells of [false,true]){
   let stock=p.stock,house=p.home,debt=p.loan,opening=stock,earned=0,paid=0,wages=0,months=0;
   const actual=simulate(p,routeDefs[sells?1:0]);
   for(let m=0;m<360;m++){
    const y=Math.floor(m/12),year=p.start+1+y,fy=year-(m%12<3?1:0);
    if(m%12===3){opening=stock;earned=paid=wages=months=0;}
    if(sells&&m===12){stock+=house-debt-p.saleFixed;house=debt=0;}
    const holding=!sells||m<12;
    let mortgage=0,interest=0;
    if(holding){house*=1.005**(1/12);for(let j=Math.floor(m*26/12);j<Math.floor((m+1)*26/12)&&debt>0;j++){const charge=debt*.05/26;const pay=Math.min(p.pay,debt+charge);mortgage+=pay;interest+=charge;debt=Math.max(0,debt+charge-pay);}}
    const gross=p.base*1.0339**y,acc=fy===2026?Math.min(gross,156641)*.0175:Math.min(gross,160244)*.0183;
    const rent=holding?p.rentIn*52*.9/12*1.01**y:0;
    const outgoing=holding?6000/12*1.035**y:p.nzRent*52/12*1.01**y;
    const flow=(gross-tax(gross)-acc)/12+rent-outgoing-p.nzLife*1.02**y-mortgage;
    const gain=stock*(1.08**(1/12)-1);stock+=gain;earned+=gain;months++;wages+=gross/12;
    const income=Math.min(opening*.05*months/12,Math.max(0,earned));
    const annualWage=wages*12/months,target=(tax(annualWage+income*12/months)-tax(annualWage))*months/12;
    stock+=flow-(target-paid);paid=target;
    const row=actual.months[m];assert.ok(Math.abs(row.stock-stock)<1e-5,"stock month "+m);assert.ok(Math.abs(row.debt-debt)<1e-5);assert.ok(Math.abs(row.home-house)<1e-5);
   }
   console.log("AUDIT_BENCHMARK",sells?"B":"A",Math.round(stock+house-debt));
 }
});
test("rent growth, vacancy and self-rent payment are symmetric except occupancy",()=>{
 const p={...defaults,years:3,rentIn:500,nzRent:400,auRent:500,move:0,sellNZ:12,sellAU:0,fx:1,aptWait:12};
 const a=simulate(p,routeDefs[0]),b=simulate(p,routeDefs[1]),c=simulate(p,routeDefs[2]);
 assert.equal(a.months[0].rent,500*52*.9/12);assert.ok(Math.abs(a.months[12].rent/a.months[0].rent-1.01)<1e-10);
 assert.equal(b.months[12].rent,0);assert.ok(Math.abs(b.months[12].ownRent-400*52/12*1.01)<1e-8);
 assert.equal(c.months[0].ownRent,500*52/12);assert.ok(Math.abs(c.months[12].ownRent/c.months[0].ownRent-1.01)<1e-10);
});
test("Division 293 includes assessable investment income",()=>{
 const p={...defaults,years:2,move:0,sellAU:0,base:220000,bonus:0,auuplift:0,fx:1,stock:2000000,dividendYield:2,ks:0};
 const permanent={...p,auTemporary:0},total=rows=>rows.slice(6,18).reduce((sum,r)=>sum+r.division293,0);
 const taxed=total(simulate(permanent,routeDefs[2]).months),exempt=total(simulate({...p,auTemporary:1},routeDefs[2]).months);
 assert.ok(taxed>exempt);
});
test("randomized accounting invariants across all routes and durations",()=>{
 let seed=125;const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
 for(let j=0;j<40;j++){
  const p={...defaults,years:5+Math.floor(rand()*30),base:80000+rand()*180000,stock:rand()*600000,loan:rand()*800000,home:500000+rand()*900000,rate:rand()*9,pay:500+rand()*3000,return:-10+rand()*25,rentIn:rand()*900,nzRent:rand()*900,move:Math.floor(rand()*36),sellNZ:Math.floor(rand()*36),sellAU:Math.floor(rand()*36),aptDeposit:20+rand()*80,auSacrifice:rand()*40000,auNcc:rand()*150000};
  for(const def of routeDefs){const result=simulate(p,def);for(const row of result.months){
    assert.ok(Number.isFinite(row.total));assert.ok(row.stock>=0&&row.debt>=0&&row.short>=0);
    assert.ok(Math.abs(row.total-(row.stock+row.housingCash+row.ks+row.au+row.home-row.debt-row.short))<1e-5);
    assert.ok(Math.abs(row.mortgage-row.interest-row.principal)<1e-5);
    assert.ok(row.ncc>=0&&row.nccRemaining>=-1e-7);
  }}
 }
});

test("SG and voluntary CC respect actual fiscal-year caps through salary changes",()=>{
 const p={...defaults,years:12,move:2,gap:0,sellAU:2,base:180000,bonus:0,auuplift:0,fx:1,auEmployer:12,auSacrifice:32500,investmentTax:0};
 const r=simulate(p,routeDefs[2]);
 for(const x of r.months){assert.ok(x.ccUsed<=32500+1e-6);assert.ok(x.sgUsed<=32500/.12+1e-6);}
 const excess=simulate({...p,base:300000,auEmployer:20},routeDefs[2]);assert.ok(excess.months.every(x=>x.sacrifice===0));
});
test("A/B bridge uses observed market growth, not a residual balancing term",async()=>{
 const {compareAuckland}=await import("./site/model.mjs");
 for(const q of [{...defaults,years:30},{...defaults,years:10,base:0,bonus:0,stock:0,home:400000,loan:600000,pay:500}]){
 const a=simulate(q,routeDefs[0]),b=simulate(q,routeDefs[1]);
 const d=compareAuckland(a,b,q.years);
 assert.ok(Math.abs(Object.values(d.bridge).reduce((sum,x)=>sum+x,0)-d.total)<1e-5);
 }
});

test("rental receipts are untaxed in the requested scenario and retain vacancy",()=>{
 const p={...defaults,years:1,base:132000,bonus:9000,stock:0,cash:0,loan:300000,rate:5,pay:2000,freq:12,rentIn:500,rates:3000,insurance:1000,repair:2000,investmentTax:0};
 const a=simulate(p,routeDefs[0]),b=simulate({...p,rentIn:0},routeDefs[0]);
 assert.equal(a.months[0].rent,500*52*.9/12);
 assert.ok(Math.abs(a.months[0].surplus-b.months[0].surplus-a.months[0].rent)<1e-8);
 assert.equal(Object.hasOwn(defaults,"rentalShare"),false);
 const q={...p,stock:100000,investmentTax:1};
 assert.equal(simulate(q,routeDefs[0]).months[0].ibkrTax,simulate({...q,rentIn:0},routeDefs[0]).months[0].ibkrTax);
});

test("IBKR defaults to the identical historical S&P 500 CAGR as retirement",async()=>{
 const {sp500HistoricalReturn}=await import("./site/model.mjs");
 assert.equal(defaults.return,sp500HistoricalReturn);
 assert.equal(defaults.pensionReturn,sp500HistoricalReturn);
 assert.equal(mergeParameters({return:8,pensionReturn:6},defaults).return,8);
 assert.equal(mergeParameters({return:8,pensionReturn:6},defaults).pensionReturn,6);
 const p={...defaults,years:1,stock:100000,ks:100000,cash:0,base:0,bonus:0,home:0,loan:0,other:0,gift:0,rates:0,insurance:0,repair:0,nzLife:0,rentIn:0,investmentTax:0};
 const row=simulate(p,routeDefs[0]).annual[1];
 assert.ok(Math.abs(row.stock-row.ks)<1e-7);
 assert.ok(Math.abs(row.stock-100000*(1+sp500HistoricalReturn/100))<1e-7);
 const changed=simulateModel({...p,return:5,pensionReturn:7},routeDefs[0]).annual[1];
 assert.ok(Math.abs(changed.stock-105000)<1e-7);
 assert.ok(Math.abs(changed.ks-107000)<1e-7);
 const au=simulateModel({...p,return:5,pensionReturn:7,move:0,sellAU:0,ks:0,ausuper:100000,fx:1,auRent:0,auLife:0},routeDefs[2]).annual[1];
 assert.ok(Math.abs(au.au-107000)<1e-7);
});

test("four-route audit isolates the increase from 8% to historical return",async()=>{
 const {sp500HistoricalReturn}=await import("./site/model.mjs");
 const p={...defaults,years:30,base:150000,bonus:0,stock:200000,home:1100000,loan:600000,rate:5,pay:2200,freq:26,ks:50000,ksEmp:4.8,ksEmployer:10,rentIn:350,nzRent:350,auRent:400,nzLife:1500,auLife:1500,auuplift:40,sellNZ:12,sellAU:12,move:12,fx:1.1,gift:0,auSacrifice:0,auNcc:0,auTemporary:0,investmentTax:1};
 for(const def of routeDefs){
  const a=simulateModel(p,def,{stockRate:8}),b=simulateModel(p,def);
  for(const year of [10,20,30]){
   const x=a.annual[year],y=b.annual[year];
   assert.ok(y.total>=x.total);
   assert.equal(x.home,y.home);assert.equal(x.debt,y.debt);
   console.log("RETURN_AUDIT",JSON.stringify({route:def.id,year,old:x.total,new:y.total,stockOld:x.stock,stockNew:y.stock,pensionOld:x.ks+x.au,pensionNew:y.ks+y.au,taxOld:x.cumInvestmentTax,taxNew:y.cumInvestmentTax}));
  }
 }
 const a=simulateModel({...p,auTemporary:1},routeDefs[2],{stockRate:8}),b=simulateModel({...p,auTemporary:1},routeDefs[2]);
 console.log("EXEMPT_AUDIT",JSON.stringify({old:a.annual[30].total,new:b.annual[30].total}));
});

test("CPI is adjustable; blank preserves the default 2% and all real-value calculations",async()=>{
 const {annualInflation,power,simulateRetirement}=await import("./site/model.mjs");
 const {moneyScale}=await import("./site/view.mjs");
 assert.equal(annualInflation,2);
 assert.equal(mergeParameters({inflation:9},defaults).inflation,9);
 assert.equal(validValue("inflation",2),true);
 assert.equal(validValue("inflation",-6),false);
 assert.equal(validValue("inflation",21),false);
 assert.ok(Math.abs(10200/power(annualInflation,1)-10000)<1e-8);
 const p={...defaults,years:3,move:0,sellAU:0};
 assert.deepEqual(simulateModel({...p,inflation:null},routeDefs[2]),simulateModel({...p,inflation:2},routeDefs[2]));
 assert.ok(simulateModel({...p,inflation:0},routeDefs[2]).annual[3].total>simulateModel({...p,inflation:20},routeDefs[2]).annual[3].total);
 assert.equal(moneyScale({...p,inflation:0},"NZD",true)(10200,1),10200);
 assert.equal(moneyScale({...p,inflation:2},"NZD",true)(10200,1),10000);
 const fixture={...p,fiWorkYears:0,fiYears:3,fiLife:800,inflation:5};
 assert.ok(Math.abs(simulateRetirement(fixture).months[12].life-840)<1e-8);
});

test("E follows the selected base route before retirement; A-D ignore E settings",()=>{
 const p={...defaults,start:2026,years:5,fiYear:2029,fiLife:2300,auSacrifice:0,auNcc:0};
 for(let i=0;i<4;i++){
   const a=simulateModel(p,routeDefs[i]),e=simulateModel({...p,fiRoute:i},{id:"E",name:"retirement",color:"#be185d"});
   assert.deepEqual(e.months.slice(0,24),a.months.slice(0,24));
   assert.equal(e.baseRoute,routeDefs[i].id);
   assert.equal(e.months[23].retired,0);assert.equal(e.months[24].retired,1);
   for(const row of e.months.slice(24)){
     assert.equal(row.gross,0);assert.equal(row.net,0);assert.equal(row.superIn,0);
     assert.equal(row.sacrifice,0);assert.equal(row.ncc,0);
   }
   assert.ok(Math.abs(e.months[24].life-2300*1.02**2)<1e-9);
   assert.deepEqual(a,simulateModel({...p,fiYear:2027,fiLife:99999,fiRoute:3},routeDefs[i]));
 }
});
test("E retirement draws only liquid assets; reports unfunded spending without unlocking super",()=>{
 const p={...defaults,start:2026,years:2,fiYear:2027,fiRoute:0,fiLife:1000,stock:10000,cash:0,ks:100000,ausuper:0,home:0,loan:0,base:0,bonus:0,other:0,gift:0,rates:0,insurance:0,repair:0,rentIn:0,return:0,pensionReturn:0,dividendYield:0,investmentTax:0};
 const e=simulateModel(p,{id:"E",name:"retirement",color:"#be185d"});
 assert.equal(e.months[0].withdrawal,1000);
 assert.equal(e.months[9].stock,0);
 assert.equal(e.firstRetirementShortfall,10);
 assert.equal(e.annual[2].ks,100000);
 assert.ok(Math.abs(e.annual[2].short-14240)<1e-7);
 assert.equal(simulateModel({...p,fiYear:0},{id:"E",name:"retirement",color:"#be185d"}).retirementMonth,null);
 assert.equal(simulateModel({...p,fiYear:2050},{id:"E",name:"retirement",color:"#be185d"}).months.every(r=>r.retired===0),true);
});

test("independent retirement horizon starts at resignation, not the original model start",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const p={...defaults,start:2026,years:5,fiRoute:0,fiWorkYears:10,fiYears:30,fiLife:2000};
 const result=simulateRetirement(p),base=simulateModel({...p,years:10},routeDefs[0]);
 assert.equal(routeDefs.length,4);
 assert.equal(result.annual.length,31);assert.equal(result.months.length,360);
 assert.equal(result.annual[0].year,0);assert.equal(result.annual[0].calendarYear,2036);
 assert.equal(result.annual[30].calendarYear,2066);
 assert.equal(result.retirementStartYear,2037);
 assert.equal(result.annual[0].total,base.annual[10].total);
 assert.equal(result.annual[0].stock,base.annual[10].stock);
 assert.equal(result.annual[0].debt,base.annual[10].debt);
 assert.ok(result.months.every(x=>x.retired===1&&x.gross===0&&x.superIn===0));
 assert.ok(Math.abs(result.months[0].life-2000*1.02**10)<1e-8);
 assert.equal(mergeParameters({fiYear:2037,start:2026},defaults).fiWorkYears,10);
 assert.equal(simulateRetirement({...p,fiWorkYears:0,fiYears:1}).annual.length,2);
});

test("USD display uses the saved fixed exchange rate without changing NZD asset simulation",async()=>{
 const {currencyFactor}=await import("./site/view.mjs");
 assert.equal(defaults.usdfx,0.60);
 const p=mergeParameters({usdfx:0.58},defaults);
 assert.equal(currencyFactor(p,"USD"),0.58);
 assert.equal(currencyFactor(p,"NZD"),1);
 assert.equal(currencyFactor(p,"AUD"),1/p.fx);
 assert.equal(currencyFactor(p,"RMB"),p.rmbfx);
 assert.equal(currencyFactor({},"USD"),0.60);
 assert.deepEqual(simulateModel({...p,years:2},routeDefs[0]),simulateModel({...p,years:2,usdfx:0.8},routeDefs[0]));
});

test("monthly target is optional, retains its denomination across backups and rejects invalid edits",()=>{
 const original={parameters:defaults,baseline:null,views:viewDefaults,baselineViews:null};
 const legacy=serializeSettings(original);
 assert.equal(Object.hasOwn(legacy.views,"monthlyTarget"),false);
 const target={amount:250.55,currency:"AUD"};
 const edited=serializeSettings({...original,views:{...viewDefaults,monthlyTarget:target}});
 assert.deepEqual(importSettings(edited,original).views.monthlyTarget,target);
 assert.deepEqual(edited.parameters,legacy.parameters);
 for(const invalid of [0,-1,{...target,amount:-1},{...target,amount:"5"},{...target,currency:"EUR"},{...target,extra:1}])
  assert.throws(()=>importSettings({...edited,views:{...edited.views,monthlyTarget:invalid}},original));
});

test("complete backup round-trips every parameter, view, and personal baseline",()=>{
 const parameters={...defaults,years:50,fiRoute:0,fiWorkYears:10,fiYears:40,fiLife:0,usdfx:.58,return:7,pensionReturn:8};
 const baseline={...defaults,years:20,stock:0};
 const views={currency:"USD",baseCurrency:"NZD",real:true,metric:"stock",snapshotYear:15,cashYear:7,detailRoute:3,overviewYear:15,fiCurrency:"USD",fiReal:true,theme:"wuxia"};
 const baselineViews={...viewDefaults,currency:"AUD",fiCurrency:"AUD",snapshotYear:5,overviewYear:5,real:true,fiReal:true};
 const original={parameters,baseline,views,baselineViews};
 const json=JSON.parse(JSON.stringify(serializeSettings(original)));
 assert.deepEqual(Object.keys(json.parameters).sort(),Object.keys(defaults).sort());
 assert.deepEqual(importSettings(json,{parameters:defaults,baseline:null,views:viewDefaults,baselineViews:null}),original);
 assert.deepEqual(serializeSettings(importSettings(json,original)),json);
 const legacy=importSettings({stock:0,fiLife:1234},original);
 assert.deepEqual(legacy.views,views);assert.deepEqual(legacy.baseline,baseline);assert.equal(legacy.parameters.stock,0);
 assert.throws(()=>importSettings({...json,version:99},original));
 assert.throws(()=>importSettings({...json,views:{real:"false"}},original));
 assert.throws(()=>importSettings({...json,parameters:{years:-1}},original));
 assert.throws(()=>importSettings({...json,baseline:{stock:-1}},original));
 assert.throws(()=>importSettings({...json,views:[]},original));
 assert.deepEqual(original.views,views);
});
test("view settings validate zero, false, year range and follow-end semantics",()=>{
 const p={...defaults,years:12};
 const v=normalizeViews({snapshotYear:0,overviewYear:10,real:false,fiReal:false,cashYear:25,currency:"USD",detailRoute:3},p);
 assert.equal(v.snapshotYear,0);assert.equal(v.overviewYear,0);assert.equal(v.cashYear,12);assert.equal(v.real,false);
 const reduced=normalizeViews(v,{...p,years:4});
 assert.equal(reduced.snapshotYear,0);assert.equal(reduced.overviewYear,0);assert.equal(reduced.cashYear,4);
 assert.equal(normalizeViews({snapshotYear:12},p).snapshotYear,12);
 assert.equal(normalizeViews({snapshotYear:11},p).snapshotYear,11);
 assert.equal(normalizeViews({snapshotYear:13},p).snapshotYear,13);
 assert.equal(normalizeViews({snapshotYear:41},{...p,fiWorkYears:10,fiYears:30}).snapshotYear,null);
 assert.equal(normalizeViews({cashYear:0},p,viewDefaults,{strict:true}).cashYear,0);
 assert.equal(normalizeViews({cashYear:3,cashMonth:4},p,viewDefaults,{strict:true}).cashYear,3);
 assert.equal(Object.hasOwn(normalizeViews({cashMonth:4},p),"cashMonth"),false);
 assert.equal(normalizeViews({snapshotYear:null},{...p,years:50}).snapshotYear,null);
 assert.equal(normalizeViews({currency:"bad"},p).currency,"NZD");
 assert.throws(()=>normalizeViews({detailRoute:4},p,viewDefaults,{strict:true}));
});
test("browser storage preserves display settings, migrates theme and survives corrupted views",()=>{
 const storage=new Map(),previous=Object.getOwnPropertyDescriptor(globalThis,"localStorage");
 Object.defineProperty(globalThis,"localStorage",{configurable:true,value:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)}});
 try{
  storage.set(storageKey,JSON.stringify({stock:0,years:30}));storage.set("wealth-calculator:theme","dark");
  const initial=loadSettings();assert.equal(initial.parameters.stock,0);assert.equal(initial.views.theme,"wuxia");
  const state={...initial,views:{...initial.views,real:true,snapshotYear:10,overviewYear:10,fiReal:true,currency:"USD",fiCurrency:"USD"}};
  assert.equal(storeSettings(state),true);assert.deepEqual(loadSettings(),state);
  const wuxia={...state,views:{...state.views,theme:"wuxia"}};
  assert.equal(storeSettings(wuxia),true);assert.deepEqual(loadSettings(),wuxia);
  assert.equal(importSettings(serializeSettings(wuxia),state).views.theme,"wuxia");
  for(const legacyTheme of ["light","system"]){
   const backup=serializeSettings({...state,baseline:state.parameters,baselineViews:state.views});
   backup.views.theme=legacyTheme;backup.baselineViews.theme=legacyTheme;
   const imported=importSettings(backup,wuxia);
   assert.equal(imported.views.theme,"wuxia");assert.equal(imported.baselineViews.theme,"wuxia");
   assert.deepEqual(imported.parameters,state.parameters);
   storage.set(storageKey,JSON.stringify(backup));
   assert.equal(loadSettings().views.theme,"wuxia");
  }
  assert.equal(viewDefaults.theme,"wuxia");
  assert.throws(()=>normalizeViews({theme:"invalid"},state.parameters,viewDefaults,{strict:true}));
  assert.equal(storeSettings(state),true);

  const saved=JSON.parse(storage.get(storageKey));saved.views={...saved.views,real:"yes",currency:"xxx",snapshotYear:999};storage.set(storageKey,JSON.stringify(saved));
  const recovered=loadSettings();assert.equal(recovered.parameters.stock,0);assert.equal(recovered.views.real,false);assert.equal(recovered.views.currency,"NZD");assert.equal(recovered.views.snapshotYear,null);assert.equal(recovered.views.fiReal,false);
 }finally{if(previous)Object.defineProperty(globalThis,"localStorage",previous);else delete globalThis.localStorage;}
});

test("automatic NCC bring-forward uses a shared pool without replenishing it early",async()=>{
 const {createNccTracker}=await import("./site/model.mjs");
 const policy={nccCap:130000,nccBalanceCap:2100000};
 const a=createNccTracker();a.begin(2027,0,policy);assert.equal(a.remaining(),390000);
 a.add(71587);a.add(58413);assert.equal(a.activeUntil,null);
 a.add(100000);assert.equal(a.activeUntil,2029);assert.equal(a.remaining(),160000);
 a.begin(2028,300000,policy);assert.equal(a.remaining(),160000);a.add(160000);
 a.begin(2029,500000,policy);assert.equal(a.remaining(),0);
 a.begin(2030,600000,policy);assert.equal(a.remaining(),390000);
 for(const [balance,room] of [[1839999,390000],[1840000,260000],[1970000,130000],[2100000,0]]){
  const x=createNccTracker();x.begin(2027,balance,policy);assert.equal(x.remaining(),room);
 }
 const x=createNccTracker();x.begin(2027,0,policy);x.add(200000);x.begin(2028,2100000,policy);assert.equal(x.remaining(),0);x.begin(2029,1900000,policy);assert.equal(x.remaining(),190000);
});
test("production automatically contributes cash surplus and exempts SCV foreign stocks; old inputs removed",()=>{
 const p=mergeParameters({years:4,move:0,sellAU:0,fx:1,ks:70000,base:180000,bonus:0,auuplift:0,auSacrifice:0,auNcc:0,auTemporary:0},defaults);
 for(const k of ["auSacrifice","auNcc","auTemporary"])assert.equal(Object.hasOwn(p,k),false);
 const r=simulateModel(p,routeDefs[2]);
 assert.ok(r.months.some(x=>x.sacrifice>0));assert.ok(r.months.some(x=>x.ncc>0));assert.ok(r.months.every(x=>x.ibkrTax===0));
 assert.ok(r.months.every(x=>x.nccRemaining>=0));
 const taxed=simulateModel({...p,auTemporary:0},routeDefs[2]);assert.ok(taxed.months.some(x=>x.ibkrTax>0));
 const restricted=simulateModel({...p,ausuper:2200000,ks:0},routeDefs[2]);assert.equal(restricted.months[0].ncc,0);
});

test("automatic CC fills actual first partial fiscal-year cap, reserving employer payments",()=>{
 const p={...defaults,start:2026,years:2,move:0,sellAU:0,fx:1,base:180000,bonus:0,auuplift:0,ks:0,ausuper:600000,auRent:0,auLife:0};
 const rows=simulateModel(p,routeDefs[2]).months;
 assert.ok(Math.abs(rows.slice(0,6).reduce((sum,row)=>sum+row.sacrifice+row.employer,0)-32500)<1e-6);
 assert.ok(Math.abs(rows.slice(6,18).reduce((sum,row)=>sum+row.sacrifice+row.employer,0)-32500)<1e-6);
});

test("new migrant CC tracker starts with five historical caps, consumes oldest first and expires unused amounts",async()=>{
 const {createCcTracker}=await import("./site/model.mjs");
 const tracker=createCcTracker();
 tracker.begin(2027,0,32500);
 assert.equal(tracker.cap,180000); // 27.5+27.5+30+30+32.5 +32.5
 tracker.add(32500);assert.equal(tracker.carryUsed,0);
 tracker.add(30000);assert.equal(tracker.carryUsed,30000);
 assert.equal(tracker.remaining,117500);
 tracker.begin(2028,200000,32500);assert.equal(tracker.cap,150000);
 tracker.add(32500);
 tracker.begin(2029,300000,32500);assert.equal(tracker.cap,125000);
 tracker.begin(2030,500000,32500);assert.equal(tracker.cap,32500);
 tracker.begin(2031,490000,32500);assert.ok(tracker.cap>32500);
 const empty=createCcTracker({seedHistory:false});empty.begin(2027,0,32500);assert.equal(empty.cap,32500);
});
test("automatic new migrant CC takes priority, reserves actual cash and respects fiscal cap",()=>{
 const p={...defaults,start:2026,years:3,move:6,sellAU:6,fx:1,base:180000,bonus:0,auuplift:0,ks:0,ausuper:0,auRent:0,auLife:0,investmentTax:0};
 const r=simulateModel(p,routeDefs[2]);
 const year=r.months.slice(6,18),sum=k=>year.reduce((a,x)=>a+x[k],0);
 assert.equal(year[0].ccFiscalCap,180000);
 assert.ok(sum("sacrifice")+sum("employer")>32500);
 assert.ok(sum("sacrifice")+sum("employer")<=180000+1e-6);
 assert.ok(sum("gross")-sum("sacrifice")>=45000-1e-6);
 assert.ok(year.at(-1).ccCarryUsed>0);
 const high=simulateModel({...p,auLife:100000},routeDefs[2]);
 assert.equal(high.months[6].sacrifice,0);
 assert.equal(high.months[6].ncc,0);
});


test("blank fresh and partial configurations never silently simulate; old complete records retain values",()=>{assert.ok(groups.flatMap(g=>g[2]).every(([k])=>["start","years"].includes(k)||blankDefaults[k]===null));assert.equal(calculationReadiness(blankDefaults).ready,false);const draft=mergeParameters({base:0,stock:1000},blankDefaults);assert.equal(draft.base,0);assert.equal(draft.bonus,null);const state={parameters:draft,baseline:null,views:viewDefaults,baselineViews:null};assert.deepEqual(importSettings(serializeSettings(state),state),state);const filled=mergeParameters(defaults,blankDefaults);assert.equal(calculationReadiness(filled).ready,true);assert.equal(calculationReadiness(filled,{retirement:true}).ready,true);assert.equal(calculationReadiness({...filled,aptPay:null,aptRate:null,aptFreq:null,officialTax:1,auLowTax:null}).ready,true);assert.equal(calculationReadiness({...filled,base:null}).ready,false);assert.equal(calculationReadiness({...filled,fiYears:null},{retirement:true}).ready,false);});

test("optional China stress asset declines before sale, settles once, becomes liquid with no double count",async()=>{
 const {chinaStressValue,simulate,routeDefs,compareAuckland}=await import("./site/model.mjs");
 const p={...defaults,chinaAsset:1000000,chinaSellYear:2,rmbfx:4,years:4,investmentTax:0,return:0};
 assert.ok(Math.abs(chinaStressValue(1000000,10)-1000000*.94**10)<1e-6);
 assert.ok(Math.abs(chinaStressValue(1000000,30)-1000000*.94**10*.97**10)<1e-6);
 for(const route of routeDefs){
  const r=simulate(p,route),initial=r.annual[0],one=r.annual[1],two=r.annual[2];
  assert.equal(initial.china,250000);assert.ok(Math.abs(one.china-235000)<1e-6);
  assert.equal(one.chinaProceeds,0);assert.equal(two.china,0);assert.equal(two.chinaSold,1);
  assert.ok(Math.abs(two.chinaProceeds-220900)<1e-6);
  assert.equal(r.months.filter(x=>x.chinaTransfer>0).length,1);
  for(const x of r.months)assert.ok(Math.abs(x.total-(x.stock+x.ks+x.au+x.home+x.china-x.debt-x.short))<1e-6);
 }
 const noSale=simulate({...p,chinaSellYear:0},routeDefs[0]);assert.equal(noSale.chinaSale,null);assert.ok(noSale.annual[4].china>0);
 const ab=compareAuckland(simulate(p,routeDefs[0]),simulate(p,routeDefs[1]),4);
 assert.ok(Math.abs(Object.values(ab.bridge).reduce((s,x)=>s+x,0)-ab.total)<1e-5);
});

test("citizenship switches offshore investment tax at the configured month and resets basis",()=>{
 const p={...defaults,years:8,move:12,sellAU:12,auCitizenshipMonths:60,stock:500000,return:10,dividendYield:1.5};
 for(const route of routeDefs.slice(2)){
  const r=simulateModel(p,route);
  assert.equal(r.citizenshipMonth,72);
  assert.ok(r.months.slice(12,72).every(x=>x.ibkrTax===0&&x.auTaxable===0));
  assert.equal(r.months[72].auTaxable,1);
  assert.equal(r.months[72].auTaxBasisReset,r.months[71].stock);
  assert.ok(r.months.slice(72).some(x=>x.ibkrTax>0));
  assert.ok(r.months.slice(73).every(x=>x.auTaxBasisReset===0));
  assert.ok(r.months.slice(12,72).some(x=>x.superTax>0));
 }
 assert.ok(simulateModel(p,routeDefs[0]).months.every(x=>x.auTaxable===0&&x.auTaxBasisReset===0));
 const immediate=simulateModel({...p,auCitizenshipMonths:0},routeDefs[2]);
 assert.equal(immediate.months[12].auTaxable,1);
 assert.equal(immediate.months[12].auTaxBasisReset,immediate.months[11].stock);
 assert.equal(calculationReadiness({...p,auCitizenshipMonths:null}).parameters.auCitizenshipMonths,48);
 const later=simulateModel({...p,auCitizenshipMonths:120},routeDefs[2]);
 assert.ok(later.months.slice(12).every(x=>x.ibkrTax===0));
 const retired=simulateModel({...p,fiRoute:2,fiYear:p.start+6}, {id:"E",name:"test",sale:"sellAU",au:true});
 assert.equal(retired.months[72].auTaxable,1); // year six after start, five after move
});

 test("purchasing power is global, legacy FI values migrate and canonical real wins",()=>{const p={...defaults,years:30};const on=normalizeViews({real:true},p);assert.equal(on.fiReal,true);const off=normalizeViews({real:false},p,on);assert.equal(off.fiReal,false);assert.equal(normalizeViews({fiReal:true},p).real,true);assert.equal(normalizeViews({real:false,fiReal:true},p).fiReal,false);});

test("shared display settings migrate old aliases, preserve zero and use canonical precedence",()=>{const p={...defaults,years:30};const a=normalizeViews({overviewYear:5,fiCurrency:"AUD"},p);assert.equal(a.snapshotYear,5);assert.equal(a.currency,"AUD");const b=normalizeViews({snapshotYear:0,currency:"USD"},p,a);assert.equal(b.overviewYear,0);assert.equal(b.fiCurrency,"USD");const c=normalizeViews({snapshotYear:10,overviewYear:20,currency:"NZD",fiCurrency:"RMB"},p);assert.equal(c.overviewYear,10);assert.equal(c.fiCurrency,"NZD");});

 test("Australian salary forecast matches first paid simulation month in AUD",()=>{
  const p={...defaults,years:4,move:24,gap:6,base:142000,bonus:8500,auuplift:35,fx:1.1};
  const m=p.move+p.gap,expected=(p.base+p.bonus)*(1+growth.nzWage/100)**2*(1+p.auuplift/100)/p.fx;
  assert.ok(Math.abs(auGross(p,m)-expected)<1e-8);
  const result=simulateModel(p,routeDefs[2]);
  assert.ok(Math.abs(result.months[m].gross*12/p.fx-expected)<1e-6);
  assert.ok(Math.abs(auGross(p,m+12)-expected*(1+growth.auWage/100))<1e-8);
 });

test("money views and nominal exports share FX, preserve dates/flags and convert native AUD contribution limits once",async()=>{
 const {moneyScale,renderCash,renderAssetAnalytics}=await import("./site/view.mjs");
 const p={...defaults,years:2,fx:1.2,rmbfx:4,usdfx:.5,move:0,sellAU:0};
 const results=routeDefs.map(r=>simulateModel(p,r));
 for(const [currency,factor] of [["NZD",1],["AUD",1/p.fx],["RMB",4],["USD",.5]]){
  assert.ok(Math.abs(moneyScale(p,currency,true)(120000,5,10000)-12*factor/1.02**5)<1e-10);
  const e={cashVisuals:{}},detail={};
  renderCash(e,results,1,p,{currency,real:false});
  renderAssetAnalytics(detail,results[0],p,{currency,real:false,snapshotYear:0});
  assert.ok(e.cashVisuals.innerHTML.includes(currency+"/月"));
  assert.equal((e.cashVisuals.innerHTML.match(/<svg /g)??[]).length,2);
  assert.ok(detail.innerHTML.includes("万 "+currency));
  const initial=new Intl.NumberFormat("en-NZ",{minimumFractionDigits:1,maximumFractionDigits:1}).format(p.stock*factor/10000);
  assert.ok(detail.innerHTML.includes("IBKR / 股票 <b>"+initial+" · "));
  const [header,line]=monthlyCsv(results,p,currency).split("\n"),keys=header.split(","),values=line.split(",");
  const row=results[0].months[0];
  const val=k=>Number(values[keys.indexOf(k)]);
  assert.ok(Math.abs(val("gross_"+currency)-row.gross*factor)<.051);
  assert.ok(Math.abs(val("nccRemaining_"+currency)-row.nccRemaining*p.fx*factor)<.051);
  assert.equal(val("year"),Number(row.year.toFixed(1)));assert.equal(val("retired"),row.retired);
 }
});

test("global currency monetary inputs roundtrip without changing native storage", async()=>{
 const {monetaryInputs,displayInputValue,parseInputValue,inputMoneyFactor,groups,retirementFields}=await import("./site/parameters.mjs");
 const p={...defaults,chinaAsset:3212500,gift:200000,aptDutyOverride:-1};
 const labelled=[...groups.flatMap(g=>g[2]),...retirementFields].filter(([key,label])=>/NZD|AUD|RMB/.test(label)&&!["fx","rmbfx","usdfx","auuplift"].includes(key));
 assert.deepEqual(labelled.map(x=>x[0]).sort(),Object.keys(monetaryInputs).filter(k=>!Object.hasOwn(automaticParameters,k)&&!["rates","insurance","repair"].includes(k)).sort());
 for(const key of Object.keys(monetaryInputs))for(const cur of ["NZD","AUD","RMB","USD"]){
   const value=p[key];const shown=displayInputValue(key,value,p,cur);
   assert.equal(parseInputValue(key,shown,p,cur),value,key+" "+cur);
   if(value!==-1)assert.ok(Math.abs(Number(shown)-value*inputMoneyFactor(key,p,cur))<=.051);
 }
 assert.equal(parseInputValue("base","90000",p,"USD"),150000);
 assert.ok(Math.abs(parseInputValue("aptPrice","440000",p,"NZD")-400000)<1e-6);
 assert.equal(parseInputValue("chinaAsset","100",p,"RMB"),1000000);
 assert.equal(parseInputValue("fiLife","1500",p,"USD"),2500);
 assert.equal(parseInputValue("aptDutyOverride","-1",p,"RMB"),-1);
 assert.ok(Number.isNaN(parseInputValue("aptDutyOverride","-0.5",p,"RMB")));
 assert.equal(inputMoneyFactor("aptPrice",{...p,fx:null},"NZD"),null);
 assert.equal(displayInputValue("aptPrice",p.aptPrice,{...p,fx:null},"NZD"),"");
 assert.equal(inputMoneyFactor("aptPrice",{...p,fx:null},"AUD"),1);
 assert.equal(parseInputValue("base","",p,"USD"),null);
});

test("FX quotes, old caches and backups use two-decimal reference rates for actual model calculations",async()=>{
 const {parseFxQuote,readFxCache,fxCacheKey,applyFxQuote,anchorParameters,roundFxRate}=await import("./site/parameters.mjs");
 const raw={fx:1.22137,rmbfx:4.1567,usdfx:.6151,date:"2026-12-02",fetchedAt:1};
 const quote=parseFxQuote([["AUD",1/raw.fx],["CNY",raw.rmbfx],["USD",raw.usdfx]].map(([quote,rate])=>({base:"NZD",quote,rate,date:raw.date})),1);
 assert.deepEqual(quote,{...raw,fx:1.22,rmbfx:4.16,usdfx:.62});
 assert.equal(roundFxRate(1.005),1.01);
 const previous=Object.getOwnPropertyDescriptor(globalThis,"localStorage");
 try{
  Object.defineProperty(globalThis,"localStorage",{configurable:true,value:{getItem:k=>k===fxCacheKey?JSON.stringify(raw):null}});
  assert.deepEqual(readFxCache(),quote);
 }finally{if(previous)Object.defineProperty(globalThis,"localStorage",previous);else delete globalThis.localStorage;}
 const initial=anchorParameters({...defaults,stock:100000,ausuper:1000,move:0,sellAU:0,years:1},"AUD");
 const priced=applyFxQuote(initial,"AUD",raw);
 assert.deepEqual([priced.fx,priced.rmbfx,priced.usdfx],[1.22,4.16,.62]);
 assert.ok(Math.abs(priced.stock-initial.fxAnchor.values.stock*1.22)<1e-7);
 assert.deepEqual(priced.fxAnchor.values,initial.fxAnchor.values);
 const legacy={...initial,...raw};
 const migrated=mergeParameters(legacy,blankDefaults);
 assert.deepEqual([migrated.fx,migrated.rmbfx,migrated.usdfx],[1.22,4.16,.62]);
 assert.ok(Math.abs(migrated.stock-initial.fxAnchor.values.stock*1.22)<1e-7);
 const ready=calculationReadiness({...defaults,...raw,home:1400000,move:0,sellAU:0,years:1});
 assert.equal(ready.ready,true);
 const d=simulateModel(ready.parameters,routeDefs[3]);
 assert.equal(d.purchase.price,475800);
 assert.equal(calculationReadiness({...defaults,usdfx:.004}).ready,false);
});

test("latest FX quote preserves base inputs through repricing and base switch",async()=>{
 const {parseFxQuote,applyFxQuote,displayInputValue,recordMoneyEdit,anchorParameters,parseInputValue,validFxQuote,mergeParameters}=await import("./site/parameters.mjs");
 const q=(aud,cny,usd,date)=>parseFxQuote([["AUD",aud],["CNY",cny],["USD",usd]].map(([quote,rate])=>({base:"NZD",quote,rate,date})),1000);
 const p={...defaults,chinaAsset:4200000,aptPrice:400000,aptDutyOverride:-1};
 const a=applyFxQuote(p,"NZD",q(.9,4.2,.6,"2026-11-30"));
 const b=applyFxQuote(a,"NZD",q(.8,3.8,.5,"2026-12-01"));
 for(const key of Object.keys(a.fxAnchor.values))assert.equal(displayInputValue(key,a[key],a,"NZD"),displayInputValue(key,b[key],b,"NZD"),key);
 assert.equal(b.aptDutyOverride,-1);assert.equal(b.fx,1.25);
 assert.equal(Number(displayInputValue("base",b.base,b,"USD")),b.base*.5);
 assert.equal(Number(displayInputValue("chinaAsset",b.chinaAsset,b,"NZD")),100);
 recordMoneyEdit(b,"base",parseInputValue("base","150000",b,"NZD"),"150000","NZD","NZD");
 const c=applyFxQuote(b,"NZD",q(.7,3.5,.4,"2026-12-02"));
 assert.equal(displayInputValue("base",c.base,c,"NZD"),"150000");
 const switched=anchorParameters(c,"AUD"),next=applyFxQuote(switched,"AUD",q(.75,4,.55,"2026-12-03"));
 assert.equal(displayInputValue("base",switched.base,switched,"AUD"),displayInputValue("base",next.base,next,"AUD"));
 assert.deepEqual(mergeParameters(next,blankDefaults).fxAnchor,next.fxAnchor);
 assert.throws(()=>parseFxQuote([]));assert.equal(validFxQuote({...q(.8,3.8,.5,"2026-12-01"),fx:0}),false);
});

test("FX hidden from editable groups but required and retained for legacy backups",async()=>{
 const {groups,calculationReadiness,mergeParameters}=await import("./site/parameters.mjs");
 const keys=groups.flatMap(g=>g[2].map(f=>f[0]));
 for(const k of ["fx","rmbfx","usdfx"]){
  assert.ok(!keys.includes(k));
  assert.ok(calculationReadiness({...defaults,[k]:null}).missing.includes(k));
  assert.equal(mergeParameters({[k]:defaults[k]},blankDefaults)[k],defaults[k]);
 }
});

test("base input currency retains entered numbers while display currency remains independent",async()=>{
 const {setBaseCurrency,recordMoneyEdit,parseInputValue,displayInputValue,monetaryInputs,anchorParameters}=await import("./site/parameters.mjs");
 const p={...defaults,base:100000,chinaAsset:4200000,fiLife:1500,aptDutyOverride:-1,fx:1.25,rmbfx:4.2,usdfx:.6};
 let state={parameters:anchorParameters(p,"NZD"),views:normalizeViews({currency:"USD",baseCurrency:"NZD"},p)};
 const initial=Object.fromEntries(Object.keys(monetaryInputs).map(k=>[k,displayInputValue(k,state.parameters[k],state.parameters,state.views.baseCurrency)]));
 for(const currency of ["NZD","AUD","RMB","USD"]){
   state.views=normalizeViews({currency},state.parameters,state.views);
   for(const k of Object.keys(initial))assert.equal(displayInputValue(k,state.parameters[k],state.parameters,state.views.baseCurrency),initial[k]);
 }
 state=setBaseCurrency(state,"AUD");
 assert.equal(state.views.currency,"USD");assert.equal(state.parameters.base,125000);
 assert.equal(displayInputValue("base",state.parameters.base,state.parameters,state.views.baseCurrency),"100000");
 assert.equal(displayInputValue("fiLife",state.parameters.fiLife,state.parameters,state.views.baseCurrency),"1500");
 recordMoneyEdit(state.parameters,"base",parseInputValue("base","88000",state.parameters,"AUD"),"88000","AUD","AUD");
 assert.equal(state.parameters.base,110000);
 assert.equal(state.parameters.fxAnchor.values.base,88000);
 state=setBaseCurrency(state,"NZD");
 assert.equal(displayInputValue("base",state.parameters.base,state.parameters,"NZD"),"88000");
 const unanchored={...p};recordMoneyEdit(unanchored,"base",110000,"110000","NZD","NZD");
 assert.equal(unanchored.fxAnchor.values.base,110000);
});

test("switching all input currencies preserves exact anchors, empty fields, zeros, non-money and fixed AUD assumptions",async()=>{
 const {setBaseCurrency,anchorParameters,displayInputValue,applyFxQuote,monetaryInputs}=await import("./site/parameters.mjs");
 const p={...defaults,base:123456.789,chinaAsset:3212500,cash:0,ks:null,fiLife:1500.125};
 const baseline={...p},baselineViews={...viewDefaults};
 let state={parameters:anchorParameters(p,"NZD"),views:normalizeViews({currency:"USD"},p),baseline,baselineViews};
 const initialState=state,original=structuredClone(state),values={...state.parameters.fxAnchor.values};
 const editable=Object.keys(monetaryInputs).filter(k=>!Object.hasOwn(automaticParameters,k));
 const displays=Object.fromEntries(editable.map(k=>[k,displayInputValue(k,p[k],state.parameters,"NZD")]));
 for(const base of ["AUD","RMB","USD","NZD","AUD"]){
  state=setBaseCurrency(state,base);
  assert.deepEqual(state.parameters.fxAnchor.values,values);
  for(const k of editable)assert.equal(displayInputValue(k,state.parameters[k],state.parameters,base),displays[k],k);
  for(const k of ["years","rate","auuplift","return","pensionReturn"])assert.equal(state.parameters[k],p[k]);
  assert.equal(state.parameters.ks,null);assert.equal(state.parameters.cash,0);
  assert.equal(state.views.currency,"USD");assert.equal(state.baseline,baseline);assert.equal(state.baselineViews,baselineViews);
  for(const [k,v] of Object.entries(automaticParameters))assert.equal(state.parameters[k],v,k);
  const restored=importSettings(serializeSettings(state),state);
  assert.deepEqual(restored,state);
 }
 assert.deepEqual(initialState,original);
 const quote={fx:1.25,rmbfx:4,usdfx:.5,date:"2026-12-02",fetchedAt:1};
 const refreshed=applyFxQuote(state.parameters,"AUD",quote);
 for(const k of editable)assert.equal(displayInputValue(k,refreshed[k],refreshed,"AUD"),displays[k],k);
 assert.equal(refreshed.base,154320.98625);
 assert.equal(setBaseCurrency(state,"AUD"),state);
 assert.equal(setBaseCurrency(state,"EUR"),state);
});

test("base changes defer missing cross-rates and reject out-of-range conversions atomically",async()=>{
 const {setBaseCurrency,anchorParameters,applyFxQuote,displayInputValue}=await import("./site/parameters.mjs");
 const p={...blankDefaults,stock:123.456,cash:0,fx:null};
 const state={parameters:anchorParameters(p,"NZD"),views:{...viewDefaults}};
 const next=setBaseCurrency(state,"AUD");
 assert.equal(displayInputValue("stock",next.parameters.stock,next.parameters,"AUD"),"123.5");
 assert.equal(next.parameters.stock,123.456);
 const filled=applyFxQuote(next.parameters,"AUD",{fx:1.25,rmbfx:4,usdfx:.5,date:"2026-12-02",fetchedAt:1});
 assert.equal(filled.stock,154.32);assert.equal(filled.cash,0);
 const large={parameters:anchorParameters({...defaults,stock:1e12,usdfx:.001},"NZD"),views:{...viewDefaults}};
 const original=structuredClone(large);
 assert.throws(()=>setBaseCurrency(large,"USD"),/outside allowed range/);
 assert.deepEqual(large,original);
});

test("one decimal display preserves exact monetary and percentage inputs, even after unchanged edits",async()=>{
 const {displayInputValue,parseInputValue,recordMoneyEdit,anchorParameters}=await import("./site/parameters.mjs");
 const p=anchorParameters({...defaults,chinaAsset:3212500,rate:4.895,fx:1.123456},"RMB");
 const shown=displayInputValue("chinaAsset",p.chinaAsset,p,"RMB");
 assert.equal(shown,"321.3");
 const old=p.fxAnchor.values.chinaAsset;
 recordMoneyEdit(p,"chinaAsset",parseInputValue("chinaAsset",shown,p,"RMB"),shown,"RMB","RMB");
 assert.equal(p.chinaAsset,3212500);assert.equal(p.fxAnchor.values.chinaAsset,old);
 assert.equal(displayInputValue("rate",p.rate,p,"RMB"),"4.9");
 assert.equal(parseInputValue("rate","4.9",p,"RMB"),4.895);
 assert.equal(parseInputValue("rate","5.1",p,"RMB"),5.1);
 assert.equal(p.fx,1.123456);
});


test("fresh four-route comparison needs only independent decisions; optional zeroes and contracts survive",()=>{
 const fresh={...blankDefaults,fx:1.1,rmbfx:4.2,usdfx:.6};
 const keys=calculationReadiness(fresh).missing;
 assert.equal(keys.length,20);
 const manual=Object.fromEntries(keys.map(k=>[k,k==="holdingCost"?7500:defaults[k]]));
 const draft={...fresh,...manual};
 const ready=calculationReadiness(draft);
 assert.equal(ready.ready,true);
 const p=ready.parameters;
 assert.deepEqual([p.sellNZ,p.sellAU,p.auEmployer,p.return,p.pensionReturn],[draft.move,draft.move,12,defaults.return,defaults.return]);
 assert.equal(p.cash+p.bonus+p.gift+p.other+p.ausuper,0);
 for(const route of routeDefs)assert.ok(Number.isFinite(simulateModel(p,route).annual.at(-1).total));
 const changed=calculationReadiness({...draft,move:7,return:4,sellNZ:0,pensionReturn:0,auEmployer:15,bonus:1});
 assert.deepEqual([changed.parameters.sellNZ,changed.parameters.sellAU,changed.parameters.pensionReturn,changed.parameters.auEmployer,changed.parameters.nzBonusBasis],[0,7,0,12,100]);
 assert.equal(calculationReadiness({...draft,start:2020}).parameters.auEmployer,12);
 assert.equal(mergeParameters({...draft,auEmployer:20},draft).auEmployer,12);
 const paidOff=calculationReadiness({...draft,loan:0,rate:null,pay:null,freq:null});
 assert.equal(paidOff.ready,true);
 assert.deepEqual([paidOff.parameters.rate,paidOff.parameters.pay,paidOff.parameters.freq],[0,0,12]);
 assert.ok(simulateModel(paidOff.parameters,routeDefs[0]).months.every(m=>m.mortgage===0));
 assert.ok(calculationReadiness({...draft,loan:1,rate:null}).missing.includes("rate"));
});

test("holding-cost total reproduces all four legacy routes, replaces components once and preserves the baseline",async()=>{
 const {recordMoneyEdit,anchorParameters,setBaseCurrency}=await import("./site/parameters.mjs");
 const legacy=anchorParameters({...defaults,years:3},"NZD");
 const original=calculationReadiness(legacy).parameters;
 const current={...legacy};
 recordMoneyEdit(current,"holdingCost",7500,"7500","NZD","NZD");
 const converted=calculationReadiness(current).parameters;
 for(const route of routeDefs)assert.deepEqual(simulateModel(original,route).annual,simulateModel(converted,route).annual);
 assert.equal(legacy.rates,3500);assert.equal(legacy.fxAnchor.values.rates,3500);
 assert.equal(current.rates,null);assert.equal(current.fxAnchor.values.rates,undefined);
 const state=setBaseCurrency({parameters:current,baseline:legacy,views:viewDefaults,baselineViews:viewDefaults},"AUD");
 assert.equal(state.parameters.holdingCost,7500*current.fx);
 const restored=importSettings(serializeSettings(state),state);
 assert.equal(calculationReadiness(restored.baseline).parameters.holdingCost,7500);
 assert.equal(restored.parameters.holdingCost,state.parameters.holdingCost);
 assert.ok(calculationReadiness({...legacy,repair:null}).missing.includes("holdingCost"));
 recordMoneyEdit(current,"holdingCost",0,"0","NZD","NZD");
 assert.equal(simulateModel(calculationReadiness(current).parameters,routeDefs[0]).months[0].propertyCost,0);
});

test("optional retirement spending follows residence after resignation, including move month and explicit zero",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const draft={...defaults,fiRoute:2,fiWorkYears:0,fiYears:2,move:6,fiLife:null,nzLife:1100,auLife:1400,fx:1.2};
 const ready=calculationReadiness(draft,{retirement:true});
 assert.equal(ready.ready,true);
 const rows=simulateRetirement(ready.parameters).months;
 assert.equal(rows[5].life,1100);assert.equal(rows[6].life,1680);
 assert.equal(rows[12].life,1680*1.02);
 for(const budget of [0,1200])assert.equal(simulateRetirement({...ready.parameters,fiLife:budget}).months[6].life,budget);
});

test("retirement balances and cash flows reconcile using KiwiSaver and AU Super only",()=>{
 const p={...defaults,years:2,move:3,ks:20000,ausuper:4000,fx:1.12,investmentTax:0};
 for(const r of routeDefs){const {annual,months}=simulate(p,r);for(const row of [...annual,...months]){assert.ok(Math.abs(row.total-(row.stock+row.housingCash+row.ks+row.au+row.home+(row.china??0)-row.debt-row.short))<1e-6);assert.ok(Number.isFinite(row.ks)&&Number.isFinite(row.au));}assert.equal(months[3].kiwiToSuper,r.au?months[2].ks:0);}
});

test("negative NZ property growth survives validation and backup; compounds until each route sells", async()=>{
 const {parseInputValue}=await import("./site/parameters.mjs");
 for(const value of [-30,-5.5,-1,0,30]){
  assert.equal(parseInputValue("housegrowth",String(value),defaults,"NZD"),value);
  assert.equal(validValue("housegrowth",value),true);
  const p=calculationReadiness({...defaults,home:1800000,housegrowth:value,years:3,sellNZ:12,sellAU:18,move:18}).parameters;
  const state={parameters:p,baseline:null,views:viewDefaults,baselineViews:null};
  assert.equal(calculationReadiness(p).ready,true);
  assert.equal(importSettings(serializeSettings(state),state).parameters.housegrowth,value);
  const [a,b,c,d]=routeDefs.map(r=>simulateModel(p,r));
  const expected=months=>p.home*(1+value/100)**(months/12);
  for(const row of a.annual)assert.ok(Math.abs(row.home-expected(row.year*12))<1e-6);
  for(const r of [b,c,d]){
   assert.ok(Math.abs(r.sale.home-expected(r.sale.month))<1e-6);
   assert.ok(Math.abs(r.sale.proceeds-(r.sale.home-r.sale.debt-p.saleFixed-r.sale.home*p.salePct/100))<1e-6);
  }
  assert.ok(Math.abs(d.annual.at(-1).home-p.aptPrice*p.fx)<1e-6,"AU apartment growth remains independent");
 }
 for(const draft of ["-","+","abc","0x10"," "])assert.ok(Number.isNaN(parseInputValue("housegrowth",draft,defaults,"NZD")));
 for(const invalid of [-30.1,30.1])assert.equal(validValue("housegrowth",invalid),false);
 assert.equal(parseInputValue("housegrowth","",defaults,"NZD"),null);
});

test("tax comparison reconciles monthly investment taxes and respects year and currency",async()=>{
 const {taxComparisonData}=await import("./site/view.mjs");
 const p={...defaults,years:2};
 const routes=routeDefs.map(r=>simulateModel(p,r));
 const opts={currency:"NZD",real:false,snapshotYear:2};
 const data=taxComparisonData(routes,p,opts);
 for(let i=0;i<routes.length;i++){
  assert.ok(Math.abs(data[i].investment[2]*10000-routes[i].annual[2].cumInvestmentTax)<1e-6);
  assert.ok(taxComparisonData(routes,p,{...opts,snapshotYear:0})[i].totals.every(v=>v===0));
  assert.ok(Math.abs(taxComparisonData(routes,p,{...opts,currency:"AUD"})[i].investment[2]*p.fx-data[i].investment[2])<1e-8);
 }
});

test("AU routes do not sell to fund costs before resignation, even with a taxable gain",()=>{
 const p={...defaults,home:900000,loan:0,move:0,sellAU:0,years:2,
   stock:500000,return:10,dividendYield:0,base:0,bonus:0,auLife:15000,auCitizenshipMonths:0,investmentTax:1};
 for(const route of routeDefs.slice(2)){
  const r=simulateModel(p,route);
  assert.ok(r.months.every(row=>row.withdrawal===0&&row.ibkrTax===0&&row.dca===0));
  assert.ok(r.months[0].short>0);
  assert.ok(r.months.at(-1).stock>r.months[0].stock);
 }
});

test("ten-year work plan starts monthly retirement sales for RMB 20,000 plus actual tax and housing",async()=>{
 const {simulateRetirement,annualInflation}=await import("./site/model.mjs");
 const {parseInputValue}=await import("./site/parameters.mjs");
 const input={...defaults,fiRoute:2,fiWorkYears:10,fiYears:10,home:0,loan:0,saleFixed:0,
  stock:1200000,move:0,sellAU:0,return:9,base:100000,bonus:0,auSacrifice:0,auNcc:0,
  dividendYield:0,investmentTax:1,auCitizenshipMonths:48,fx:1,rmbfx:4};
 const fiLife=parseInputValue("fiLife","20000",input,"RMB");
 assert.equal(fiLife*input.rmbfx,20000);
 const r=simulateRetirement({...input,fiLife});
 assert.equal(r.retirementMonth,120);
 assert.equal(r.months.length,120);
 assert.equal(r.annual[0].year,0);
 assert.equal(r.annual[0].withdrawal,0);
 assert.ok(r.months.every(m=>m.retired===1&&m.net===0&&m.withdrawal>0));
 assert.ok(Math.abs(r.months[0].life*4-20000*(1+annualInflation/100)**10)<1e-7);
 for(const m of r.months){
   assert.ok(m.ibkrTax>0);
   assert.ok(Math.abs(m.withdrawal-(m.life+m.ownRent+m.ibkrTax))<1e-6);
   assert.equal(m.short,0);
 }
 const noTax=simulateRetirement({...input,fiLife,investmentTax:0});
 assert.equal(noTax.months[0].ibkrTax,0);
 assert.ok(Math.abs(r.months[0].withdrawal-noTax.months[0].withdrawal-r.months[0].ibkrTax)<1e-6);
});

test("temporary residency automatically uses the four-year earliest citizenship scenario and rebases",()=>{
 const raw={...defaults,auCitizenshipMonths:null,move:2,years:7};
 const ready=calculationReadiness(raw);
 assert.equal(ready.parameters.auCitizenshipMonths,48);
 const p=calculationReadiness({...raw,auCitizenshipMonths:55}).parameters;
 const r=simulateModel(p,routeDefs[2]);
 assert.equal(p.auCitizenshipMonths,48);
 assert.equal(r.citizenshipMonth,50);
 assert.equal(r.months[49].auTaxable,0);
 assert.equal(r.months[50].auTaxable,1);
 assert.equal(r.months[50].auTaxBasisReset,r.months[49].stock);
 assert.equal(mergeParameters({auCitizenshipMonths:120},defaults).auCitizenshipMonths,48);
});

test("retirement consumes dividend cash before selling shares; no double counted return",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const p={...defaults,fiRoute:2,fiWorkYears:0,fiYears:1,currentAge:40,move:0,sellAU:0,home:0,loan:0,saleFixed:0,stock:1000000,cash:0,ks:0,ausuper:0,gift:0,auRent:0,fiLife:1200,return:6,dividendYield:4,fx:1,rmbfx:4,auCitizenshipMonths:0,investmentTax:1};
 const first=simulateRetirement(p).months[0];
 assert.equal(first.withdrawal,0);
 assert.ok(Math.abs(first.dividendCash-1000000*.04/12)<1e-8);
 assert.ok(first.ibkrTax>0);
 const after=1000000*(1.06**(1/12))-first.life-first.ibkrTax;
 assert.ok(Math.abs(first.stock-after)<1e-6);
 const need=simulateRetirement({...p,fiLife:5000}).months[0];
 assert.ok(need.withdrawal>0);
 assert.ok(Math.abs(need.withdrawal+need.dividendCash-need.life-need.ibkrTax)<1e-7);
 const zeroReturn=simulateRetirement({...p,return:0,investmentTax:0}).months[0];
 assert.ok(Math.abs(zeroReturn.stock-998800)<1e-7);
});

test("Retired AU can access Super from 60, while working routes keep accumulating; excess remains taxable",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const {pensionDrawRate,pensionTransferCap}=await import("./site/investment.mjs");
 const p={...defaults,years:2,fiRoute:2,fiWorkYears:0,fiYears:2,currentAge:59,move:0,sellAU:0,home:0,loan:0,saleFixed:0,stock:0,cash:0,ks:0,ausuper:1000000,gift:0,base:0,bonus:0,auRent:0,fiLife:1000,return:0,pensionReturn:4,dividendYield:4,fx:1,auCitizenshipMonths:0,investmentTax:1};
 const r=simulateRetirement(p);
 assert.ok(r.months.slice(0,12).every(m=>m.auPension===0&&m.superPension===0&&m.superTax>0));
 assert.ok(r.months[12].auPension>0&&r.months[12].superPension>0);
 assert.equal(r.months[12].superTax,0);
 assert.equal(r.months[12].withdrawal,0);
 const above=simulateRetirement({...p,currentAge:65,ausuper:3000000}).months[0];
 assert.ok(Math.abs(above.superTax-450)<1e-7);
 assert.ok(Math.abs(above.superPension-8750)<1e-7);
 assert.ok(Math.abs(above.au-above.auPension-above.auAccumulation)<1e-7);
 assert.equal(pensionTransferCap(2026,1),2100000);
 assert.ok(pensionTransferCap(2046,1)>2100000);
 assert.deepEqual([60,65,75,80,85,90,95].map(pensionDrawRate),[.04,.05,.06,.07,.09,.11,.14]);
 const working=simulateModel({...p,years:2,currentAge:64},routeDefs[2]);
 assert.ok(working.months.slice(0,12).every(m=>m.superPension===0));
 assert.ok(working.months.every(m=>m.superPension===0&&m.auPension===0));
});

test("only IBKR provides capital for early retirement; eligible Super covers additional living and income tax first",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const p={...defaults,fiRoute:2,fiWorkYears:0,fiYears:2,currentAge:59,move:0,sellAU:0,home:0,loan:0,saleFixed:0,
 stock:200000,cash:0,ks:0,ausuper:500000,base:0,bonus:0,gift:0,auRent:0,fiLife:4000,return:0,pensionReturn:0,dividendYield:0,fx:1,auCitizenshipMonths:0,investmentTax:1};
 const r=simulateRetirement(p);
 assert.ok(r.months.slice(0,12).every(m=>m.superPension===0&&m.withdrawal>0));
 const eligible=r.months[12];
 assert.equal(eligible.withdrawal,0);
 assert.ok(Math.abs(eligible.superPension-eligible.life-eligible.ibkrTax)<1e-7);
 assert.equal(eligible.short,0);
 const excess=simulateRetirement({...p,currentAge:65,fiLife:2200000,ausuper:3000000}).months[0];
 assert.equal(excess.withdrawal,0);
 assert.ok(excess.auPension<=1e-7);
 assert.ok(Math.abs(excess.superPension-2200000)<1e-7);
 assert.ok(Math.abs(excess.au-800000)<1e-6);
 const growth=simulateRetirement({...p,currentAge:65,fiLife:2200000,ausuper:3000000,pensionReturn:12}).months[0];
 assert.equal(growth.withdrawal,0);
 assert.ok(growth.superTax>0);
 assert.ok(Math.abs(growth.superPension-2200000)<1e-6);
 assert.ok(Math.abs(growth.au-(3000000*1.12**(1/12)-growth.superPension-growth.superTax))<1e-6);
});

test("optional Super dividend yield follows IBKR, accepts zero, and changes only Super tax and basis",async()=>{
 const p={...defaults,years:1,move:0,sellAU:0,fx:1,stock:300000,ks:0,ausuper:100000,
  home:0,loan:0,base:0,bonus:0,gift:0,auRent:0,auLife:0,return:8,pensionReturn:8,dividendYield:2,investmentTax:1};
 const ready=calculationReadiness(p);
 assert.equal(ready.ready,true);
 assert.equal(ready.parameters.superDividendYield,2);
 assert.equal(calculationReadiness({...p,dividendYield:3}).parameters.superDividendYield,3);
 assert.equal(calculationReadiness({...p,superDividendYield:0}).parameters.superDividendYield,0);
 assert.equal(validValue("superDividendYield",-1),false);
 assert.equal(validValue("superDividendYield",31),false);
 for(const route of routeDefs.slice(2)){
  const follow=simulateModel(p,route).months[0];
  const zero=simulateModel({...p,superDividendYield:0},route).months[0];
  const high=simulateModel({...p,superDividendYield:4},route).months[0];
  // Dividend tax is funded by a proportional Super disposal, including
  // the realized gain on that disposal at this model's long-term fund rate.
  const grown=100000*1.08**(1/12);
  const grossTax=dy=>100000*dy/100/12*.15/(1-.10*Math.max(0,(grown-100000-100000*dy/100/12)/grown));
  assert.ok(Math.abs(follow.superTax-grossTax(2))<1e-7);
  assert.equal(zero.superTax,0);
  assert.ok(Math.abs(high.superTax-grossTax(4))<1e-7);
  assert.equal(zero.ibkrTax,follow.ibkrTax);
  assert.equal(high.ibkrTax,follow.ibkrTax);
  assert.ok(Math.abs(zero.au-high.au-grossTax(4))<1e-7);
 }
 for(const route of routeDefs.slice(0,2)){
  // No Australian Super in a NZ-only route fixture.
  const nz={...p,ausuper:0,ks:100000};
  assert.deepEqual(simulateModel(nz,route),simulateModel({...nz,superDividendYield:4},route));
 }
 const {simulateRetirement}=await import("./site/model.mjs");
 const fi={...p,fiRoute:2,fiWorkYears:0,fiYears:1,fiLife:0,currentAge:65};
 assert.equal(simulateRetirement({...fi,superDividendYield:4}).months[0].superTax,0);
 const old={...p};delete old.superDividendYield;
 const oldState=importSettings(old,{parameters:blankDefaults,baseline:null,views:viewDefaults});
 assert.equal(oldState.parameters.superDividendYield,null);
 for(const value of [0,4,null]){
  const state={...oldState,parameters:mergeParameters({superDividendYield:value},oldState.parameters)};
  assert.equal(importSettings(serializeSettings(state),oldState).parameters.superDividendYield,value);
 }
});

test("liquid wealth includes Super only when it is legally unlocked, without changing net assets",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const p={...defaults,fiRoute:2,fiWorkYears:0,fiYears:2,currentAge:59,move:0,sellAU:0,fx:1,stock:200000,ks:0,ausuper:500000,home:0,loan:0,base:0,bonus:0,gift:0,auRent:0,fiLife:1000,return:0,pensionReturn:0,dividendYield:0};
 const run=simulateRetirement(p);
 const check=(row,unlocked)=>{
  const liquid=row.stock+row.housingCash-row.short+(unlocked?row.au:0);
  assert.ok(Math.abs(row.liquid-liquid)<1e-7);
  assert.ok(Math.abs(row.total-(row.stock+row.housingCash+row.au+row.ks+row.home+row.china-row.debt-row.short))<1e-7);
 };
 check(run.annual[0],false);
 run.months.forEach((m,i)=>check(m,i>=11));
 check(simulateRetirement({...p,currentAge:60}).annual[0],true);
 const working=simulateModel({...p,years:2,currentAge:64},routeDefs[2]);
 check(working.annual[0],false);
 check(working.annual[1],true);
 check(working.annual[2],true);
 assert.ok(working.months.every(m=>m.superPension===0));
 const house=simulateModel({...p,years:1,currentAge:65,home:800000,loan:300000},routeDefs[0]).annual[0];
 check(house,true);assert.equal(house.total-house.liquid,500000);
});

test("Super accumulation investment tax is separate from annual Division 296 and both reconcile cumulative tax",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const p={...defaults,fiRoute:2,fiWorkYears:0,fiYears:2,currentAge:65,move:0,sellAU:0,fx:1,
 stock:100000,ks:0,ausuper:6000000,home:0,loan:0,base:0,bonus:0,gift:0,auRent:0,fiLife:1000,
 return:4,pensionReturn:4,dividendYield:2,superDividendYield:4};
 const run=simulateRetirement(p);
 let prior=0;
 for(const m of run.months){
   assert.ok(m.superTax>=0);
   assert.ok(Math.abs(m.cumInvestmentTax-prior-m.superTax-m.div296-m.ibkrTax-m.nzPensionTax)<1e-6);
   prior=m.cumInvestmentTax;
 }
 assert.ok(run.months[0].superTax>0);
 assert.ok(run.months.some(m=>m.div296>0));
 assert.ok(run.months.every((m,i)=>i%12===5||m.div296===0));
});

test("retirement fiscal tax is charged in June and reconciles nominal and real investment taxes",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const {moneyScale}=await import("./site/view.mjs");
 const p={...defaults,fiRoute:2,fiWorkYears:0,fiYears:2,currentAge:59,move:0,sellAU:0,fx:1,
 stock:100000,ks:0,ausuper:6000000,home:0,loan:0,base:0,bonus:0,gift:0,auRent:0,fiLife:1000,
 return:4,pensionReturn:4,dividendYield:2,superDividendYield:4};
 const {months}=simulateRetirement(p);
 assert.equal(months.length,24);
 assert.ok(months[5].div296>0&&months[17].div296>0);
 assert.ok(months.every((m,i)=>i%12===5||m.div296===0));
 for(const real of [false,true]){
  const scale=moneyScale(p,"NZD",real);
  let prior=0,actual=0,expected=0;
  for(const m of months){
   actual+=scale(m.cumInvestmentTax-prior,m.year);
   expected+=scale(m.superTax+m.div296+m.ibkrTax+m.nzPensionTax,m.year);
   prior=m.cumInvestmentTax;
   assert.ok(Math.abs(actual-expected)<1e-6);
  }
 }
});

test("retirement cumulative salary tax stops exactly when the configured work period ends",async()=>{
 const {simulateRetirement}=await import("./site/model.mjs");
 const {taxComparisonData}=await import("./site/view.mjs");
 const p={...defaults,base:135000,bonus:4000,fiWorkYears:5,fiYears:7,fiLife:1200};
 const routes=routeDefs.map((r,i)=>({...r,months:simulateRetirement({...p,fiRoute:i}).fullMonths}));
 const options={currency:"NZD",real:true,snapshotYear:5};
 const before=taxComparisonData(routes,p,{...options,snapshotYear:4});
 const at=taxComparisonData(routes,p,options);
 const after=taxComparisonData(routes,p,{...options,snapshotYear:10});
 for(const [i,r] of routes.entries()){
   assert.ok(at[i].totals[0]>before[i].totals[0]);
   assert.equal(after[i].totals[0],at[i].totals[0]);
   assert.ok(r.months.slice(60).every(m=>m.tax===0));
 }
});

test("NZ ESCT uses last April–March earnings and only changes on April 1",()=>{
  // Independent monthly ledger for uninterrupted NZ employment, including the
  // pre-origin baseline estimate. Cross all four current ESCT rate boundaries.
  for(const base of [17500,60500,88500,203500]){
    const p={...defaults,start:2025,years:4,base,bonus:0,ksEmployer:5,ksEmp:3,
      move:48,sellNZ:48,sellAU:48,investmentTax:0};
    for(const route of routeDefs){
      const rows=simulateModel(p,route).months;
      for(let m=0;m<48;m++){
        const fyStart=m-(m+9)%12;
        let previous=0;
        for(let i=fyStart-12;i<fyStart;i++)
          previous+=base*1.0339**Math.max(0,Math.floor(i/12))*1.05/12;
        const esct=previous<=18720?.105:previous<=64200?.175:previous<=93720?.30:previous<=216000?.33:.39;
        const row=rows[m];
        assert.ok(Math.abs(row.kiwiIn-(row.employee+row.employer*(1-esct)))<1e-7,
          "route "+route.id+" month "+m+" base "+base+" expected ESCT "+esct);
      }
    }
  }
});

test("statutory employer super uses quarterly maxima before July 2026 and rounded annual maximum afterwards",()=>{
 const p={...defaults,start:2025,years:3,fx:1,base:400000,bonus:0,auuplift:0,ks:0,ausuper:600000,auRent:0,auLife:0,investmentTax:0};
 for(const route of routeDefs.slice(2)) for(const move of [0,1,2,3,4,5,6,9]){
  const rows=simulateModel({...p,move,sellAU:move},route).months;
  let key=null,used=0;
  for(let m=move;m<rows.length;m++){
   const fy=2026+Math.floor(m/12)-(m%12<6?1:0);
   const period=fy<2026?Math.floor(m/3):fy;
   if(key!==period){key=period;used=0;}
   const max=fy<2026?62500:270830;
   const earnings=Math.min(rows[m].gross,Math.max(0,max-used));
   used+=earnings;
   assert.ok(Math.abs(rows[m].employer-earnings*.12)<1e-6);
   assert.ok(rows[m].ccUsed<=rows[m].ccFiscalCap+1e-6);
  }
 }
 assert.equal(taxPolicy(p,5).sgQuarterly,true);
 assert.equal(taxPolicy(p,6).sgQuarterly,false);
 assert.equal(taxPolicy(p,6).sgBase,270830);
});

test("Australian resident LITO offsets income tax only and historical Medicare thresholds follow fiscal years",()=>{
  const expected=(income,low,med)=>{
    const ordinary=low*Math.max(0,Math.min(income,45000)-18200)+.3*Math.max(0,Math.min(income,135000)-45000)+.37*Math.max(0,Math.min(income,190000)-135000)+.45*Math.max(0,income-190000);
    const rebate=income<=37500?700:income<=45000?700-.05*(income-37500):Math.max(0,325-.015*(income-45000));
    return Math.max(0,ordinary-rebate)+Math.min(income*.02,Math.max(0,income-med)*.1);
  };
  for(const [start,low,med] of [[2024,.16,27222],[2025,.16,28011],[2026,.15,28011],[2027,.14,28011]]){
    const p=taxPolicy({...defaults,start:start-1,officialTax:1,hospitalCover:1},6);
    for(const income of [0,10000,18200,18201,med-1,med,med+1,med*1.25,37500,37501,45000,45001,66666,66667,66668,70000,200000]){
      assert.ok(Math.abs(p.auIncome(income)-expected(income,low,med))<1e-7);
    }
  }
  for(const route of routeDefs.slice(2)){
    const p={...defaults,base:45000,bonus:0,fx:1,auuplift:0,move:0,sellAU:0,years:2,start:2026,auSacrifice:0,hospitalCover:1,investmentTax:0};
    const rows=simulateModel(p,route).months;
    for(const row of rows.slice(0,6))assert.ok(Math.abs(row.tax-(4020-325+900)/12)<1e-7);
  }
});

test("Retirement-phase cap follows the Australian fiscal year, not the plan origin",async()=>{
 const {pensionTransferCap}=await import("./site/investment.mjs");
 const {simulateRetirement}=await import("./site/model.mjs");
 for (const [fy,cap] of [[2016,Infinity],[2017,1600000],[2020,1600000],[2021,1700000],[2022,1700000],[2023,1900000],[2024,1900000],[2025,2000000],[2026,2100000],[2027,2100000],[2028,2100000],[2029,2200000]]) {
   assert.equal(pensionTransferCap(fy,1),cap);
   assert.equal(pensionTransferCap(fy,1.2),cap*1.2);
 }
 assert.equal(pensionTransferCap(2030,1,0),2100000);
 assert.equal(pensionTransferCap(2030,1,4),2400000);
 const p={...defaults,fiRoute:2,fiWorkYears:0,fiYears:1,currentAge:65,move:0,sellAU:0,
  home:0,loan:0,saleFixed:0,stock:0,cash:0,ks:0,ausuper:3000000,base:0,bonus:0,
  gift:0,auRent:0,fiLife:0,return:0,pensionReturn:0,dividendYield:0,superDividendYield:0,
  fx:1,auCitizenshipMonths:0,investmentTax:0,inflation:2};
 for(const [start,cap] of [[2024,1900000],[2025,2000000],[2026,2100000],[2029,2200000]]) {
   const row=simulateRetirement({...p,start}).months[0];
   assert.ok(Math.abs(row.auPension+row.superPension-cap)<1e-7);
   assert.ok(Math.abs(row.auAccumulation-(p.ausuper-cap))<1e-7);
 }
});

test("Division 296 follows the first-year closing balance, indexed thresholds and statutory percentage rounding",async()=>{
 const {division296}=await import("./site/investment.mjs");
 const {simulateRetirement}=await import("./site/model.mjs");
 assert.equal(division296(100000,5000000,2000000,1,2025),0);
 assert.equal(division296(100000,5000000,2000000,1,2026),0);
 assert.equal(division296(100000,5000000,2000000,1,2027,0),6000);
 assert.equal(division296(100000,3100000,3100000,1,2029,2),0);
 assert.equal(division296(100000,10010000,10010000,1,2026),10514.5);
 assert.equal(division296(-100000,12000000,12000000,1,2026),0);
 assert.ok(Math.abs(division296(120000,12012000,12012000,1.2,2026)-12617.4)<1e-8);
 const p={...defaults,start:2025,fiRoute:2,fiWorkYears:0,fiYears:2,currentAge:65,move:0,sellAU:0,
  home:0,loan:0,saleFixed:0,stock:0,cash:0,ks:0,ausuper:5000000,base:0,bonus:0,gift:0,auRent:0,
  fiLife:150000,return:0,pensionReturn:3,dividendYield:0,superDividendYield:3,fx:1,
  auCitizenshipMonths:0,investmentTax:1,inflation:0};
 const rows=simulateRetirement(p).months;
 assert.ok(rows[5].au>3000000);
 assert.ok(rows[17].au<3000000);
 assert.equal(rows[17].div296,0);
});

test("Division 293 uses actual fiscal-year contributions and income, not monthly annualisation",()=>{
 const p={...defaults, stock:0,cash:0,ks:0,ausuper:0,home:0,loan:0,base:300000,bonus:0,auuplift:0,auEmployer:12,auSacrifice:0,fx:1,move:3,years:2,investmentTax:0,officialTax:1};
 const rows=simulate(p,routeDefs[2]).months;
 assert.equal(rows.slice(3,6).reduce((s,r)=>s+r.division293,0),0);
 for(const window of [rows.slice(6,18),rows.slice(18,24)]){
  const eligible=window.reduce((s,r)=>s+r.employer,0), gross=window.reduce((s,r)=>s+r.gross,0);
  assert.ok(Math.abs(window.reduce((s,r)=>s+r.division293,0)-.15*Math.min(eligible,Math.max(0,gross+eligible-250000)))<1e-7);
 }
});

test("Division 293 fiscal ledger matches independent cumulative formula across uneven pay and investment income",()=>{
 for(const wage of [0,180000,249000,251000,300000,500000])
 for(const cc of [0,15000,32500,60000])
 for(const employed of [0,1,3,6,9,12])
 for(const investment of [0,10000,100000])
 for(const rate of [10,15]){
  const tracker=createDivision293Tracker();
  let income=0,contribution=0,employer=0,paid=0,employerPaid=0;
  for(let month=0;month<12;month++){
   const w=month<employed?wage/12:0,c=month<employed?cc/12:0;
   const inv=month===11?investment:0,e=c*.65;
   income+=Math.max(0,w-c*.35)+inv;contribution+=c;employer+=e;
   const actual=tracker.add(2026,Math.max(0,w-c*.35)+inv,c,e,250000,rate);
   paid+=actual.delta;employerPaid+=actual.employerDelta;
   const excess=Math.max(0,income+contribution-250000);
   assert.ok(Math.abs(paid-Math.min(contribution,excess)*rate/100)<1e-7);
   assert.ok(Math.abs(employerPaid-Math.min(employer,excess)*rate/100)<1e-7);
  }
  assert.equal(tracker.add(2027,1000,100,100,250000,rate).delta,0);
 }
});

test("Australian standard labour deduction and WATO use effective fiscal years and cannot shelter passive income",()=>{
 const p={...defaults,officialTax:1,hospitalCover:1,start:2025};
 const earlier=taxPolicy(p,0), newDeduction=taxPolicy(p,6), newOffset=taxPolicy(p,18);
 assert.deepEqual(earlier.auLabourRelief(100000,100000),{deduction:0,wato:0,benefit:0});
 for(const gross of [70000,100000,134000,150000,189000,200000,500000]){
   const ownRate=gross<=135000?.30:gross<=190000?.37:.45;
   for(const [policy,wato] of [[newDeduction,0],[newOffset,250]]){
     const actual=policy.auLabourRelief(gross,gross);
     assert.equal(actual.deduction,1000);assert.equal(actual.wato,wato);
     assert.ok(Math.abs(actual.benefit-1000*(ownRate+.02)-wato)<1e-7);
   }
 }
 assert.equal(newOffset.auLabourRelief(500,500).deduction,500);
 assert.equal(newOffset.auLabourRelief(19000,19000).wato,0);
 assert.deepEqual(newOffset.auLabourRelief(100000,100000,0),{deduction:0,wato:0,benefit:0});
 assert.deepEqual(taxPolicy({...p,officialTax:0},18).auLabourRelief(100000,100000),{deduction:0,wato:0,benefit:0});
});
test("labour tax relief accrues once per actual fiscal year, not per month, and none after retirement",()=>{
 const p={...defaults,start:2026,years:3,base:100000,bonus:0,auuplift:0,move:3,gap:0,sellAU:0,
   fx:1,auEmployer:0,auSacrifice:0,officialTax:1,hospitalCover:1,investmentTax:0,fiYear:2029};
 const rows=simulate(p,routeDefs[2]).months;
 for(const [from,to] of [[3,6],[6,18],[18,30]]){
   let withholding=0,gross=0,paid=0;
   for(let i=from;i<to;i++){
     gross+=rows[i].gross;paid+=rows[i].tax;
     withholding+=taxPolicy(p,i).auIncome(rows[i].gross*12)/12;
   }
   const fy=taxPolicy(p,from).auFiscalYear;
   const benefit=taxPolicy(p,from).auLabourRelief(gross,gross).benefit;
   assert.ok(Math.abs(withholding-paid-benefit)<1e-7);
   assert.ok(benefit>=(fy>=2027?250:0));
 }
 const retired=simulate({...p,fiRoute:2},{id:"E",name:"retirement"}).months.filter(r=>r.retired);
 assert.equal(retired.length,12);
 assert.ok(retired.every(r=>r.gross===0&&r.tax===0));
});

test("employment relief against independent progressive tax, Medicare phase-in and offset reference",()=>{
 const p={...defaults,start:2025,officialTax:1,hospitalCover:1};
 const base=(x,rate)=>.01*rate*Math.max(0,Math.min(x,45000)-18200)+.30*Math.max(0,Math.min(x,135000)-45000)+.37*Math.max(0,Math.min(x,190000)-135000)+.45*Math.max(0,x-190000);
 const lito=x=>x<=37500?700:x<=45000?700-.05*(x-37500):Math.max(0,325-.015*(x-45000));
 const tax=(x,r)=>Math.max(0,base(x,r)-lito(x))+Math.min(.02*x,.1*Math.max(0,x-28011));
 for(const [month,rate,offset] of [[6,15,0],[18,14,250]])
 for(const income of [0,1,999,1000,18200,19000,22000,23000,28011,28012,30000,35013,37500,45000,46000,66667,135000,135001,190000,190001,250000,500000])
 for(const fraction of [0,.1,.5,1]){
   const labour=income*fraction,d=Math.min(1000,labour),n=income-d;
   const w=Math.min(offset,base(labour-d,rate),Math.max(0,base(n,rate)-lito(n)));
   const result=taxPolicy(p,month).auLabourRelief(income,income,labour);
   assert.equal(result.deduction,d);assert.ok(Math.abs(result.wato-w)<1e-7);
   assert.ok(Math.abs(result.benefit-(tax(income,rate)-tax(n,rate)+w))<1e-7);
 }
});
