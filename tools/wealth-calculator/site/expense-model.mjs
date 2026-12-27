// Actual bank expenses, not simulated future cash flows.
export const nzToday=(now=new Date())=>{
 const p=Object.fromEntries(new Intl.DateTimeFormat("en-NZ",{timeZone:"Pacific/Auckland",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(now).map(x=>[x.type,x.value]));
 return p.year+"-"+p.month+"-"+p.day;
};
const rates=p=>({NZD:1,AUD:Number.isFinite(p.fx)&&p.fx>0?1/p.fx:null,RMB:Number.isFinite(p.rmbfx)&&p.rmbfx>0?p.rmbfx:null,USD:Number.isFinite(p.usdfx)&&p.usdfx>0?p.usdfx:null});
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
// Current calendar-month consumption, nominal NZD, matching Cash Flow.
export function consumptionBudget(report,p,now=new Date()){
 const today=nzToday(now),month=today.slice(0,7);
 const valid=v=>Number.isFinite(v)&&v>=0&&v<=1e15;
 const holding=p.holdingCost??(["rates","insurance","repair"].every(k=>valid(p[k]))?p.rates+p.insurance+p.repair:null);
 if(!valid(holding)||!valid(p.nzLife)||!report||report.year!==Number(today.slice(0,4))||
  !Array.isArray(report.cashFlows)||!(report.transactionAccounts>0)||
  [report.unsupportedAccounts,report.inactiveAccounts,report.unreadyAccounts].some(n=>n!==0))return null;
 const refresh=new Date(report.oldestRefresh);
 if(!report.oldestRefresh||!Number.isFinite(refresh.getTime())||now-refresh>172800000||refresh-now>300000||nzToday(refresh).slice(0,7)!==month)return null;
 let sum=0;
 for(const row of report.cashFlows){
  if(!row||!["spend","unknown_out"].includes(row.category))continue;
  if(typeof row.date!=="string"||!/^\d{4}-\d{2}-\d{2}$/.test(row.date)||!Number.isFinite(row.amount))return null;
  if(!row.date.startsWith(month+"-")||row.date>today)continue;
  const amount=conversion(row,p,{currency:"NZD"});
  if(!Number.isFinite(amount))return null;
  sum-=amount;
 }
 const cents=v=>Math.round((v+Number.EPSILON)*100);
 const limit=cents(holding/12+p.nzLife),spent=cents(sum);
 if(!Number.isSafeInteger(limit)||!Number.isSafeInteger(spent))return null;
 return {month,limit:limit/100,spent:spent/100,excess:Math.max(0,spent-limit)/100};
}
// The private annual response is already reconciled by the bank service.
// Cash Flow aggregates identified IBKR transfers in nominal NZD, including signed withdrawals.
const investmentCache=new WeakMap();
export function investmentMonths(report,p,today=nzToday()){
 const year=report.year,asOf=Number(today.slice(0,4));
 const last=year<asOf?12:year===asOf?Number(today.slice(5,7)):0;
 const key=JSON.stringify([today,p.fx,p.rmbfx,p.usdfx]);
 const saved=investmentCache.get(report);
 if(saved?.key===key)return saved.result;
 const months=Array.from({length:last},(_,index)=>({month:index+1,actual:null}));
 const finish=error=>{
  const result={months,error};
  investmentCache.set(report,{key,result});
  return result;
 };
 const stamp=new Date(report.oldestRefresh);
 if(!Array.isArray(report.ibkrFlows)||!Array.isArray(report.cashFlows)||
    typeof report.firstDate!=="string"||!/^\d{4}-\d\d-\d\d$/.test(report.firstDate)||
    !(report.transactionAccounts>0)||!report.oldestRefresh||!Number.isFinite(stamp.getTime())||
    [report.unsupportedAccounts,report.inactiveAccounts,report.unreadyAccounts].some(n=>n!==0))
  return finish("账单缺失或账户未完整同步");
 const through=nzToday(stamp),covered=new Set(),missing=new Set(),sums=new Map();
 const valid=date=>typeof date==="string"&&/^\d{4}-(0[1-9]|1[0-2])-\d\d$/.test(date)&&Number(date.slice(0,4))===year;
 for(const row of report.cashFlows){
  if(valid(row?.date)&&row.date>=report.firstDate&&row.date<=today&&Number.isFinite(row.amount))
   covered.add(Number(row.date.slice(5,7)));
 }
 for(const row of report.ibkrFlows){
  if(!valid(row?.date)||!Number.isFinite(row.amount))return finish("投资现金流格式异常");
  if(row.date>today||row.date<report.firstDate)continue;
  const m=Number(row.date.slice(5,7)),amount=conversion(row,p,{currency:"NZD"});
  if(!Number.isFinite(amount))missing.add(m);
  else sums.set(m,(sums.get(m)??0)+amount);
 }
 for(const row of months){
  const m=row.month,current=year===asOf&&m===last;
  const end=current?today:year+"-"+String(m).padStart(2,"0")+"-"+new Date(Date.UTC(year,m,0)).getUTCDate();
  const start=end.slice(0,7)+"-01";
  // A sealed, covered month may have no activity at all. An empty or
  // truncated feed alone is not proof that the user invested zero.
  const sealed=typeof report.historicalThrough==="string"&&report.historicalThrough>=end;
  if(end>through||missing.has(m)||(!sums.has(m)&&
     (report.firstDate>start||(!covered.has(m)&&!sealed))))continue;
  row.actual=Math.round((sums.get(m)??0)*100)/100;
 }
 return finish(missing.size?"缺少换算汇率":months.some(row=>row.actual===null)?"部分月份缺少完整账单":null);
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
const HOUSEHOLD_GROUP="住房固定开支";
// Present only identifiable household bills under 住房固定开支. Preserve
// the bank's original category and merchant; matched transfers, loan and investment
// records are never reclassified. Explicit provider labels may disambiguate
// a generic or uncategorised utility transaction.
export function consumptionSubcategory(row){
 if(isExcluded(row)||["投资","房贷及贷款还款","银行费用及利息"].includes(detailCategoryName(row)))return null;
 const category=String(row.category??"").trim(),group=String(row.group??"").trim();
 // A confirmed trade invoice outranks a broad upstream Utilities group.
 if(category==="房屋维修")return null;
 const merchant=String(row.merchant??"");
 const evidence=category+" "+merchant;
 // The owner groups the Local Government category as council rates, even
 // where the bank description does not contain the word rates.
 if(/^(?:local\s+government|rates|property rates?|(?:auckland\s+)?council rates?|local authority rates?|municipal rates?)$/i.test(category)||/地税|市政费|\b(?:property rates?|council rates?|local authority rates?|municipal rates?)\b/i.test(evidence))return "地税";
 if(detailCategoryName(row)==="税费")return null;
 if(/保险|保费|\b(?:insurance|insurance premiums?)\b/i.test(evidence)||/^southern cro(?:ss)?(?:\s+(?:health society|card number|insurance)|$)/i.test(merchant)||/^tower(?:\s+card number|$)/i.test(merchant))return "保险";

 if(/水费|水务|水账单|\b(?:watercare|water bills?|water supply|water sewerage|water utilities|water and wastewater|water and sanitation services)\b/i.test(evidence)||/^water$/i.test(category))return "水费";
 if(/电费|电力|\b(?:powershop|electricity|power bills?|electric power|electric utilities|mercury energy|contact energy|genesis energy|meridian energy)\b/i.test(evidence)||/^power$/i.test(category))return "电费";
 // INTERNET in the Westpac transaction channel is not merchant evidence.
 const utilityEvidence=category+" "+merchant.replace(/\bWBC\s+(?:INTERNET\s+)?BILL\s+PAYMENT\b/gi,"");
 if(/网费|宽带|网络服务|互联网|\b(?:skinny|broadband|internet|fibre broadband|fiber broadband)\b/i.test(utilityEvidence))return "网费";
 if(/^(?:gas services|gas bills?|燃气费)$/i.test(category))return "燃气费";
 if(/^(?:telecommunication services|telecommunications|mobile phone services|phone services|电话费|通信费)$/i.test(category))return "通信费";
 if(/水电网|公用事业|\butilities\b/i.test(category+" "+group))return "水电网（待细分）";
 return null;
}
// Unknown expenses remain part of overall consumption, but are a
// standalone detail category, not an assumed household bill.
// Exact, normalized category aliases rather than merchant guesses. Reviewed
// against Akahu's public NZFCC expense taxonomy (2026.12.18). Keep useful
// spending distinctions; never use the broad personal_finance group to infer
// a specific purchase. Raw descriptions/categories remain available to search.
const categoryKey=value=>String(value??"").normalize("NFKC").trim().toLowerCase()
 .replace(/&/g," and ").replace(/[éèê]/g,"e").replace(/[,，]/g," ").replace(/\s+/g," ");
const CATEGORY_ALIASES=[
 ["Groceries",["grocery","grocery store","grocery stores","supermarket","supermarkets","supermarket shopping","supermarkets and grocery stores","超市","超市购物","生鲜超市","meat supplies","fish and seafood supplies","specialty food stores","meal kit stores"]],
 ["餐饮外卖",["dining","dining out","eating out","restaurant","restaurants","restaurants and cafes","cafes and restaurants","cafe and restaurant","cafe","cafes","takeaway","takeaways","fast food","fast food stores","food delivery","caterers","餐饮","外卖","餐厅","餐馆"]],
 ["零食甜品",["ice cream gelato nut and confectionary stores","confectionery stores","snacks","desserts"]],
 ["服饰鞋包",["apparel and accessory stores","child and infant clothing","clothing alteration and repair","clothing rental","clothing stores","shoe stores","uniforms and commercial clothing","clothing","apparel","footwear","服装","鞋服"]],
 ["个人护理",["cosmetic supplies","haircuts and treatments","cosmetic health spas and relaxation massage services","beauty","personal care","美容美发"]],
 ["教育",["education","education (not elsewhere classified)","primary and secondary schools","universities professional schools and other tertiary education","performing art training","学费"]],
 ["书刊",["book stores","libraries","newspapers magazines and literary subscriptions","books","bookstores"]],
 ["医疗",["chiropodists and podiatrists","chiropractors and osteopaths","dental and medical laboratories","dental services","doctors and physicians","hospices","hospitals and emergency care","medical products and supplies (not elsewhere classified)","medical services (not elsewhere classified)","optometrists and eyewear","pharmacies","physiotherapy and massage therapy","psychology psychiatric counselling and other mental health services","healthcare","medical"]],
 ["运动健身",["gyms fitness aquatic facilities yoga pilates","sports and athletic clubs","sports equipment and supplies","golf courses","fitness","gym"]],
 ["宠物",["veterinary services","pets and related supplies accommodation and services","pets","pet supplies","vet"]],
 ["房屋维修",["building and carpentry services","building supplies","concrete services","electrical supplies and services","fireplaces and supplies","floor covering stores","hardware equipment and supplies","heating cooling and ventilation equipment and services","landscaping garden and horticultural services","masonry stonework tiling plastering and insulation services","painting supplies and services","plumbing and gasfitting supplies and services","roofing services","trade services (not elsewhere classified)","home repair","home maintenance","building services"]],
 ["家居用品",["curtains blinds and window coverings","appliance and furniture rentals","furniture","home furnishings","home furnishing and repair stores","household goods"]],
 ["家政清洁",["cleaning sanitation and pest control services","laundry and drycleaning","waste and recycling services","cleaning","laundry"]],
 ["电子产品",["computer equipment","electronic and appliance stores","appliance repair and services","consumer electronics repair and services","electronics","computer supplies"]],
 ["日常购物",["general retail stores","variety stores","specialty retail stores (not elsewhere classified)","secondhand and opportunity stores","general retail","shopping","retail","gift and souvenir stores","duty free stores"]],
 ["旅游",["air transport services","airports","hotels motels and other temporary accommodation","motor parks campgrounds holiday parks recreational camps","travel agencies and tour operators","travel","flights","airlines","hotels"]],
 ["娱乐休闲",["attractions museums zoos amusement parks circuses exhibits","cinemas","entertainment (not elsewhere classified)","events and tickets (not elsewhere classified)","theatre concerts and other artistic performances","entertainment","movies","events"]],
 ["游戏",["digital gaming products and services","hobby toy and physical game stores","gaming","video games"]],
 ["数字订阅与软件",["media and entertainment streaming services","personal software (not elsewhere classified)","business software and cloud services","streaming","software","digital subscriptions"]],
 ["酒类与酒吧",["bars pubs nightclubs","liquor stores","wineries breweries and distilleries","alcohol","bars"]],
 ["公共交通",["boat transport services","bus and shuttle transport services","train and rail transport services","public transport","public transportation","bus","train","ferry"]],
 ["出租车与网约车",["taxi rideshare and on-demand transport services","taxi","rideshare","ride sharing"]],
 ["汽车维修保养",["automotive body repair and painting services","automotive parts and accessories","automotive repair and servicing","towing services","tyre stores","car maintenance","vehicle maintenance","auto repair"]],
 ["燃油及充电",["fuel stations","electric vehicle charging services","fuel","petrol","gas stations","ev charging"]],
 ["停车及路桥费",["parking services","toll fees","parking","tolls"]],
 ["车辆租赁",["car and motorcycle rentals","car rental","vehicle rental"]],
 ["车辆相关",["car truck and motorcycle dealers","vehicle dealers (not elsewhere classified)","car dealers"]],
 ["邮寄快递",["courier and freight delivery services","postal services","courier","postage","shipping"]],
 ["专业服务",["professional services (not elsewhere classified)","business services (not elsewhere classified)","management consulting","legal services","accountancy bookkeeping auditing and tax services","professional services"]],
 ["园艺用品",["agricultural supplies","nurseries and garden supplies","garden supplies"]],
 ["艺术及手工",["art and craft supplies","art stores dealers and galleries","fabric sewing knitting and related supplies"]],
 ["办公用品",["stationery and office supplies","stationery","office supplies"]],
 ["珠宝钟表",["watch clock and jewellery stores and services","jewellery","jewelry"]],
 ["便利店",["convenience stores","convenience store"]],
 ["烘焙食品",["bakeries","bakery"]],
 ["物业管理费",["body corporate","body corporate fees"]],
 ["捐赠",["welfare and charity","charity","donations"]],
 ["房租",["rent for permanent accommodation","rent","租金"]],
 ["银行费用及利息",["bank fees","bank charges","bank fees and interest","bank interest","interest charges","banking fees"]],
 ["税费",["tax","tax payments","taxes"]],
 ["未分类支出",["未分类","unclassified","unclassifiable","uncategorized","uncategorised","unknown expense"]]
];
const CATEGORY_NAMES=new Map(CATEGORY_ALIASES.flatMap(([name,aliases])=>[name,...aliases].map(alias=>[categoryKey(alias),name])));
function detailCategoryName(row){
 const category=String(row.category??"").trim();
 return CATEGORY_NAMES.get(categoryKey(category))??(category||"未分类支出");
}
export function expenseCategoryNames(rows){
 const names=new Set();
 for(const row of rows){
  if(isExcluded(row))continue;
  const sub=consumptionSubcategory(row);
  if(sub){names.add(HOUSEHOLD_GROUP);names.add(sub);}else names.add(detailCategoryName(row));
 }
 return [...names].sort((a,b)=>a.localeCompare(b));
}
function groupBy(rows,keyFor){
 const groups=new Map();
 for(const row of rows){
  if(isExcluded(row))continue;
  const key=keyFor(row),entry=groups.get(key)??{name:key,total:0,rows:[]};
  entry.total+=row.displayAmount;entry.rows.push(row);groups.set(key,entry);
 }
 return [...groups.values()].sort((a,b)=>b.total-a.total||a.name.localeCompare(b.name)).map(g=>({...g,rows:g.rows.sort((a,b)=>b.date.localeCompare(a.date))}));
}
export function groupExpenses(rows){return groupBy(rows,row=>row.category||"未分类");}
function groupConsumptionExpenses(rows){
 const consumption=[],rest=[];
 for(const row of rows){if(isExcluded(row))continue;(consumptionSubcategory(row)!==null?consumption:rest).push(row);}
 const groups=groupBy(rest,detailCategoryName);
 if(consumption.length){
  const children=groupBy(consumption,consumptionSubcategory);
  groups.push({name:HOUSEHOLD_GROUP,total:children.reduce((sum,g)=>sum+g.total,0),rows:consumption,children});
 }
 return groups;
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
  const kind=row.category==="unknown_out"?"spend":row.category;
  totals.set(kind,(totals.get(kind)??0)+amount);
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
export function filterExpenseDetails(rows,{category="",query="",sort="amount-desc",groupConsumption=false}={}){
 const needle=String(query).trim().toLocaleLowerCase();
 const filtered=rows.filter(row=>{
  const sub=groupConsumption?consumptionSubcategory(row):null,detailName=groupConsumption?(sub??detailCategoryName(row)):row.category;
  return !isExcluded(row)&&(!category||(sub!==null?(category===HOUSEHOLD_GROUP||sub===category):detailName===category))&&(!needle||
   [row.merchant,row.category,row.group,row.date,detailName,sub,sub!==null?HOUSEHOLD_GROUP:null].some(value=>String(value??"").toLocaleLowerCase().includes(needle)));
 });
 const groups=groupConsumption?groupConsumptionExpenses(filtered):groupExpenses(filtered),sortRows=(a,b)=>{
  if(sort==="date-asc")return a.date.localeCompare(b.date)||b.displayAmount-a.displayAmount;
  if(sort==="date-desc")return b.date.localeCompare(a.date)||b.displayAmount-a.displayAmount;
  return (sort==="amount-asc"?a.displayAmount-b.displayAmount:b.displayAmount-a.displayAmount)||b.date.localeCompare(a.date);
 };
 const sortGroups=(a,b)=>{
  if(sort==="date-asc")return a.rows[0].date.localeCompare(b.rows[0].date)||a.name.localeCompare(b.name);
  if(sort==="date-desc")return b.rows[0].date.localeCompare(a.rows[0].date)||a.name.localeCompare(b.name);
  return (sort==="amount-asc"?a.total-b.total:b.total-a.total)||a.name.localeCompare(b.name);
 };
 for(const g of groups){g.rows.sort(sortRows);if(g.children){for(const child of g.children)child.rows.sort(sortRows);g.children.sort(sortGroups);}}
 groups.sort(sortGroups);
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
