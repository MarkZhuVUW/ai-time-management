import {test} from "node:test";
import assert from "node:assert/strict";
import {testParameters} from "./test-fixtures.mjs";
import {calculationReadiness} from "./site/parameters.mjs";
import {simulate,routeDefs,simulateRetirement} from "./site/model.mjs";
import {analyze,sensitivityAt,drawSensitivity} from "./site/sensitivity.mjs";
import {moneyScale,retirementVariants,waterfallSteps} from "./site/view.mjs";
test("every baseline matches production engine; stressed matrix matches two direct simulations",()=>{
 const p=Object.freeze(calculationReadiness({...testParameters,years:5}).parameters);
 const result=analyze(p,false),a=sensitivityAt(result,5);
 const baseline=routeDefs.map(r=>simulate(p,r).annual[5].total);
 for(const factor of a.sweeps)assert.deepEqual(factor.rows.find(r=>Math.abs(r.value-factor.base)<1e-8).totals,baseline);
 const q={...p,return:a.returns[0],housegrowth:a.housing.at(-1)};
 assert.equal(a.matrix[0].at(-1),simulate(q,routeDefs[1]).annual[5].total-simulate(q,routeDefs[0]).annual[5].total);
 for(const row of a.matrix)assert.ok(row.every(Number.isFinite));
 const au={...p,auuplift:a.uplift[0],gap:a.gaps.at(-1)};assert.deepEqual(a.auMatrix.at(-1)[0],routeDefs.slice(2).map(r=>simulate(au,r).annual[5].total-baseline[0]));
 const target={};drawSensitivity(target,result,p,{currency:"AUD",real:true},5);
 assert.match(target.innerHTML,/今天购买力/);assert.match(target.innerHTML,/data-baseline="true"/);
 const formatted=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1}).format(moneyScale(p,"AUD",true)(baseline[0],5,10000));
 assert.ok(target.innerHTML.includes(formatted));assert.doesNotMatch(target.innerHTML,/NaN|Infinity|undefined/);
});

test("stress visuals render all five route sweeps and three tornado comparisons",()=>{
 const p=calculationReadiness({...testParameters,years:3}).parameters,analysis=analyze(p,false),target={};
 drawSensitivity(target,analysis,p,{currency:"NZD",real:false},0);
 assert.equal((target.innerHTML.match(/aria-label="龙卷风图/g)??[]).length,3);
 assert.equal((target.innerHTML.match(/离散测试点领先路线/g)??[]).length,5);
 assert.equal((target.innerHTML.match(/四路线净资产"/g)??[]).length,5);
 assert.doesNotMatch(target.innerHTML,/NaN|Infinity|undefined/);
});

test("retirement alternatives use real engine and unchanged retirement length",()=>{
 const p=Object.freeze(calculationReadiness({...testParameters,fiWorkYears:2,fiYears:3},{retirement:true}).parameters);
 const baseline=simulateRetirement(p),variants=retirementVariants(p,baseline,simulateRetirement);
 assert.deepEqual(variants.map(r=>r.workYears),[2,3,5,7]);assert.ok(variants.every(r=>r.annual.length===4&&r.retirementYears===3));
 assert.equal(variants[2].annual.at(-1).liquid,simulateRetirement({...p,fiWorkYears:5}).annual.at(-1).liquid);
 assert.equal(p.fiWorkYears,2);
});
