// Actual bank expenses, not simulated future cash flows.
export const nzToday=()=>{
 const p=Object.fromEntries(new Intl.DateTimeFormat("en-NZ",{timeZone:"Pacific/Auckland",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date()).map(x=>[x.type,x.value]));
 return p.year+"-"+p.month+"-"+p.day;
};
const rates=p=>({NZD:1,AUD:Number.isFinite(p.fx)&&p.fx>0?1/p.fx:null,RMB:Number.isFinite(p.rmbfx)&&p.rmbfx>0?p.rmbfx:null,USD:Number.isFinite(p.usdfx)&&p.usdfx>0?p.usdfx:null});
const monthSerial=d=>Number(d.slice(0,4))*12+Number(d.slice(5,7))-1;
function conversion(row,p,views,today){
 const rate=rates(p),from=row.currency==="CNY"?"RMB":row.currency;
 const source=rate[from],target=rate[views.currency];
 if(!(source>0&&target>0))return null;
 const inflation=Number.isFinite(p.inflation)?p.inflation:2;
 const elapsed=Math.max(0,monthSerial(today)-monthSerial(row.date))/12;
 return row.amount*target/source*(views.real?Math.pow(1+inflation/100,elapsed):1);
}
export function summarizeExpenses(report,p,views,today=nzToday()){
 if(!report||!Array.isArray(report.items)||!Number.isInteger(report.year))throw Error("Invalid report");
 const months=Array.from({length:12},(_,i)=>({month:i+1,total:0,count:0,rows:[],known:false}));
 let missingFx=0;
 for(const row of report.items){
  if(!row||typeof row.category!=="string"||typeof row.merchant!=="string"||typeof row.date!=="string"||!/^\d{4}-(0[1-9]|1[0-2])-\d{2}$/.test(row.date)||Number(row.date.slice(0,4))!==report.year||!Number.isFinite(row.amount))throw Error("Invalid transaction");
  const amount=conversion(row,p,views,today);
  if(amount===null){missingFx++;continue;}
  const m=months[Number(row.date.slice(5,7))-1];m.rows.push({...row,displayAmount:amount});m.total+=amount;m.count++;
 }
 const first=typeof report.firstDate==="string"&&report.firstDate.startsWith(String(report.year))?Number(report.firstDate.slice(5,7)):null;
 const currentYear=Number(today.slice(0,4)),end=report.year<currentYear?12:report.year===currentYear?Number(today.slice(5,7)):0;
 // Absence before first available bank transaction is not proof of no spending.
 for(const m of months)m.known=m.month<=end&&(m.count>0||first!==null&&m.month>=first);
 const rows=months.flatMap(m=>m.rows);
 return {total:rows.reduce((n,r)=>n+r.displayAmount,0),months,rows,missingFx};
}
export function groupExpenses(rows){
 const groups=new Map();
 for(const row of rows){
  const key=row.category||"未分类",entry=groups.get(key)??{name:key,total:0,rows:[]};
  entry.total+=row.displayAmount;entry.rows.push(row);groups.set(key,entry);
 }
 return [...groups.values()].sort((a,b)=>b.total-a.total||a.name.localeCompare(b.name)).map(g=>({...g,rows:g.rows.sort((a,b)=>b.date.localeCompare(a.date))}));
}
