import {test} from "node:test";
import assert from "node:assert/strict";
import {roadmapPoints,validActuals,actualRecord,currentRoadmapSummary,actualInNzd,planCacheSignature} from "./site/plan.mjs";
import {simulateRetirement} from "./site/model.mjs";
import {calculationReadiness,retirementCalendarYear,retirementWorkYears,retirementYearBounds} from "./site/parameters.mjs";
import {simple} from "./financial.mock.mjs";

test("roadmap calendar years use nominal net assets, including exact zero and negative actuals",()=>{
 const p=calculationReadiness({...simple,start:2025,fiWorkYears:1,fiYears:2,stock:10000,return:0}, {retirement:true}).parameters;
 const route=simulateRetirement(p),annual=route.fullAnnual;
 const points=roadmapPoints({annual},2025,{"2025":10000,"2026":0,"2027":12000});
 assert.deepEqual(points.map(x=>x.year),[2025,2026,2027,2028]);
 assert.deepEqual(points.map(x=>x.status),["reached","behind","reached","unrecorded"]);
 assert.deepEqual(points.map(x=>x.difference),[0,-10000,2000,null]);
 assert.equal(roadmapPoints({annual},2026,{"2025":-1000})[0].actual,null);
 assert.equal(roadmapPoints({annual},2025,{"2025":-100})[0].difference,-10100);
});
test("roadmap backup accepts signed finite nominal values only, without prototype or arbitrary keys",()=>{
 for(const x of [{2025:0,2026:-1,2300:1e15},{}])assert.equal(validActuals(x),true);
 for(const x of [[],{2025:"100"},{2025:Infinity},{2025:NaN},{2025:true},{1999:1},{2301:1},{x:0},JSON.parse('{"__proto__":100}')])assert.equal(validActuals(x),false);
});

test("mixed legacy and native-currency actuals retain denominations and compare using verified reference FX",()=>{
 const p={fx:1.2,rmbfx:4.5,usdfx:.6};
 const actuals={2025:12000,2026:{amount:10000,currency:"AUD"},2027:{amount:-4500,currency:"RMB"},2028:{amount:0,currency:"USD"}};
 assert.deepEqual(actualRecord(actuals[2025]),{amount:12000,currency:"NZD"});
 assert.equal(validActuals(actuals),true);
 const route={annual:[0,1,2,3].map(year=>({year,total:10000}))};
 const points=roadmapPoints(route,2025,actuals,p);
 assert.deepEqual(points.map(x=>x.actual),[12000,12000,-1000,0]);
 assert.deepEqual(points.map(x=>x.difference),[2000,2000,-11000,-10000]);
 assert.equal(roadmapPoints(route,2025,actuals,{fx:1.2})[2].status,"rate-unavailable");
 assert.equal(actualInNzd({amount:600,currency:"USD"},{}),null);
 assert.equal(actuals[2026].currency,"AUD");assert.equal(actuals[2026].amount,10000);
 for(const record of [{amount:1,currency:"JPY"},{amount:1,currency:[]},{amount:NaN,currency:"NZD"},{amount:true,currency:"AUD"},{amount:1,currency:"RMB",extra:1}])
  assert.equal(validActuals({2025:record}),false);
});
test("current-year goal uses actual or explicitly dated last record, never a projection or future entry",()=>{
 const p={fx:1.2,rmbfx:4.5,usdfx:.6},route={annual:[0,1,2].map(year=>({year,total:10000+year*5000}))};
 const actuals={2025:12000,2027:{amount:20000,currency:"AUD"}};
 const points=roadmapPoints(route,2025,actuals,p);
 assert.deepEqual(currentRoadmapSummary(points,actuals,p,2026),{year:2026,target:15000,latest:2025,record:{amount:12000,currency:"NZD"},actual:12000,difference:-3000});
 const current={...actuals,2026:{amount:0,currency:"AUD"}};
 assert.equal(currentRoadmapSummary(points,current,p,2026).difference,-15000);
 assert.equal(currentRoadmapSummary(points,actuals,p,2028).target,null);
 const absent=currentRoadmapSummary(points,{},p,2026);
 assert.equal(absent.actual,null);assert.equal(absent.difference,null);
});

test("cache signature is deterministic and detects repaired settings or missing annual actuals",()=>{
 const settings={views:{baseCurrency:"AUD"},parameters:{start:2025,stock:100}};
 const actuals={2025:{amount:120,currency:"AUD"}};
 const sig=planCacheSignature(settings,actuals);
 assert.equal(sig,planCacheSignature({parameters:{stock:100,start:2025},views:{baseCurrency:"AUD"}},{2025:{currency:"AUD",amount:120}}));
 assert.notEqual(sig,planCacheSignature({...settings,parameters:{start:2025,stock:101}},actuals));
 assert.notEqual(sig,planCacheSignature(settings,{}));
});

test("calendar retirement input preserves the persisted work-years model and rejects incomplete years",()=>{
 const p={...simple,start:2025,fiWorkYears:1};
 assert.deepEqual(retirementYearBounds(p),{min:2026,max:2126});
 assert.equal(retirementCalendarYear(p),2027);
 assert.equal(retirementWorkYears("2026",p),0);
 assert.equal(retirementWorkYears("2126",p),100);
 for(const invalid of ["","2","202","2025","2127","2027.5","2e3"])assert.ok(Number.isNaN(retirementWorkYears(invalid,p)));
 const edited={...p,fiWorkYears:retirementWorkYears("2032",p)};
 assert.equal(edited.fiWorkYears,6);
 const model=simulateRetirement(calculationReadiness(edited,{retirement:true}).parameters);
 assert.equal(model.retirementStartYear,2032);
 assert.equal(retirementCalendarYear({...edited,start:2026}),2033);
});
