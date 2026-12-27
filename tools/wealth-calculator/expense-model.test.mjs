import {test} from "node:test";
import assert from "node:assert/strict";
import {summarizeExpenses,groupExpenses,investmentMonths,investmentYear,nzToday} from "./site/expense-model.mjs";
import {plannedInvestment} from "./site/plan.mjs";
import {parseFxQuote} from "./site/parameters.mjs";
const settings={fx:1.25,rmbfx:4,usdfx:.5,inflation:3};
test("cash and goals share signed nominal NZD investments with partial data and cross-year guards",()=>{
 const flow=(date,amount,currency="NZD")=>({date,amount,currency});
 const report={year:2026,firstDate:"2026-02-01",oldestRefresh:"2026-04-30T13:00:00Z",
  transactionAccounts:2,unreadyAccounts:0,inactiveAccounts:0,unsupportedAccounts:0,
  cashFlows:[flow("2026-02-01",-9),flow("2026-04-02",-4),flow("2026-05-01",-8)],
  ibkrFlows:[flow("2026-03-07",30),flow("2026-05-01",110),flow("2026-05-01",-15,"USD"),
                   flow("2026-05-02",888),flow("2026-06-01",999)]};
 const now=nzToday(new Date(report.oldestRefresh));assert.equal(now,"2026-05-01");
 const progress=(changes={},params=settings)=>investmentMonths({...report,...changes},params,now);
 const current=investmentMonths(report,settings,now);
 assert.equal(current,investmentMonths(report,settings,now));
 assert.deepEqual(current.months.map(x=>x.actual),[null,0,30,0,80]);
 assert.equal(progress({ibkrFlows:[flow(now,-40)]}).months.at(-1).actual,-40);
 assert.equal(progress({ibkrFlows:[]}).months.at(-1).actual,0);
 assert.equal(progress({firstDate:"2026-04-02"}).months[3].actual,null);
 assert.equal(progress({cashFlows:[],ibkrFlows:[]}).months.at(-1).actual,null);
 for(const change of [{unreadyAccounts:1},{unsupportedAccounts:1},{inactiveAccounts:1},{firstDate:null},
   {oldestRefresh:"2026-04-29"},{ibkrFlows:null},{ibkrFlows:[flow(now,9,"EUR")]}])
  assert.equal(progress(change).months.at(-1).actual,null);
 assert.equal(progress({},{}).months.at(-1).actual,null);
 assert.equal(investmentMonths({...report,year:2027},settings,now).months.length,0);
 assert.equal(progress({ibkrFlows:undefined,investmentFlows:[flow(now,300)]}).months.at(-1).actual,null);
 const sealed=progress({historicalThrough:"2026-04-30",cashFlows:[],ibkrFlows:[]});
 assert.deepEqual(sealed.months.map(m=>m.actual),[null,0,0,0,null]);
 const model={dca:100,ncc:10,kiwiPension:0,superPension:0,dividendCash:0,kiwiIn:400,auIn:500,stockGrowth:123};
 assert.equal(plannedInvestment(model),100);
 assert.equal(plannedInvestment({...model,kiwiPension:10,superPension:7,dividendCash:8}),75);
 assert.equal(plannedInvestment({...model,retired:1}),0);
 const route={months:Array.from({length:12},()=>model)},p={start:2025,monthlyTarget:{amount:999,currency:"AUD"}};
 const result=investmentYear(2026,route,p,current,now);
 assert.deepEqual(result.rows.map(x=>x.actual),[null,0,30,0,80]);
 assert.equal(result.target,1200);assert.equal(result.actual,null);
 assert.equal(result.known,4);assert.equal(result.gap,null);assert.equal(result.average,null);
 assert.equal(plannedInvestment({...model,ncc:1000,withdrawal:10,dca:-10}),0);
 assert.equal(investmentYear(2027,route,p,null,"2027-01-01").target,null);
 route.months.push(...Array(12).fill({...model,retired:1}));
 assert.equal(investmentYear(2027,route,p,null,"2027-01-01").target,0);
 assert.equal(investmentYear(2026,route,p,null,"2027-01-01").rows.length,12);
});
test("annual IBKR target counts all planned months and only posted actuals, including signed withdrawals",()=>{
 const model={dca:100,kiwiPension:0,superPension:0,dividendCash:0};
 const route={months:Array(12).fill(model)},p={start:2025};
 const run=(date,values)=>investmentYear(2026,route,p,{months:values.map(actual=>({actual}))},date);
 const early=run("2026-02-28",[120,-20,9999]);
 assert.equal(early.target,1200);assert.equal(early.rows.length,2);assert.equal(early.actual,100);
 assert.equal(early.remaining,11);assert.equal(early.gap,1100);assert.equal(early.average,100);
 const posted=Array(12).fill(90);
 const dec=run("2026-12-31",posted);
 assert.equal(dec.remaining,1);assert.equal(dec.average,120);
 const closed=run("2027-01-01",posted);
 assert.equal(closed.gap,120);assert.equal(closed.average,null);
 for(const total of [1200,1500]){
  const met=run("2026-01-01",[total]);
  assert.equal(met.gap,1200-total);assert.equal(met.average,0);
 }
 assert.equal(run("2026-02-01",[null,1500]).actual,null);
 assert.equal(run("2026-02-01",[0,0]).actual,0);
 assert.equal(run("2025-12-31",[]).rows.length,0);
 route.months=Array(12).fill({...model,retired:1});
 assert.equal(run("2026-01-01",[-500]).average,0);
});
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
  assert.equal(summarizeExpenses(source,settings,{currency:"NZD",real:true},today).total,81);
 assert.equal(summarizeExpenses(source,{...settings,inflation:25},{currency:"RMB",real:true},today).total,324);
});
test("cashflow uses the coherent, rounded global NZD FX reference",()=>{
 const rows=[["AUD",.81234],["USD",.51234],["CNY",4.01234]].map(([quote,rate])=>({date:"2025-03-01",base:"NZD",quote,rate}));
 const quote=parseFxQuote(rows,123);
 assert.equal(quote.date,"2025-03-01");assert.equal(quote.fx,1.23);
 assert.equal(quote.usdfx,.51);assert.equal(quote.rmbfx,4.01);
 const actual=summarizeExpenses(source,quote,{currency:"USD"},today);
 // NZD 40 + AUD 20 × 1.23 + USD 8; convert once, keep the source rows.
 assert.ok(Math.abs(actual.total-((40+20*1.23)*.51+8))<1e-12);
 assert.deepEqual(actual.rows.map(r=>[r.amount,r.currency]),source.items.map(r=>[r.amount,r.currency]));
 assert.throws(()=>parseFxQuote(rows.slice(0,2)));assert.throws(()=>parseFxQuote([...rows,rows[0]]));
 assert.throws(()=>parseFxQuote([{...rows[0],rate:0},...rows.slice(1)]));
 assert.throws(()=>parseFxQuote([{...rows[0],date:"2025-04-01"},...rows.slice(1)]));
});
test("actual native transactions never use FX or simulated inflation, including CNY/RMB aliases",()=>{
 const items=[
  {date:"2025-03-01",category:"Food",merchant:"Native NZ bill",amount:123.45,currency:"NZD"},
  {date:"2025-03-02",category:"Food",merchant:"Native AU bill",amount:345.67,currency:"AUD"},
  {date:"2025-03-03",category:"Food",merchant:"Native CN bill",amount:567.89,currency:"CNY"},
  {date:"2025-03-04",category:"Food",merchant:"Native US bill",amount:90.12,currency:"USD"}
 ];
 const report={year:2025,firstDate:"2025-03-01",items};
 const ratesMissing={fx:null,rmbfx:null,usdfx:null,inflation:50};
 for(const [currency,amount] of [["NZD",123.45],["AUD",345.67],["RMB",567.89],["CNY",567.89],["USD",90.12]]){
  const x=summarizeExpenses(report,ratesMissing,{currency,real:true},"2045-03-01");
  assert.equal(x.missingFx,3);assert.equal(x.rows.length,1);
  assert.equal(x.rows[0].displayAmount,amount);assert.equal(x.total,amount);
 }
});
test("no transactions, unknown exchange, invalid data and future months are not invented",()=>{
 const empty=summarizeExpenses({year:2026,items:[],firstDate:null},settings,{currency:"NZD"},today);
 assert.equal(empty.months.every(x=>!x.known),true);
 const x=summarizeExpenses(source,{...settings,fx:null},{currency:"NZD"},today);assert.equal(x.missingFx,1);assert.equal(x.total,56);
 assert.throws(()=>summarizeExpenses({...source,items:[{...source.items[0],date:"2026-03-01"}]},settings,{currency:"NZD"},today));
 const y=summarizeExpenses({year:2026,firstDate:"2026-02-01",items:[]},settings,{currency:"NZD"},today);
 assert.equal(y.months[3].known,false);
});

test("cash-flow ring uses net broad categories, period, FX and investment withdrawals",async()=>{
 const {summarizeCashFlows}=await import("./site/expense-model.mjs");
 const rows=[
  ["2025-03-01","salary",1000,"NZD"],["2025-03-01","rent",200,"NZD"],
  ["2025-03-01","spend",-100,"NZD"],["2025-03-02","spend",15,"NZD"],
  ["2025-03-02","invest",-200,"AUD"],["2025-03-03","broker_out",50,"NZD"],
  ["2025-03-03","transfer_out",-40,"NZD"],["2025-04-01","spend",10,"NZD"]
 ].map(([date,category,amount,currency])=>({date,category,amount,currency}));
 const input={year:2025,cashFlows:rows};
 const march=summarizeCashFlows(input,settings,{currency:"NZD",real:false},3,today);
 assert.equal(march.income,1250);assert.equal(march.outflow,335);assert.equal(march.net,915);assert.equal(march.unresolved[0].value,40);
 assert.equal(march.groups.find(g=>g.key==="invest").value,250);
 assert.deepEqual(summarizeCashFlows(input,{...settings,inflation:99},{currency:"NZD",real:true},3,"2045-03-01"),march);
 assert.equal(summarizeCashFlows(input,{fx:null,rmbfx:null,usdfx:null,inflation:99},{currency:"AUD",real:true},3,today).outflow,200);
 assert.equal(march.groups.find(g=>g.key==="spend").value,85);
 const april=summarizeCashFlows(input,settings,{currency:"NZD"},4,today);
 assert.equal(april.net,10);assert.equal(april.groups[0].label,"消费净退款");
 assert.equal(summarizeCashFlows(input,settings,{currency:"NZD"},null,today).net,925);
 assert.equal(summarizeCashFlows(input,{...settings,fx:null},{currency:"NZD"},3,today).missingFx,1);
 assert.equal(summarizeCashFlows({year:2025},settings,{currency:"NZD"},3,today),null);
 assert.throws(()=>summarizeCashFlows({year:2025,cashFlows:[{...rows[0],category:"unexpected"}]},settings,{currency:"NZD"},null,today));
});

test("details search, category and sorting don't mutate source or cash-flow totals",async()=>{
 const {filterExpenseDetails}=await import("./site/expense-model.mjs");
 const rows=summarizeExpenses(source,settings,{currency:"NZD"},today).rows;
 const before=JSON.stringify(rows);
 const r=filterExpenseDetails(rows,{query:"MOCK",category:"Food",sort:"amount-asc"});
 assert.equal(r.count,2);assert.deepEqual(r.groups[0].rows.map(x=>x.displayAmount),[-10,50]);
 assert.deepEqual(filterExpenseDetails(rows,{sort:"date-asc"}).groups.map(g=>g.name),["Food","Travel"]);
 assert.deepEqual(filterExpenseDetails(rows,{sort:"date-desc"}).groups.map(g=>g.name),["Travel","Food"]);
 assert.equal(filterExpenseDetails(rows,{query:"not present"}).count,0);
 assert.equal(JSON.stringify(rows),before);
});

test("one-sided and ambiguous transfers are visible but excluded from confirmed net cash flow",async()=>{
 const {summarizeCashFlows}=await import("./site/expense-model.mjs");
 const base={year:2025,cashFlows:[{date:"2025-03-01",category:"salary",amount:500,currency:"NZD"},{date:"2025-03-01",category:"transfer_out",amount:-300,currency:"NZD"}]};
 const before=summarizeCashFlows(base,settings,{currency:"NZD"},3,today);assert.equal(before.net,500);assert.equal(before.unresolved[0].value,300);
 const after=summarizeCashFlows({...base,cashFlows:base.cashFlows.slice(0,1)},settings,{currency:"NZD"},3,today);assert.equal(after.net,500);assert.equal(after.unresolved.length,0);
 const ambiguous=summarizeCashFlows({...base,cashFlows:[...base.cashFlows,{date:"2025-03-01",category:"transfer_in",amount:300,currency:"NZD"}]},settings,{currency:"NZD"},3,today);assert.equal(ambiguous.income,500);assert.equal(ambiguous.outflow,0);assert.equal(ambiguous.unresolved.length,2);
});

test("excluded transfer/refinance rows disappear from spending details; investments stay separate",()=>{
 const input={year:2025,firstDate:"2025-03-01",items:[
  {date:"2025-03-01",category:"Groceries",merchant:"Original statement text",amount:50,currency:"NZD"},
  {date:"2025-03-02",category:"投资",merchant:"Tiger Brokers NZ",amount:800,currency:"NZD"},
  {date:"2025-03-03",category:"内部转账（已剔除）",merchant:"Transfer to own account",amount:300000,currency:"NZD"},
  {date:"2025-03-04",category:"再融资（已剔除）",merchant:"Home loan payout",amount:300000,currency:"NZD"}]};
 const x=summarizeExpenses(input,settings,{currency:"NZD",real:false},today);
 assert.equal(x.total,50);assert.equal(x.months[2].total,50);assert.equal(x.rows.length,2);
 assert.deepEqual(groupExpenses(x.rows).map(g=>g.name).sort(),["Groceries","投资"].sort());
 assert.equal(groupExpenses(input.items.map(r=>({...r,displayAmount:r.amount}))).length,2);
});

test("Amex and Westpac Platinum card spend combine by month, repayments absent",async()=>{
 const {summarizeCardSpend}=await import("./site/expense-model.mjs");
 const rows=[
  {date:"2025-03-01",card:"amex",displayAmount:120},
  {date:"2025-03-02",card:"amex",displayAmount:-20},
  {date:"2025-03-03",card:"platinum",displayAmount:80},
  {date:"2025-04-01",card:"platinum",displayAmount:50},
  {date:"2025-04-02",card:"",displayAmount:999}];
 const x=summarizeCardSpend(rows);
 assert.deepEqual(x.months[2],{month:3,amex:100,platinum:80,total:180,count:3});
 assert.equal(x.months[3].total,50);assert.equal(x.total,230);
 assert.equal(x.amex,100);assert.equal(x.platinum,130);
});

test("income details keep native incoming values, split bonds, filter and sort by amount without changing expenses",async()=>{
 const {summarizeIncomeDetails,filterExpenseDetails}=await import("./site/expense-model.mjs");
 const input={...source,incomeItems:[
 {date:"2025-03-01",category:"rent",merchant:"Mock tenant",amount:200,currency:"NZD"},
 {date:"2025-03-01",category:"bond_in",merchant:"Mock tenant",amount:600,currency:"NZD"},
 {date:"2025-03-07",category:"rent",merchant:"Mock tenant",amount:120,currency:"NZD"},
 {date:"2025-04-01",category:"salary",merchant:"Mock employer",amount:2200,currency:"AUD"}
 ]};
 const march=summarizeIncomeDetails(input,settings,{currency:"NZD"},3);
 assert.equal(march.rows.length,3);assert.equal(march.missingFx,0);
 const sorted=filterExpenseDetails(march.rows);
 assert.deepEqual(sorted.groups.map(g=>g.total),[600,320]);
 assert.deepEqual(sorted.groups[1].rows.map(r=>r.amount),[200,120]);
 assert.deepEqual(filterExpenseDetails(march.rows,{sort:"amount-asc"}).groups.map(g=>g.total),[320,600]);
 assert.equal(summarizeIncomeDetails(input,settings,{currency:"NZD"},4).rows[0].displayAmount,2750);
 assert.equal(summarizeExpenses(input,settings,{currency:"NZD"},today).total,81);
 assert.equal(summarizeIncomeDetails(source,settings,{currency:"NZD"}),null);
 assert.throws(()=>summarizeIncomeDetails({...input,incomeItems:[{...input.incomeItems[0],amount:-1}]},settings,{currency:"NZD"}));
});

test("refund and refunded purchase audit rows stay out of every cash-flow and card view",async()=>{
 const {summarizeCashFlows,summarizeCardSpend,filterExpenseDetails}=await import("./site/expense-model.mjs");
 const report={year:2025,firstDate:"2025-03-01",items:[
  {date:"2025-03-01",category:"已退款支出（已剔除）",merchant:"Returned purchase",amount:75,currency:"NZD",card:"amex"},
  {date:"2025-04-01",category:"退款（已剔除）",merchant:"Returned purchase refund",amount:-75,currency:"NZD",refund:true,card:"amex"},
  {date:"2025-03-02",category:"Travel",merchant:"Partially refunded",amount:15,currency:"NZD",card:"amex"},
  {date:"2025-04-02",category:"退款（已剔除）",merchant:"Partial refund",amount:-5,currency:"NZD",refund:true,card:"amex"}
 ],cashFlows:[{date:"2025-03-02",category:"spend",amount:-15,currency:"NZD"}]};
 const x=summarizeExpenses(report,settings,{currency:"NZD"},today);
 assert.equal(x.total,15);assert.equal(x.rows.length,1);
 assert.equal(summarizeCardSpend(x.rows).total,15);
 assert.equal(filterExpenseDetails(x.rows,{query:"refund"}).count,1);
 assert.equal(summarizeCashFlows(report,settings,{currency:"NZD"},3,today).outflow,15);
 const april=summarizeCashFlows(report,settings,{currency:"NZD"},4,today);
 assert.equal(april.income,0);assert.equal(april.outflow,0);
});


test("household bills and unclassified expenses stay separate in details while consumption totals are unchanged",async()=>{
 const {filterExpenseDetails,expenseCategoryNames,summarizeCashFlows}=await import("./site/expense-model.mjs");
 const make=(category,merchant,amount,group="")=>({date:"2025-03-01",category,merchant,group,amount,currency:"NZD",displayAmount:amount});
 const rows=[make("Utilities","Watercare original text",20),make("未分类","Powershop prepaid",30),make("Internet and phone","Skinny Broadband",40),make("未分类","Unknown statement",10),make("Utilities","Unknown utility",5),make("Groceries","Original shop",35),make("房贷及贷款还款","Watercare mortgage note",80),make("投资","Broker",100),make("内部转账（已剔除）","Own account",999)];
 const before=structuredClone(rows),all=filterExpenseDetails(rows,{groupConsumption:true});
 assert.equal(all.count,8);
 assert.deepEqual(all.groups.map(g=>[g.name,g.total]),[["投资",100],["住房固定开支",95],["房贷及贷款还款",80],["Groceries",35],["未分类支出",10]]);
 const children=all.groups.find(g=>g.name==="住房固定开支").children;
 assert.deepEqual(children.map(g=>[g.name,g.total]),[["网费",40],["电费",30],["水费",20],["水电网（待细分）",5]]);
 assert.deepEqual(children.flatMap(g=>g.rows).map(r=>r.merchant).sort(),rows.filter((_,i)=>[0,1,2,4].includes(i)).map(r=>r.merchant).sort());
 assert.equal(filterExpenseDetails(rows,{category:"住房固定开支",groupConsumption:true}).count,4);
 assert.equal(filterExpenseDetails(rows,{category:"水费",groupConsumption:true}).groups[0].children[0].rows[0].merchant,"Watercare original text");
 assert.equal(filterExpenseDetails(rows,{query:"Powershop",groupConsumption:true}).groups[0].total,30);
 assert.deepEqual(filterExpenseDetails(rows,{category:"住房固定开支",sort:"amount-asc",groupConsumption:true}).groups[0].children.map(g=>g.total),[5,20,30,40]);
 assert.ok(expenseCategoryNames(rows).includes("住房固定开支"));assert.ok(expenseCategoryNames(rows).includes("未分类支出"));
 assert.ok(!expenseCategoryNames(rows).some(n=>n.includes("已剔除")));
 assert.ok(!expenseCategoryNames(rows).includes("消费"));
 assert.equal(filterExpenseDetails(rows,{query:"住房固定开支",groupConsumption:true}).count,4);
 const unknown=filterExpenseDetails(rows,{category:"未分类支出",groupConsumption:true});
 assert.equal(unknown.count,1);
 assert.equal(unknown.groups[0].name,"未分类支出");
 assert.equal(unknown.groups[0].rows[0].merchant,"Unknown statement");
 assert.equal(filterExpenseDetails(rows,{query:"未分类支出",groupConsumption:true}).count,1);
 assert.equal(all.groups.reduce((sum,g)=>sum+g.total,0),rows.slice(0,8).reduce((sum,row)=>sum+row.displayAmount,0));
 assert.deepEqual(rows,before);
 const cashFlows=[{date:"2025-03-01",category:"spend",amount:-90,currency:"NZD"},{date:"2025-03-01",category:"unknown_out",amount:-10,currency:"NZD"},{date:"2025-03-01",category:"transfer_out",amount:-999,currency:"NZD"}];
 const summary=summarizeCashFlows({year:2025,cashFlows},settings,{currency:"NZD"},null,today);
 assert.deepEqual(summary.groups.map(g=>[g.key,g.value]),[["spend",100]]);
 assert.equal(summary.net,-100);assert.equal(summary.unresolved[0].value,999);
});


test("household rates and insurance join consumption without changing loan, tax or original amounts",async()=>{
 const {filterExpenseDetails}=await import("./site/expense-model.mjs");
 const rows=[
  ["Rates","Mock council rates",50],
  ["Insurance","Mock home insurance",60],
  ["未分类","Southern Cro Card number: 1234",25],
  ["Tax","Mock IRD income tax",70],
  ["房贷及贷款还款","Mortgage insurance note",100]
 ].map(([category,merchant,displayAmount])=>({category,merchant,displayAmount,date:"2025-03-01"}));
 const before=structuredClone(rows),{groups}=filterExpenseDetails(rows,{groupConsumption:true});
 const consumption=groups.find(g=>g.name==="住房固定开支");
 assert.equal(consumption.total,135);
 assert.deepEqual(consumption.children.map(g=>[g.name,g.total]),[["保险",85],["地税",50]]);
 assert.equal(groups.find(g=>g.name==="税费").total,70);
 assert.equal(groups.find(g=>g.name==="房贷及贷款还款").total,100);
 assert.deepEqual(rows,before);
});

test("Auckland Council Rate is property rates without misclassifying parking, IRD or transfers",async()=>{
 const {filterExpenseDetails}=await import("./site/expense-model.mjs");
 const rows=[
  ["未分类","AUCKLAND COUNCIL RATE",70],
  ["税费","Auckland Council Rate WBC INTERNET BILL PAYMENT",80],
  ["Rates","WBC BILL PAYMENT",90],
  ["税费","IRD tax",25],
  ["Transport","Auckland Council Parking",15],
  ["银行转账（已剔除）","Auckland Council Rate budget",60]
 ].map(([category,merchant,displayAmount])=>({category,merchant,displayAmount,date:"2025-03-01"}));
 const {groups}=filterExpenseDetails(rows,{groupConsumption:true});
 assert.deepEqual(groups.find(g=>g.name==="住房固定开支").children.map(g=>[g.name,g.total]),[["地税",240]]);
 assert.equal(groups.find(g=>g.name==="税费").total,25);
 assert.equal(groups.find(g=>g.name==="Transport").total,15);
 assert.equal(groups.reduce((sum,g)=>sum+g.total,0),280);
});

test("Local Government category rolls up as rates without a rate merchant keyword",async()=>{
 const {filterExpenseDetails,expenseCategoryNames}=await import("./site/expense-model.mjs");
 const rows=[
  ["Local Government","Auckland Council",100],
  ["LOCAL GOVERNMENT","WBC BILL PAYMENT",90],
  ["Tax","IRD",25],
  ["银行转账（已剔除）","Own account transfer",60]
 ].map(([category,merchant,displayAmount])=>({category,merchant,displayAmount,date:"2025-03-01"}));
 const groups=filterExpenseDetails(rows,{groupConsumption:true}).groups;
 assert.deepEqual(groups.find(g=>g.name==="住房固定开支").children.map(g=>[g.name,g.total]),[["地税",190]]);
 assert.equal(groups.find(g=>g.name==="税费").total,25);
 assert.ok(!expenseCategoryNames(rows).includes("Local Government"));
 assert.equal(filterExpenseDetails(rows,{category:"地税",groupConsumption:true}).count,2);
 assert.equal(groups.reduce((sum,g)=>sum+g.total,0),215);
});

test("Westpac internet bill payment channel is not broadband merchant evidence",async()=>{
 const {filterExpenseDetails,summarizeExpenses,summarizeCashFlows}=await import("./site/expense-model.mjs");
 const report={year:2025,items:[
  {date:"2025-03-01",category:"银行转账（已剔除）",merchant:"Example WBC INTERNET BILL PAYMENT",amount:100,currency:"NZD"},
  {date:"2025-03-01",category:"Internet",merchant:"Skinny WBC INTERNET BILL PAYMENT",amount:83,currency:"NZD"},
  {date:"2025-03-01",category:"未分类",merchant:"Example WBC INTERNET BILL PAYMENT",amount:20,currency:"NZD"}
 ],cashFlows:[{date:"2025-03-01",currency:"NZD",category:"spend",amount:-103},{date:"2025-03-01",currency:"NZD",category:"transfer_out",amount:-100}]};
 const x=summarizeExpenses(report,settings,{currency:"NZD"},today);
 assert.equal(x.total,103);
 const groups=filterExpenseDetails(x.rows,{groupConsumption:true}).groups;
 assert.deepEqual(groups[0].children.map(g=>[g.name,g.total]),[["网费",83]]);
 assert.equal(groups.find(g=>g.name==="未分类支出").total,20);
 const flows=summarizeCashFlows(report,settings,{currency:"NZD"},null,today);
 assert.equal(flows.outflow,103);assert.equal(flows.unresolved[0].value,100);
});

test("supermarket label variants share one Groceries detail and filter",async()=>{
 const {expenseCategoryNames,filterExpenseDetails}=await import("./site/expense-model.mjs");
 const make=(category,merchant,amount)=>({date:"2026-01-01",currency:"NZD",category,merchant,amount,displayAmount:amount});
 const rows=[make("Groceries","Example grocery",10),make("Supermarket","Example supermarket",20),make("超市购物","Example shop",30),make("Dining","Example cafe",40),make("未分类","Unknown",5)];
 const result=filterExpenseDetails(rows,{groupConsumption:true});
 assert.equal(result.groups.find(g=>g.name==="Groceries").total,60);
 assert.equal(filterExpenseDetails(rows,{category:"Groceries",groupConsumption:true}).count,3);
 assert.equal(expenseCategoryNames(rows).filter(x=>x==="Groceries").length,1);
});
test("dining detail category groups known dining labels, not unrelated spending",async()=>{
 const {filterExpenseDetails,expenseCategoryNames,summarizeCashFlows}=await import("./site/expense-model.mjs");
 const make=(category,merchant,amount)=>({date:"2025-03-01",category,merchant,amount,displayAmount:amount,currency:"NZD"});
 const rows=[make("Dining","DOORDASH mock order",30),make("Restaurants & Cafés","Example restaurant",40),make("Groceries","Example groceries",50),make("未分类","Unknown merchant",10)];
 const before=structuredClone(rows), result=filterExpenseDetails(rows,{groupConsumption:true});
 assert.deepEqual(result.groups.map(g=>[g.name,g.total]),[["餐饮外卖",70],["Groceries",50],["未分类支出",10]]);
 assert.deepEqual(expenseCategoryNames(rows).sort(),["餐饮外卖","Groceries","未分类支出"].sort());
 assert.equal(filterExpenseDetails(rows,{category:"餐饮外卖",groupConsumption:true}).count,2);
 assert.equal(filterExpenseDetails(rows,{query:"餐饮外卖",groupConsumption:true}).count,2);
 assert.deepEqual(rows,before);
 const summary=summarizeCashFlows({year:2025,cashFlows:[{date:"2025-03-01",category:"spend",amount:-120,currency:"NZD"},{date:"2025-03-01",category:"unknown_out",amount:-10,currency:"NZD"}]},settings,{currency:"NZD"},null,today);
 assert.equal(summary.outflow,130);
});

test("confirmed repair remains separate from utilities even in the same upstream group",async()=>{
 const {expenseCategoryNames,filterExpenseDetails}=await import("./site/expense-model.mjs");
 const rows=[{category:"房屋维修",group:"Utilities",merchant:"Mock Plumbing WBC INTERNET BILL PAYMENT",displayAmount:28},
             {category:"Electricity",group:"Utilities",merchant:"Mock electricity",displayAmount:12}];
 assert.deepEqual(expenseCategoryNames(rows).sort(),["住房固定开支","房屋维修","电费"].sort());
 const groups=filterExpenseDetails(rows,{groupConsumption:true}).groups;
 assert.equal(groups.find(g=>g.name==="房屋维修").total,28);
 assert.equal(groups.find(g=>g.name==="住房固定开支").total,12);
});

test("third-party home repair is consumption detail, not fixed housing or excluded transfer",async()=>{
 const {filterExpenseDetails,summarizeCashFlows}=await import("./site/expense-model.mjs");
 const row={date:"2025-03-01",currency:"NZD"};
 const report={year:2025,firstDate:row.date,items:[{...row,category:"房屋维修",merchant:"Example Builders WBC INTERNET BILL PAYMENT",amount:912.34},{...row,category:"Rates",merchant:"Council rates",amount:50},{...row,category:"银行转账（已剔除）",merchant:"WBC BILL PAYMENT",amount:100}],cashFlows:[{...row,category:"spend",amount:-962.34},{...row,category:"transfer_out",amount:-100}]};
 const summary=summarizeExpenses(report,settings,{currency:"NZD"},today),details=filterExpenseDetails(summary.rows,{groupConsumption:true});
 assert.equal(summary.total,962.34);assert.equal(summary.rows.length,2);
 assert.equal(details.groups.find(g=>g.name==="房屋维修").rows[0].merchant,"Example Builders WBC INTERNET BILL PAYMENT");
 assert.deepEqual(details.groups.find(g=>g.name==="住房固定开支").children.map(g=>[g.name,g.total]),[["地税",50]]);
 assert.equal(summarizeCashFlows(report,settings,{currency:"NZD"},null,today).outflow,962.34);
});

test("official NZFCC compound labels and existing aliases merge across all report details without changing cash flows",async()=>{
 const {expenseCategoryNames,filterExpenseDetails,summarizeCashFlows}=await import("./site/expense-model.mjs");
 const fixtures=[
  ["Groceries","SUPER MARKET",20],["Supermarkets and grocery stores","Synthetic grocery",30],["SUPERMARKETS & GROCERY STORES","Synthetic grocer",40],["Meat supplies","Synthetic butcher",10],
  ["Cafes and restaurants","Synthetic restaurant",15],["Fast food stores","Synthetic takeaway",25],["餐饮外卖","Synthetic delivery",35],
  ["Clothing stores","Synthetic clothing",5],["Apparel and accessory stores","Synthetic apparel",10],["Shoe stores","Synthetic shoes",15],
  ["房屋维修","Synthetic repair",20],["Building and carpentry services","Synthetic builder",30],["Trade services (not elsewhere classified)","Synthetic trade",40],
  ["Public transport","Synthetic transit",5],["Bus and shuttle transport services","Synthetic bus",10],["Train and rail transport services","Synthetic train",15],
  ["Medical","Synthetic physician",15],["Pharmacies","Synthetic pharmacy",10],["Veterinary services","Synthetic vet",30],["Pets and related supplies, accommodation, and services","Synthetic pets",20],
  ["Travel","Synthetic trip",20],["Hotels, motels, and other temporary accommodation","Synthetic hotel",30],["Air transport services","Synthetic airline",40],
  ["Local government","Synthetic council",10],["Water and sanitation services","Synthetic water",11],["Electricity services","Synthetic power",12],["Internet services","Synthetic broadband",13],["Gas services","Synthetic gas",14],["Telecommunication services","Synthetic phone",15],["Insurance","Synthetic insurance",16],
  ["Tax payments","Synthetic IRD",40],["税费","Synthetic tax",5],["Bank fees","Synthetic fee",3],["银行费用及利息","Synthetic interest",2],
  ["未分类","Synthetic unknown",7],["Uncategorized","Synthetic unknown 2",8],["投资","Synthetic broker",500],["房贷及贷款还款","Synthetic mortgage",100],
  ["内部转账（已剔除）","Synthetic transfer",1000],["退款（已剔除）","Synthetic refund",-20],["Food","Unspecified food",3],["Financial services (not elsewhere classified)","Synthetic ambiguous finance",4]
 ];
 const rows=fixtures.map(([category,merchant,displayAmount])=>({category,merchant,displayAmount,date:"2025-03-01"}));
 const original=structuredClone(rows),result=filterExpenseDetails(rows,{groupConsumption:true});
 const totals=Object.fromEntries(result.groups.map(g=>[g.name,g.total]));
 assert.deepEqual(totals,{"Groceries":100,"餐饮外卖":75,"服饰鞋包":30,"房屋维修":90,"公共交通":30,"医疗":25,"宠物":50,"旅游":90,"住房固定开支":91,"税费":45,"银行费用及利息":5,"未分类支出":15,"投资":500,"房贷及贷款还款":100,"Food":3,"Financial services (not elsewhere classified)":4});
 assert.equal(result.count,rows.length-2);
 assert.equal(result.groups.reduce((n,g)=>n+g.total,0),rows.filter(r=>!r.category.includes("已剔除")).reduce((n,r)=>n+r.displayAmount,0));
 assert.equal(filterExpenseDetails(rows,{category:"Groceries",groupConsumption:true}).count,4);
 assert.equal(filterExpenseDetails(rows,{query:"Supermarkets and grocery stores",groupConsumption:true}).count,1);
 assert.equal(filterExpenseDetails(rows,{query:"Synthetic builder",groupConsumption:true}).groups[0].name,"房屋维修");
 assert.equal(filterExpenseDetails(rows,{category:"住房固定开支",groupConsumption:true}).count,7);
 assert.equal(expenseCategoryNames(rows).filter(n=>n==="Groceries").length,1);
 assert.ok(!expenseCategoryNames(rows).includes("Supermarkets and grocery stores"));
 assert.deepEqual(rows,original);
});

test("a verified same-month category refund nets all views without allocating a particular purchase",async()=>{
 const {summarizeCashFlows,summarizeCardSpend,filterExpenseDetails}=await import("./site/expense-model.mjs");
 const report={year:2025,firstDate:"2025-03-01",items:[
  {date:"2025-03-01",category:"Travel",merchant:"Synthetic vendor",amount:120,currency:"NZD",card:"amex"},
  {date:"2025-03-03",category:"Travel",merchant:"Synthetic vendor",amount:90,currency:"NZD",card:"amex"},
  {date:"2025-03-05",category:"Travel",merchant:"Synthetic vendor refund",amount:-50,currency:"NZD",card:"amex",refund:true},
  {date:"2025-03-06",category:"退款（已剔除）",merchant:"Unmatched refund",amount:-30,currency:"NZD",card:"amex",refund:true}
 ],cashFlows:[{date:"2025-03-01",category:"spend",amount:-120,currency:"NZD"},
  {date:"2025-03-03",category:"spend",amount:-90,currency:"NZD"},
  {date:"2025-03-05",category:"spend",amount:50,currency:"NZD"}]};
 for(const month of [null,3]){
  const x=summarizeExpenses(report,settings,{currency:"NZD"},today);
  assert.equal(x.total,160);assert.equal(x.months[2].total,160);
  assert.equal(summarizeCardSpend(x.rows).total,160);
  const grouped=filterExpenseDetails(x.rows,{groupConsumption:true});
  assert.equal(grouped.groups.length,1);assert.equal(grouped.groups[0].name,"旅游");
  assert.equal(grouped.groups[0].total,160);assert.equal(grouped.count,3);
  assert.deepEqual(grouped.groups[0].rows.map(r=>r.displayAmount),[120,90,-50]);
  const cash=summarizeCashFlows(report,settings,{currency:"NZD"},month,today);
  assert.equal(cash.outflow,160);assert.equal(cash.income,0);
 }
});
