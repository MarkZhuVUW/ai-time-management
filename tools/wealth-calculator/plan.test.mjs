import {test} from "node:test";
import assert from "node:assert/strict";
import {roadmapPoints,validActuals} from "./site/plan.mjs";
import {simulateRetirement} from "./site/model.mjs";
import {calculationReadiness} from "./site/parameters.mjs";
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
