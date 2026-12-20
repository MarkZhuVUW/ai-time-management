import assert from "node:assert/strict";
import test from "node:test";
import {crossings,decisionReport,decisionMarkup} from "./site/decision.mjs";
import {simulateRetirement,routeDefs} from "./site/model.mjs";
import {fictional,simple} from "./financial.mock.mjs";
const close=(a,b,t=1e-5)=>assert.ok(Math.abs(a-b)<t,a+" != "+b);
test("samples all detected crossings rather than assuming monotonicity",async()=>{
 const r=await crossings([-4,-2,0,2,4],x=>100*(x+1)*(x-1),{yieldControl:async()=>{}});
 assert.equal(r.roots.length,2);close(r.roots[0],-1,.001);close(r.roots[1],1,.001);
 assert.deepEqual((await crossings([0,1,2],x=>10+x,{yieldControl:async()=>{}})).roots,[]);
 assert.equal((await crossings([0,1],()=>0,{yieldControl:async()=>{}})).ties,true);
});
test("current retirement plan is unchanged and 50-year figures reconcile with the full engine",async()=>{
 const p={...fictional,fiWorkYears:2,fiYears:4,return:2,pensionReturn:2,inflation:3},before=structuredClone(p);
 const report=await decisionReport(p,{yieldControl:async()=>{}});
 for(const [i,r] of report.rows.entries()){
  const sim=simulateRetirement({...p,fiRoute:i,fiYears:48});
  close(r.liquid,sim.annual[0].liquid,.001);
  close(r.net,sim.fullAnnual[50].total,.001);
  close(r.gap,Math.max(sim.annual[0].short,...sim.months.slice(0,48).map(m=>m.short)),.001);
 }
 assert.deepEqual(p,before);
 assert.match(decisionMarkup(report,p,{currency:"NZD",real:false}),/第50年净资产/);
 assert.doesNotMatch(decisionMarkup(report,p,{currency:"NZD",real:true}),/NaN|undefined/);
});
test("empty home never produces a fictitious break-even sale; zero flows remain zero",async()=>{
 const p={...simple,fiWorkYears:0,fiYears:1,fiLife:0};
 const r=await decisionReport(p,{yieldControl:async()=>{}});
 assert.equal(r.thresholds[0].unavailable,true);
 assert.ok(r.rows.every(x=>x.net===0&&x.gap===0));
});
test("decision comparison respects cancellation",async()=>{
 const controller=new AbortController();
 await assert.rejects(decisionReport(fictional,{signal:controller.signal,yieldControl:async()=>controller.abort()}),{name:"AbortError"});
});

test("tax denominator contains pre-tax returns, not asset sales or contributions",()=>{
 const p={...simple,stock:20000,home:100000,housegrowth:10,return:10,fiWorkYears:0,fiYears:1,fiRoute:0,fiLife:0};
 const r=simulateRetirement(p);
 close(r.annual[1].cumGrossReturn,2000,.0001);
 close(r.annual[1].total,132000,.0001);
});
