import {test} from "node:test";
import assert from "node:assert/strict";
import {levels,scenario,leaders,analyze,sensitivityAt,impactRanges} from "./site/sensitivity.mjs";
const p={return:10,pensionReturn:8,housegrowth:0,auuplift:20,rate:5,gap:0,years:2};
test("levels are bounded, sorted, unique, and include the baseline",()=>{
 assert.deepEqual(levels(0,6,0,1200),[0,6,12]);
 assert.deepEqual(levels(99,2,-95,100),[95,97,99,100]);
 assert.deepEqual(levels(.1,.1,-1,1),[-.1,0,.1,.2,.3]);
 assert.ok(levels(10.018312345678,2,-95,100).includes(10.018312345678));
});
test("patches never mutate inputs and only linked pension returns follow stock",()=>{
 const frozen=Object.freeze({...p});
 assert.equal(scenario(frozen,{return:6},true).pensionReturn,6);
 assert.equal(scenario(frozen,{return:6},false).pensionReturn,8);
 assert.equal(scenario(frozen,{rate:7},true).pensionReturn,8);
 assert.deepEqual(frozen,p);
});
test("ties, negative net wealth and all route labels are handled",()=>{
 assert.equal(leaders([-5,-2,-2,-4]),"B/C");assert.equal(leaders([0,0,0,0]),"A/B/C/D");assert.equal(leaders([5,4,3,2]),"A");
});
test("scenario results are cached, matrix orientation and selected year are exact",()=>{
 let calls=0;const run=(q,r)=>{calls++;return {annual:[0,1,2].map(y=>({total:y*(r.id==="B"?q.return-q.housegrowth:0)}))};};
 const a=analyze(p,false,run),v=sensitivityAt(a,2);
 assert.deepEqual(v.returns,[6,8,10,12,14]);assert.deepEqual(v.housing,[-2,-1,0,1,2]);
 assert.equal(v.matrix[0][4],8);assert.equal(v.matrix[4][0],32);
 assert.equal(v.sweeps[0].rows[2].winner,"B");
 assert.equal(sensitivityAt(a,0).matrix[0][0],0);
 assert.ok(calls<5*5*4+25*2+5*5*2);assert.deepEqual(p,{return:10,pensionReturn:8,housegrowth:0,auuplift:20,rate:5,gap:0,years:2});
});

test("tornado ranges use all discrete points and baseline differences, including AU routes",()=>{
 const d={sweeps:[{label:"x",base:1,rows:[{value:0,totals:[0,2,10,0]},{value:1,totals:[1,4,3,1]},{value:2,totals:[3,10,-1,3]}]}]};
 assert.deepEqual(impactRanges(d,1),[{label:"x",low:-1,high:4}]);assert.deepEqual(impactRanges(d,2),[{label:"x",low:-6,high:8}]);
});
import {waterfallSteps,waterfall,analyticPlot,sparkline,retirementVariants} from "./site/view.mjs";
test("waterfall uses signed running totals; equal/single-point series stay finite",()=>{
 assert.deepEqual(waterfallSteps([["a",4],["b",-7]]).map(r=>[r.start,r.end]),[[0,4],[4,-3],[0,-3]]);
 for(const chart of [waterfall([["a",0]],"NZD"),sparkline([0]),analyticPlot("x","NZD",[{name:"a",values:[0,0]}],[0,1],0,"area")])assert.doesNotMatch(chart,/NaN|Infinity|undefined/);
});

test("retirement alternatives preserve parameters, skip work years above 100",()=>{
 const p=Object.freeze({fiWorkYears:98,fiYears:7}),base={workYears:98,retirementYears:7};
 assert.deepEqual(retirementVariants(p,base,q=>({workYears:q.fiWorkYears,retirementYears:q.fiYears})),[base,{workYears:99,retirementYears:7}]);
 assert.equal(p.fiWorkYears,98);
});

import {amountScale,plotColors,seriesColor,signedColor} from "./site/chart-colors.mjs";

test("same-side shades span the ramp even with a tie, close neighbours and an outlier",()=>{
 const amounts=[0,10,10,10.01,1000000,-10,-10.01,-1000000];
 const color=amountScale(amounts);
 assert.deepEqual(amounts.map(color),amounts.map(amountScale([...amounts].reverse())));
 assert.equal(color(0),amountScale([0])(-0));
 assert.equal(new Set(amounts.map(color)).size,7);
 assert.equal(color(10.01),amountScale([10,10.01,1000000])(10.01));
 assert.notEqual(color(10),color(-10));
});
test("categorical series keep their identity when ranks, signs and years change",()=>{
 const sets=[{name:"A",values:[1,4,-3]},{name:"B",values:[4,1,-3]}];
 const rows=plotColors(sets);
 assert.deepEqual(rows,Array.from({length:3},()=>[seriesColor("A"),seriesColor("B")]));
 assert.notEqual(rows[0][0],rows[0][1]);
 assert.equal(new Set(["A","B","C","D"].map(name=>seriesColor(name))).size,4);
 assert.deepEqual(plotColors([...sets].reverse()),rows.map(row=>[...row].reverse()));
 const crossing=sparkline([3,-1]);
 assert.doesNotMatch(crossing,/linearGradient|data-zero/);
 assert.match(crossing,/stroke="light-dark\(/);
 assert.equal(signedColor(1),signedColor(1000));
 assert.notEqual(signedColor(1),signedColor(-1));
 assert.equal(signedColor(0),amountScale([0])(0));
});
