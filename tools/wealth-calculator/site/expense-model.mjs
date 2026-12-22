// Actual bank expenses, not simulated future cash flows.
export const nzToday=()=>{
 const p=Object.fromEntries(new Intl.DateTimeFormat("en-NZ",{timeZone:"Pacific/Auckland",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date()).map(x=>[x.type,x.value]));
 return p.year+"-"+p.month+"-"+p.day;
};
const rates=p=>({NZD:1,AUD:Number.isFinite(p.fx)&&p.fx>0?1/p.fx:null,RMB:Number.isFinite(p.rmbfx)&&p.rmbfx>0?p.rmbfx:null,USD:Number.isFinite(p.usdfx)&&p.usdfx>0?p.usdfx:null});
// Independent NZD market reference; never import or update simulator settings.
export const expenseFxEndpoint="https://api.frankfurter.dev/v2/rates?base=NZD&quotes=AUD,CNY,USD&providers=ecb";
export const expenseRates=rates;
export function parseExpenseFx(rows){
 if(!Array.isArray(rows))throw Error("Invalid FX response");
 const quotes={};
 for(const currency of ["AUD","CNY","USD"]){
  const matching=rows.filter(x=>x?.base==="NZD"&&x?.quote===currency);
  if(matching.length!==1||!Number.isFinite(matching[0].rate)||matching[0].rate<=0)throw Error("Invalid FX rate");
  quotes[currency]=matching[0];
 }
 const date=quotes.AUD.date;
 if(typeof date!=="string"||!/^\d{4}-\d{2}-\d{2}$/.test(date)||!Number.isFinite(Date.parse(date))||Object.values(quotes).some(q=>q.date!==date))throw Error("Invalid FX date");
 const fx=1/quotes.AUD.rate;
 if(!Number.isFinite(fx)||fx<=0)throw Error("Invalid FX reciprocal");
 return {date,fx,rmbfx:quotes.CNY.rate,usdfx:quotes.USD.rate};
}
const isExcluded=row=>String(row.category??"").includes("已剔除");
export const isSpendingCategory=category=>category!=="投资"&&!String(category??"").includes("已剔除");
// Actual bills are posted nominal amounts, independent of projected purchasing power.
function conversion(row,p,views){
 const rate=rates(p),from=row.currency==="CNY"?"RMB":row.currency,to=views.currency==="CNY"?"RMB":views.currency;
 if(!Object.hasOwn(rate,from)||!Object.hasOwn(rate,to))return null;
 if(from===to)return row.amount; // Native currency requires neither CPI nor an exchange rate.
 const source=rate[from],target=rate[to];
 if(!(source>0&&target>0))return null;
 return row.amount*target/source;
}
export function summarizeExpenses(report,p,views,today=nzToday()){
 if(!report||!Array.isArray(report.items)||!Number.isInteger(report.year))throw Error("Invalid report");
 const months=Array.from({length:12},(_,i)=>({month:i+1,total:0,count:0,rows:[],known:false}));
 let missingFx=0;
 for(const row of report.items){
  if(!row||typeof row.category!=="string"||typeof row.merchant!=="string"||typeof row.date!=="string"||!/^\d{4}-(0[1-9]|1[0-2])-\d{2}$/.test(row.date)||Number(row.date.slice(0,4))!==report.year||!Number.isFinite(row.amount))throw Error("Invalid transaction");
  if(isExcluded(row))continue; // Excluded transfers/refinance are not spending details.
  const amount=conversion(row,p,views);
  if(amount===null){missingFx++;continue;}
  const m=months[Number(row.date.slice(5,7))-1];m.rows.push({...row,displayAmount:amount});
  // Broker investments are displayed separately, not part of spending totals.
  if(isSpendingCategory(row.category)){m.total+=amount;m.count++;}
 }
 const first=typeof report.firstDate==="string"&&report.firstDate.startsWith(String(report.year))?Number(report.firstDate.slice(5,7)):null;
 const currentYear=Number(today.slice(0,4)),end=report.year<currentYear?12:report.year===currentYear?Number(today.slice(5,7)):0;
 // Absence before first available bank transaction is not proof of no spending.
 for(const m of months)m.known=m.month<=end&&(m.count>0||first!==null&&m.month>=first);
 const rows=months.flatMap(m=>m.rows);
 return {total:months.reduce((n,m)=>n+m.total,0),months,rows,missingFx};
}
export function groupExpenses(rows){
 const groups=new Map();
 for(const row of rows){
  if(isExcluded(row))continue;
  const key=row.category||"未分类",entry=groups.get(key)??{name:key,total:0,rows:[]};
  entry.total+=row.displayAmount;entry.rows.push(row);groups.set(key,entry);
 }
 return [...groups.values()].sort((a,b)=>b.total-a.total||a.name.localeCompare(b.name)).map(g=>({...g,rows:g.rows.sort((a,b)=>b.date.localeCompare(a.date))}));
}

// Positive amounts enter the linked bank accounts; negative amounts leave.
// A refund reduces its expense bucket, and a net refund becomes an inflow,
// never a negative pie slice. Deposits/withdrawals are not investment gains.
export const cashKinds = {
 salary:["工资","in","light-dark(#287a3e,#83df98)"],rent:["房租收入","in","light-dark(#007f79,#5bdac8)"],
 recurring_in:["\u5468\u671f\u6027\u5165\u8d26\uff08\u5f85\u6838\u5bf9\uff09","in","light-dark(#436b8c,#abc8e7)"],
 bond_in:["租房押金","in","light-dark(#725428,#d9bc7c)"],
 other_in:["其他入账","in","light-dark(#2458b8,#729cf1)"],broker_out:["投资转回","in","light-dark(#7243ba,#bd9bff)"],
 transfer_in:["其他转入","in","light-dark(#52657b,#a6b8d0)"],
 spend:["消费","out","light-dark(#b22b2d,#e77570)"],invest:["投资","out","light-dark(#707817,#c8d771)"],
 loan:["房贷及贷款还款","out","light-dark(#a75504,#ffb45b)"],tax:["税费","out","light-dark(#ad3156,#d590b2)"],
 unknown_out:["未分类支出","out","light-dark(#526389,#b3a5d4)"],transfer_out:["其他转出","out","light-dark(#52657b,#9aa3a8)"]
};
export function summarizeIncomeDetails(report,p,views,month=null){
 if(!Array.isArray(report.incomeItems))return null;
 const rows=[];let missingFx=0;
 for(const row of report.incomeItems){
  if(!row||!["salary","rent","other_in","broker_out","bond_in","recurring_in"].includes(row.category)||typeof row.merchant!=="string"||
     typeof row.date!=="string"||!/^\d{4}-(0[1-9]|1[0-2])-\d{2}$/.test(row.date)||Number(row.date.slice(0,4))!==report.year||!Number.isFinite(row.amount)||row.amount<=0)throw Error("Invalid income detail");
  if(month!==null&&Number(row.date.slice(5,7))!==month)continue;
  const amount=conversion(row,p,views);if(amount===null){missingFx++;continue;}
  rows.push({...row,category:cashKinds[row.category][0],displayAmount:amount});
 }
 return {rows,missingFx};
}
export function summarizeCashFlows(report,p,views,month=null,today=nzToday()){
 if(!Array.isArray(report.cashFlows))return null; // Older backend: do not invent missing income.
 const totals=new Map();let missingFx=0,records=0;
 for(const row of report.cashFlows){
  if(!row||!Object.hasOwn(cashKinds,row.category)||typeof row.date!=="string"||!/^\d{4}-(0[1-9]|1[0-2])-\d{2}$/.test(row.date)||Number(row.date.slice(0,4))!==report.year||!Number.isFinite(row.amount))throw Error("Invalid cash flow");
  if(cashKinds[row.category][1]==="in"&&row.amount<0)throw Error("Invalid cash inflow");
  if(month!==null&&Number(row.date.slice(5,7))!==month)continue;
  records++;
  const amount=conversion(row,p,views);
  if(amount===null){missingFx++;continue;}
  totals.set(row.category,(totals.get(row.category)??0)+amount);
 }
 const groups=[],unresolved=[];
 for(const [key,[label,direction,color]] of Object.entries(cashKinds)){
  const amount=totals.get(key)??0;
  if(Math.abs(amount)<1e-8)continue;
  const actual=amount>0?"in":"out";
  (key==="transfer_in"||key==="transfer_out"?unresolved:groups).push({key,label:actual===direction?label:label+"净退款",direction:actual,color,value:Math.abs(amount)});
 }
 const income=groups.filter(g=>g.direction==="in").reduce((v,g)=>v+g.value,0),
  outflow=groups.filter(g=>g.direction==="out").reduce((v,g)=>v+g.value,0);
 return {groups,income,outflow,net:income-outflow,unresolved,missingFx,records};
}

// Details filters never feed the full-period cash-flow totals.
export function filterExpenseDetails(rows,{category="",query="",sort="amount-desc"}={}){
 const needle=String(query).trim().toLocaleLowerCase();
 const filtered=rows.filter(row=>!isExcluded(row)&&(!category||row.category===category)&&(!needle||
  [row.merchant,row.category,row.group,row.date].some(value=>String(value??"").toLocaleLowerCase().includes(needle))));
 const groups=groupExpenses(filtered),sortRows=(a,b)=>{
  if(sort==="date-asc")return a.date.localeCompare(b.date)||b.displayAmount-a.displayAmount;
  if(sort==="date-desc")return b.date.localeCompare(a.date)||b.displayAmount-a.displayAmount;
  return (sort==="amount-asc"?a.displayAmount-b.displayAmount:b.displayAmount-a.displayAmount)||b.date.localeCompare(a.date);
 };
 for(const g of groups)g.rows.sort(sortRows);
 groups.sort((a,b)=>{
  if(sort==="date-asc")return a.rows[0].date.localeCompare(b.rows[0].date)||a.name.localeCompare(b.name);
  if(sort==="date-desc")return b.rows[0].date.localeCompare(a.rows[0].date)||a.name.localeCompare(b.name);
  return (sort==="amount-asc"?a.total-b.total:b.total-a.total)||a.name.localeCompare(b.name);
 });
 return {groups,count:filtered.length};
}

// Combined Amex + Westpac Platinum card spend by month. Card purchases only:
// repayments are internal transfers and never enter these rows.
export function summarizeCardSpend(rows){
 const months=Array.from({length:12},(_,i)=>({month:i+1,amex:0,platinum:0,total:0,count:0}));
 for(const row of rows){
  if(row.card!=="amex"&&row.card!=="platinum")continue;
  const m=months[Number(row.date.slice(5,7))-1];
  m[row.card]+=row.displayAmount;m.total+=row.displayAmount;m.count++;
 }
 return {months,total:months.reduce((n,m)=>n+m.total,0),
  amex:months.reduce((n,m)=>n+m.amex,0),platinum:months.reduce((n,m)=>n+m.platinum,0)};
}
