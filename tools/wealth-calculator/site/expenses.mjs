import {logDiagnostic} from "./diagnostics.mjs";
import {nzToday,investmentMonths,investmentYear,summarizeExpenses,summarizeIncomeDetails,filterExpenseDetails,summarizeCashFlows,summarizeCardSpend,isSpendingCategory,expenseCategoryNames} from "./expense-model.mjs";
import {connectFx} from "./fx.mjs";
import {connectPlan,roadmapFx} from "./plan.mjs";
import {loadSettings,normalizeViews,storeSettings,storageKey} from "./parameters.mjs";
import {arc,pie} from "./d3-charts.mjs";
import {scrubPlot} from "./chart-interaction.mjs";

// One in-memory report per year for both panels. Never persist bank data.
const reports=new Map();
let goalListener,expenseListener,midnight;
async function readReport(year,force){
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),60000);
 let received=false;
 function unavailable(code,message){
  logDiagnostic(code);return {error:message};
 }
 try{
  const u=new URL("./api/expenses",location.href);u.searchParams.set("year",year);if(force)u.searchParams.set("refresh","1");
  const r=await fetch(u,{signal:controller.signal,cache:"no-store",credentials:"same-origin",mode:"same-origin",redirect:"error",referrerPolicy:"no-referrer"});
  if(r.status===401||r.status===403)return unavailable("expense-http","无法读取账单，请确认私网访问权限后重试。");
  if(r.status===404)return unavailable("expense-http","未找到账单服务，请确认使用的是已授权的私网入口。");
  if(!r.ok)return unavailable("expense-http","账单服务暂不可用，请稍后重试。若持续失败，请检查 Akahu 连接。");
  if(!r.headers.get("content-type")?.includes("application/json"))return unavailable("expense-http","未收到银行账单，请检查私网连接和登录状态后重试。");
  // WebKit can reject Response.json() with the same TypeError as a failed
  // fetch. Separate reading the body from parsing the received report.
  const body=await r.text();
  received=true;
  const value=JSON.parse(body);
  if(value?.year!==year||!Array.isArray(value.items))return unavailable("expense-invalid","账单格式异常，请稍后重试。");
  return {value};
 }catch{
  if(controller.signal.aborted)return unavailable("expense-timeout","读取超时，请重试。");
  if(received)return unavailable("expense-invalid","账单格式异常，请稍后重试。");
  return unavailable("expense-network","无法连接账单服务，请检查网络后重试。");
 }finally{clearTimeout(timer);}
}
function annualReport(year,force=false,fromGoal=false){
 const cached=reports.get(year);
 const day=nzToday();
 if(cached?.day===day&&(cached.pending||(!force&&cached.until>Date.now())))return cached;
 const entry={pending:true,day};
 reports.set(year,entry);
 entry.done=readReport(year,force).then(result=>{
  entry.pending=false;
  // Do not retry a failed read on every keystroke or tab switch.
  entry.until=Date.now()+(result.value?300000:30000);
  entry.failed=!!result.error;
  return result;
 });
 if(!fromGoal)goalListener?.(year,entry);
 expenseListener?.(year,entry);
 return entry;
}

window.addEventListener("online",()=>{for(const entry of reports.values())if(entry.failed)entry.until=0;});
export function showMonthly(el,route,p,unit,active){
 const today=nzToday(),current=Number(today.slice(0,4));
 const fmt=new Intl.NumberFormat("zh-CN",{style:"currency",currency:unit==="RMB"?"CNY":unit,currencyDisplay:"code"});
 const rate=roadmapFx(p,unit);
 const money=n=>n===null||!rate?"—":fmt.format(n*rate);
 const signed=n=>n===null||!rate?"—":(n>0?"+":"")+money(n);
 const host=el.targetHistory;
 const make=(tag,text,cls)=>{const e=document.createElement(tag);e.textContent=text;if(cls)e.className=cls;return e;};
 clearTimeout(midnight);
 function checkDay(){
  if(!active()||document.hidden||el.roadmap.hidden)return;
  if(nzToday()!==today)showMonthly(el,route,p,unit,active);
  else midnight=setTimeout(checkDay,60000);
 }
 midnight=setTimeout(checkDay,60000);
 const key=p.start+"-"+current;
 el.retryGoal.hidden=true;
 el.retryGoal.onclick=()=>{reports.delete(current);annualReport(current);};
 if(host.dataset.period!==key){
  host.dataset.period=key;host.replaceChildren();
  for(let year=current;year>=p.start;year--){
   const d=document.createElement("details");d.dataset.investYear=year;
   const summary=make("summary","");
   summary.append(make("b",year+" 年"),make("span","展开查看月度记录"));
   d.append(summary,make("div","","invest-body"));host.append(d);
  }
 }
 function paint(d,year,report,issue){
  const actuals=report?investmentMonths(report,p,today):null;
  const data=investmentYear(year,route,p,actuals,today);
  const message=issue||actuals?.error||(!rate?"等待显示汇率":"");
  const summary=d.querySelector("summary span");
  const partial=data.known<data.rows.length;
  summary.textContent=(data.target===null?(year===p.start?"基准年":"模拟期外"):"计划 "+money(data.target))+
   " · "+(data.known?"实际 "+money(data.actual):"实际待核对")+
   (partial?"（已核对 "+data.known+"/"+data.rows.length+" 个月）":"")+
   (data.comparable?" · "+data.achieved+"/"+data.comparable+" 月达标":"");
  if(year===current){
   const row=data.rows.at(-1);
   el.retryGoal.hidden=!issue||issue==="正在核对现金流…";
   el.targetMonth.textContent=row.month+" 月计划";
   el.targetPlan.textContent=money(row.target);
   el.targetActual.textContent=money(row.actual);
   el.targetGap.dataset.reached=String(row.status==="已达标");
   el.targetGap.textContent=!rate?"等待汇率":row.status==="进行中"?"还差 "+money(-row.gap):
    row.status==="已达标"&&row.gap>0?"已达标 · 超出 "+money(row.gap):row.status;
   el.targetBar.hidden=!(row.target>0&&row.actual!==null);
   if(!el.targetBar.hidden)el.targetBar.value=Math.min(1,Math.max(0,row.actual/row.target));
   el.targetNote.textContent=message||(year===p.start?"起始年为年底资产基准，次年 1 月起有计划。":
    "截至 "+today+" · 按新西兰月份和当前路线核对，未结束月份不判未达标。");
  }
  const body=d.querySelector(".invest-body");
  body.replaceChildren();
  if(message&&year!==current)body.append(make("small",message));
  if(year!==current&&reports.get(year)?.failed){
   const retry=make("button","重新核对 "+year+" 年","secondary");
   retry.type="button";
   retry.onclick=()=>{reports.delete(year);annualReport(year);};
   body.append(retry);
  }
  const table=make("table","");table.setAttribute("aria-label",year+" 年每月定投（"+unit+"）");
  const head=table.createTHead().insertRow();
  for(const name of ["月份","计划","实际","差额","进度"])head.append(make("th",name));
  const tbody=table.createTBody();
  for(const row of data.rows.slice().reverse()){
   const tr=tbody.insertRow();
   const label=make("th",row.month+" 月");label.scope="row";tr.append(label);
   for(const [i,text] of [money(row.target),money(row.actual),signed(row.gap),row.status].entries()){
    const cell=tr.insertCell();cell.textContent=text;cell.dataset.label=head.cells[i+1].textContent;
   }
   tr.dataset.state=row.status;
  }
  body.append(table);
 }
 async function show(year,entry){
  if(!active())return;
  const d=host.querySelector('[data-invest-year="'+year+'"]');
  if(!d||(!d.open&&year!==current))return;
  if(entry.pending)paint(d,year,null,"正在核对现金流…");
  const {value,error}=await entry.done;
  if(active()&&reports.get(year)===entry)paint(d,year,value,error);
 }
 function loadYear(d){
  const year=Number(d.dataset.investYear);
  if(year<current-15){paint(d,year,null,"超出现金流可查询的年份范围");return;}
  const entry=annualReport(year,false,true);
  void show(year,entry);
 }
 goalListener=show;
 for(const d of host.children){
  d.ontoggle=()=>{if(d.open&&active())loadYear(d);};
  if(d.open||Number(d.dataset.investYear)===current)loadYear(d);
  else d.querySelector("summary span").textContent="展开查看月度记录";
 }
}

// The same renderer can be mounted in a simulator tab or the legacy URL.
function mountExpenses(root,embedded=false){
const $=id=>root.querySelector("#"+id),today=nzToday(),thisYear=Number(today.slice(0,4));
const create=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==null)n.textContent=text;if(cls)n.className=cls;return n;};
// Cash flow shares only the display currency and validated reference rates.
// Bank records and the calendar-year/month selection never enter simulator settings.
let currency="NZD",reference={},report=null,month=null,request=null,detailRows=[],incomeRows=null,displayKey;
const money=v=>new Intl.NumberFormat("zh-CN",{style:"currency",currency:currency==="RMB"?"CNY":currency,currencyDisplay:"code",minimumFractionDigits:2,maximumFractionDigits:2}).format(v);
for(let y=thisYear;y>=thisYear-15;y--)$("expenseYear").append(new Option(String(y),String(y)));
function reloadDisplay(){
 const settings=loadSettings();
 currency=settings.views.currency;
 reference=settings.parameters;
 if(!embedded)$("expenseCurrency").value=currency;
 const key=JSON.stringify([currency,reference.fx,reference.rmbfx,reference.usdfx]);
 if(displayKey!==key){displayKey=key;render();}
}
if(!embedded)$("expenseCurrency").addEventListener("change",e=>{
 const settings=loadSettings();
 settings.views=normalizeViews({currency:e.target.value},settings.parameters,settings.views);
 storeSettings(settings);
 reloadDisplay();
});
window.addEventListener("storage",e=>{if(e.key===storageKey||e.key===null)reloadDisplay();});
window.addEventListener("wealth-settings-changed",reloadDisplay);
window.addEventListener("pageshow",reloadDisplay);
$("expenseAll").addEventListener("click",()=>{month=null;render();$("expenseAll").focus();});
$("expenseYear").addEventListener("change",()=>{month=null;load();});
$("expenseRefresh").addEventListener("click",()=>load(true));
for(const id of ["expenseFilter","expenseSort","expenseSearch"])$(id).addEventListener(id==="expenseSearch"?"input":"change",renderDetails);
function detail(group,denominator,isIncome=false,opened=new Set(),parentKey=""){
 const d=create("details",null,isIncome?"income-category":"expense-category"),summary=create("summary",null),name=create("span",group.name),value=create("b",money(group.total)),note=create("small",group.rows.length+" 笔"+(group.total<0?" · 净退款":denominator>0?" · "+(100*Math.max(0,group.total)/denominator).toFixed(1)+"%":""));
 const key=parentKey?parentKey+" / "+group.name:group.name;
 d.dataset.detailKey=key;
 if(group.children)d.classList.add("expense-consumption");
 if(parentKey)d.classList.add("expense-subcategory");
 const track=create("div",null,"expense-share"),fill=create("i",null);fill.style.width=(denominator>0?Math.min(100,100*Math.max(0,group.total)/denominator):0)+"%";track.append(fill);track.setAttribute("aria-hidden","true");summary.append(name,value,note);if(isIncome||isSpendingCategory(group.name))summary.append(track);d.append(summary);
 // Materialize category transactions only on demand; no full-year DOM explosion.
 d.addEventListener("toggle",()=>{if(!d.open||d.dataset.rows)return;d.dataset.rows="loaded";
  if(group.children){
   const total=group.children.reduce((sum,child)=>sum+Math.max(0,child.total),0);
   const nested=create("div",null,"expense-subcategories");
   for(const child of group.children){const entry=detail(child,total,false,opened,key);nested.append(entry);if(opened.has(entry.dataset.detailKey))entry.open=true;}
   d.append(nested);return;
  }
  for(const item of group.rows){
  const row=create("div",null,isIncome?"income-transaction expense-transaction":"expense-transaction"),name=create("span",item.merchant),date=create("small",item.date+(item.refund?" · 退款":"")),amount=create("b",money(item.displayAmount),item.refund?"expense-refund":null);
  const bank={westpac:"Westpac",anz:"ANZ",wise:"Wise",amex:"Amex",asb:"ASB",bnz:"BNZ",kiwibank:"Kiwibank",tsb:"TSB",hsbc:"HSBC"}[item.sourceBank];
  if(bank)date.textContent+=" · "+bank;
  if(item.loanEvidence&&item.category==="房贷及贷款还款")date.textContent+=" · "+({loan_reference:"已核对贷款编号",linked_loan:"已连接贷款账户",explicit_loan:"原账单明确标注还贷"}[item.loanEvidence]??"");
  row.append(name,date,amount);if(item.currency!==(currency==="RMB"?"CNY":currency))date.textContent+=" · "+item.currency+" "+item.amount.toFixed(2);d.append(row);
 }});
 return d;
}
function renderCashFlow(){
 const target=$("cashFlowPie");target.replaceChildren();
 $("cashFlowPeriod").textContent=report.year+"年"+(month===null?"全年":month+"月");
 let flows;try{flows=summarizeCashFlows(report,reference,{currency},month,today)}catch{logDiagnostic("expense-invalid");flows=null;}
 if(!flows){target.append(create("p","现金流明细暂不可用，请刷新。","muted"));return;}
 if(flows.missingFx)target.append(create("p","⚠ 有部分现金流缺失汇率，以下为可换算金额。","muted"));
 if(flows.unresolved.length){
  const box=create("div",null,"cash-unresolved");
  box.append(create("strong","待核对转账（不计入收支）"));
  box.append(create("p",flows.unresolved.map(g=>(g.direction==="in"?"转入 ":"转出 ")+money(g.value)).join(" · "),"muted"));
  target.append(box);
 }
 if(!flows.records||!flows.groups.length){target.append(create("p",!flows.records?"该期间暂无可读现金流。":flows.missingFx===flows.records?"缺少汇率，无法汇总。":"可换算的现金流各项净额为零。","muted"));return;}
 const cards=create("div",null,"flow-kpis");
 for(const [name,value] of [["确认流入",flows.income],["确认流出",flows.outflow],["确认差额",flows.net]]){
  const cls=name==="确认流入"?"flow-positive":name==="确认流出"?null:value<0?"flow-negative":value>0?"flow-positive":null;
  const item=create("div",null);item.append(create("span",name),create("strong",money(value),cls));cards.append(item);
 }
 target.append(cards);
 const layout=create("div",null,"cash-flow-layout"),graph=create("div",null,"cash-flow-graph");
 const groups=flows.groups,total=flows.income+flows.outflow,parts=pie().sort(null).value(g=>g.value)(groups);
 const segments=parts.map((part,i)=>'<path class="segment" d="'+arc().innerRadius(49.5).outerRadius(70.5)(part)+'" transform="translate(80 80)" fill="'+groups[i].color+'"/>').join("");
 const svg='<svg viewBox="0 0 160 160">'+segments+'<text x="80" y="77" text-anchor="middle" fill="var(--muted)" font-size="10">现金流</text><text x="80" y="92" text-anchor="middle" fill="var(--ink)" font-size="12" font-weight="700">'+groups.length+' 类</text></svg>';
 const points=parts.map((part,i)=>[part.startAngle/(2*Math.PI),groups[i].label,[["方向",groups[i].direction==="in"?"流入":"流出"],["金额",money(groups[i].value)],["占比",(100*groups[i].value/total).toFixed(1)+"%"]]]);
 graph.innerHTML=scrubPlot("现金流分布",currency,svg,points,{axis:"ring",colors:groups.map(g=>g.color)});
 layout.append(graph);
 const legend=create("div",null,"cash-flow-legend");
 for(const [direction,label] of [["in","流入"],["out","流出"]]){
  const section=create("section",null);section.append(create("h4",label));
  for(const g of groups.filter(g=>g.direction===direction).sort((a,b)=>b.value-a.value||a.label.localeCompare(b.label))){
   const row=create("div",null,"cash-flow-row"),dot=create("i",null),name=create("span",g.label),value=create("b",(direction==="in"?"+":"−")+money(g.value));
   dot.style.background=g.color;row.dataset.category=g.key;row.append(dot,name,value);section.append(row);
  }
  if(section.children.length===1)section.append(create("p","—","muted"));
  legend.append(section);
 }
 layout.append(legend);target.append(layout);
}
function renderDetails(){
 const categories=$("expenseCategories"),incoming=$("incomeCategories"),filter=$("expenseFilter"),selected=filter.value;
 const names=[...new Set([...expenseCategoryNames(detailRows),...(incomeRows??[]).map(r=>r.category)])].sort((a,b)=>a.localeCompare(b));
 const options=["",...names];
 if(options.join("\0")!==[...filter.options].map(o=>o.value).join("\0")){
  filter.replaceChildren(...options.map(name=>new Option(name||"全部类别",name)));
  filter.value=options.includes(selected)?selected:"";
 }
 const optionsForRows={category:filter.value,query:$("expenseSearch").value,sort:$("expenseSort").value};
 const {groups,count}=filterExpenseDetails(detailRows,{...optionsForRows,groupConsumption:true});
 const incomeGroups=filterExpenseDetails(incomeRows??[],optionsForRows);
 const incomeOpen=new Set([...incoming.querySelectorAll("details[open]")].map(n=>n.dataset.detailKey));
 incoming.replaceChildren();
 $("incomeMatch").textContent=incomeRows===null?"\u6682\u65e0\u6536\u5165\u660e\u7ec6":incomeGroups.count+" / "+incomeRows.length+" \u7b14";
 if(!incomeGroups.groups.length)incoming.append(create("p","\u6682\u65e0\u5339\u914d\u7684\u6536\u5165\u660e\u7ec6","muted"));
 const incomeDenominator=incomeGroups.groups.reduce((n,g)=>n+g.total,0);
 for(const group of incomeGroups.groups){const d=detail(group,incomeDenominator,true);incoming.append(d);if(incomeOpen.has(group.name))d.open=true;}
 $("expenseMatch").textContent="匹配 "+count+" / "+detailRows.length+" 笔";
 const opened=new Set([...categories.querySelectorAll("details[open]")].map(n=>n.dataset.detailKey));
 categories.replaceChildren();
 const denominator=groups.filter(g=>isSpendingCategory(g.name)).reduce((n,g)=>n+Math.max(0,g.total),0);
 if(!groups.length)categories.append(create("p",detailRows.length?"没有匹配的交易。":"所选期间暂无可显示的支出记录。","muted"));
 for(const group of groups){const d=detail(group,isSpendingCategory(group.name)?denominator:null,false,opened);categories.append(d);if(opened.has(d.dataset.detailKey))d.open=true;}
}
function renderCardSpend(rows){
 const target=$("cardSpend");target.replaceChildren();
 const card=summarizeCardSpend(rows);
 const counts=report.cardAccounts;
 const period=month===null?card:card.months[month-1];
 const readable=month===null?card.months.some(m=>m.count):Boolean(period?.count);
 const partial=counts&&(!counts.amex||!counts.platinum||counts.unclassifiedWestpac);
 $("cardSpendTotal").textContent=(month===null?"全年":month+"月")+" · "+(readable?money(period.total):"暂无记录")+(partial?" · 部分卡未确认":"");
 if(counts){
  if(!counts.amex||!counts.platinum)target.append(create("p","未识别到全部目标信用卡账户；只统计已确认的信用卡，不用转账余额推算。","muted"));
  if(counts.unclassifiedWestpac)target.append(create("p","有 "+counts.unclassifiedWestpac+" 个 Westpac 信用卡无法从账户名称识别 Platinum，未计入。","muted"));
 }
 if(!card.months.some(m=>m.count)){target.append(create("p","暂无 Amex / Westpac Platinum 消费记录。","muted"));return;}
 const table=create("table",null,"fx-table card-spend-table");
 const head=create("thead",null),hr=create("tr",null);
 for(const label of ["月份","Amex","Westpac Platinum","合计"]){const th=create("th",label);th.scope="col";hr.append(th);}
 head.append(hr);table.append(head);
 const body=create("tbody",null);
 for(const m of card.months){
  if(!m.count)continue;
  const tr=create("tr",null);
  if(month===m.month)tr.className="card-spend-selected";
  tr.append(create("td",m.month+"月"),create("td",money(m.amex)),create("td",money(m.platinum)),create("td",money(m.total)));
  body.append(tr);
 }
 const foot=create("tfoot",null),fr=create("tr",null);
 fr.append(create("td","全年"),create("td",money(card.amex)),create("td",money(card.platinum)),create("td",money(card.total)));
 foot.append(fr);table.append(body,foot);
 const wrap=create("div",null,"fx-table-wrap");wrap.append(table);target.append(wrap);
}
function render(){
 if(!report)return;
 let summary;try{summary=summarizeExpenses(report,reference,{currency},today)}catch{logDiagnostic("expense-invalid");$("expenseReport").hidden=true;$("expenseStatus").textContent="交易数据格式异常，无法安全显示。";return;}
 const displayed=month===null?summary.rows:summary.months[month-1].rows;
 try{incomeRows=summarizeIncomeDetails(report,reference,{currency},month)?.rows??null;}catch{logDiagnostic("expense-invalid");incomeRows=null;}
 // Older backend may not provide income details; preserve its previous display.
 detailRows=incomeRows===null?displayed:displayed.filter(r=>!(r.category==="\u6295\u8d44"&&r.amount<0));
 const total=month===null?summary.total:summary.months[month-1].total, active=month===null?null:summary.months[month-1];
 const hasData=summary.rows.length>0||(!summary.missingFx&&summary.months.some(m=>m.known));
 const knownMonths=summary.months.filter(m=>m.known).length;
 const status=["已连接 "+report.accounts+" 个账户","交易可读 "+report.transactionAccounts+" 个","支出明细排除 "+report.excludedTransfers+" 笔转账"];
 if(report.matchedInternalPairs)status.push("已双向匹配 "+report.matchedInternalPairs+" 组账户互转");
 if(report.excludedFinancing)status.push("已排除 "+report.excludedFinancing+" 笔贷款账本/再融资记录");
 if(report.oldestRefresh)status.push("最早同步 "+new Date(report.oldestRefresh).toLocaleString("zh-CN",{timeZone:"Pacific/Auckland"}));
 if(report.inactiveAccounts||report.unreadyAccounts)status.push("⚠ "+(report.inactiveAccounts||0)+" 个失效，"+(report.unreadyAccounts||0)+" 个未同步");
 if(report.unsupportedAccounts||summary.missingFx)status.push("⚠ 存在缺失汇率或不支持的币种，合计可能不完整");
 if(report.firstDate)status.push("本年首笔可读记录 "+report.firstDate);else status.push("该年份暂无可读记录");
 const freshness=report.cacheMode==="archive"?"历史存档":report.cacheMode==="incremental"?"本月已读取":"已读取";
 if(typeof report.historicalThrough==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(report.historicalThrough))status.push("历史存档截至 "+report.historicalThrough);
 const at=report.fetchedAt?new Date(report.fetchedAt):null;
 const fetched=at&&Number.isFinite(at.getTime());
 if(fetched)status.push("读取时间 "+at.toLocaleString("zh-CN",{timeZone:"Pacific/Auckland"}));
 const warnings=status.filter(s=>s.startsWith("⚠"));
 const brief=fetched?"读取于 "+at.toLocaleString("zh-CN",{timeZone:"Pacific/Auckland",month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false}):"";
 $("expenseStatus").textContent=[freshness,brief,"已连接 "+report.accounts+" 个账户",...warnings].filter(Boolean).join(" · ");
 $("expenseStatus").dataset.warning=String(Boolean(warnings.length));
 $("expenseDiagnostics").textContent=status.join(" · ");
 $("expenseAnnual").textContent=hasData?money(summary.total):"—";
 $("expenseMonthLabel").textContent=month===null?"已读月份月均":month+"月净支出";
 $("expenseMonthTotal").textContent=month===null?(hasData&&knownMonths?money(summary.total/knownMonths):"—"):(active.known&&hasData?money(total):"—");
 $("expensePeriod").textContent=report.year+"年"+(month===null?"全年":month+"月")+" · "+displayed.length+" 笔";
 const max=Math.max(1,...summary.months.map(m=>Math.abs(m.total))),bars=$("expenseMonths");
 const previousFocus=bars.contains(document.activeElement)?document.activeElement.dataset.month:null;
 bars.replaceChildren();
 for(const m of summary.months){
  const b=create("button",null,"expense-month"),track=create("span",null,"expense-bar-track"),bar=create("span",null,"expense-bar");b.type="button";b.dataset.month=m.month;b.dataset.negative=String(m.total<0);b.disabled=!m.known;b.setAttribute("aria-pressed",String(month===m.month));b.setAttribute("aria-label",m.month+"月 "+(m.known?money(m.total):"暂无数据"));b.title=b.getAttribute("aria-label");bar.style.height=(m.known?100*Math.abs(m.total)/max:0)+"%";if(!m.known)bar.style.visibility="hidden";track.append(bar);b.append(track,create("small",m.month+"月"));
  b.addEventListener("click",()=>{month=m.month;render();bars.querySelector('[data-month="'+month+'"]').focus();});bars.append(b);
 }
 if(previousFocus)bars.querySelector('[data-month="'+previousFocus+'"]')?.focus();
 $("expenseAll").setAttribute("aria-pressed",String(month===null));
 renderDetails();
 const goal=$("cashInvestment");
 if(goal){
  const net=investmentMonths(report,reference,nzToday());
  const period=month===null?net.months:net.months.filter(row=>row.month===month);
  const rate=roadmapFx(reference,currency);
  const known=period.filter(row=>row.actual!==null);
  $("cashInvestmentLabel").textContent=(month===null?"全年":month+" 月")+"净定投";
  goal.textContent=!rate?"等待汇率":!known.length?"待核对":money(known.reduce((sum,row)=>sum+row.actual,0)*rate)+
   (known.length===period.length?"":"（仅 "+known.length+" 个月）");
 }
 renderCashFlow();renderCardSpend(summary.rows);$("expenseReport").hidden=false;
}
function load(force=false){
 const year=Number($("expenseYear").value);
 if(report?.year!==year)$("expenseReport").hidden=true;
 $("expenseStatus").textContent=force?"正在刷新 Akahu…":"正在读取账单…";
 expenseListener=null;
 const entry=annualReport(year,force);
 expenseListener=accept;void accept(year,entry);
}
async function accept(year,entry){
 if(year!==Number($("expenseYear").value))return;
 request=entry;
 $("expenseRefresh").disabled=true;
 const {value,error}=await entry.done;
 if(request!==entry)return;
 request=null;$("expenseRefresh").disabled=false;
 $("expenseStatus").dataset.warning=String(!!error);
 if(error){
  report=null;$("expenseReport").hidden=true;$("expenseStatus").textContent=error;$("expenseRefresh").textContent="重试";return;
 }
 $("expenseRefresh").textContent="刷新";
 report=value;if(month===null&&year===thisYear&&[...value.items,...(value.cashFlows??[])].some(r=>r.date?.slice(5,7)===today.slice(5,7)))month=Number(today.slice(5,7));render();
}
reloadDisplay();if(!embedded){
 let hadLocal=false;try{hadLocal=!!localStorage.getItem(storageKey)}catch{}
 const plan=connectPlan({hadLocal,onChange:reloadDisplay,status:message=>{const el=$("planSyncStatus");if(el)el.textContent=message;}});
 plan.ready.finally(()=>connectFx(reloadDisplay));
}load();
}
const mounts=new WeakMap();
export function openExpensePanel(host){
 if(mounts.has(host))return mounts.get(host);
 const task=(async()=>{
  const page=await fetch(new URL("./expenses.html",location.href),{cache:"no-store",credentials:"same-origin"});
  if(!page.ok)throw Error("现金流暂时无法加载，请联网重试。");
  // Use only the report panel. The host's existing currency and FX controls
  // stay mounted, and the bank records never enter localStorage or offline cache.
  const doc=new DOMParser().parseFromString(await page.text(),"text/html");
  const section=doc.querySelector(".expense-main");
  if(doc.querySelector('meta[name="release"]')?.content!==document.querySelector('meta[name="release"]')?.content||!section||!section.querySelector("#expenseYear"))throw Error("有新版本，请刷新后重试。");
  const note=doc.createElement("p");note.className="muted expense-nominal";
  note.textContent="银行实际入账金额；随上方全局币种展示，不作通胀调整。";
  section.querySelector(".expense-heading").after(note);
  await new Promise((resolve,reject)=>{
    const link=document.createElement("link");link.rel="stylesheet";link.href=new URL("./expenses.css",import.meta.url).href;
    link.onload=resolve;link.onerror=()=>{link.remove();reject(Error("现金流样式暂不可用，请重试。"));};document.head.append(link);
  });
  host.replaceChildren(document.importNode(section,true));
  mountExpenses(host,true);
 })().catch(error=>{mounts.delete(host);throw error;});
 mounts.set(host,task);return task;
}
if(document.getElementById("expenseCurrency"))mountExpenses(document);
