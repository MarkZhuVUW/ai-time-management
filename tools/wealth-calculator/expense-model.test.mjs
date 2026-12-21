import {test} from "node:test";
import assert from "node:assert/strict";
import {summarizeExpenses,groupExpenses} from "./site/expense-model.mjs";
const settings={fx:1.25,rmbfx:4,usdfx:.5,inflation:3};
const source={year:2025,firstDate:"2025-03-01",items:[
 {date:"2025-03-01",category:"Food",merchant:"Mock shop",amount:50,currency:"NZD"},
 {date:"2025-03-02",category:"Food",merchant:"Mock shop",amount:-10,currency:"NZD",refund:true},
 {date:"2025-12-01",category:"Travel",merchant:"Mock transport",amount:20,currency:"AUD"},
 {date:"2025-12-03",category:"Travel",merchant:"Mock transport",amount:8,currency:"USD"}]};
const today="2026-03-01";
test("actual year, FX, category net refunds and missing months reconcile",()=>{
 const x=summarizeExpenses(source,settings,{currency:"NZD",real:false},today);
 assert.equal(x.total,81);assert.equal(x.months[2].total,40);assert.equal(x.months[11].total,41);
 assert.equal(x.months[0].known,false);assert.equal(x.months[3].known,true);
 assert.deepEqual(groupExpenses(x.rows).map(g=>[g.name,g.total]),[["Travel",41],["Food",40]]);
 const r=summarizeExpenses(source,settings,{currency:"RMB",real:false},today);assert.equal(r.total,324);
 assert.ok(Math.abs(summarizeExpenses(source,settings,{currency:"NZD",real:true},today).total-(40*1.03+41*1.03**.25))<1e-9);
});
test("no transactions, unknown exchange, invalid data and future months are not invented",()=>{
 const empty=summarizeExpenses({year:2026,items:[],firstDate:null},settings,{currency:"NZD"},today);
 assert.equal(empty.months.every(x=>!x.known),true);
 const x=summarizeExpenses(source,{...settings,fx:null},{currency:"NZD"},today);assert.equal(x.missingFx,1);assert.equal(x.total,56);
 assert.throws(()=>summarizeExpenses({...source,items:[{...source.items[0],date:"2026-03-01"}]},settings,{currency:"NZD"},today));
 const y=summarizeExpenses({year:2026,firstDate:"2026-02-01",items:[]},settings,{currency:"NZD"},today);
 assert.equal(y.months[3].known,false);
});
