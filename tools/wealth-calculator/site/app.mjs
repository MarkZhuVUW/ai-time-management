import {logDiagnostic} from "./diagnostics.mjs";
import {connectFx} from "./fx.mjs";
import {connectPlan,roadmapPoints,validActuals,roadmapFx,currentRoadmapSummary,annualInvestment} from "./plan.mjs";
import { snapshot } from "./tax.mjs";
import { routeDefs, simulateRetirement, auGross, growth } from "./model.mjs";
import {
  defaults,
  fieldChoices,
  groups, retirementFields,
  importSettings,
  loadSettings,
  storeSettings,
  serializeSettings, normalizeViews, storageKey, viewDefaults,
  validValue, calculationReadiness, monetaryInputs, refreshMoneyInput, parseInputValue, recordMoneyEdit, reconcileFxSettings, displayInputValue, oneDecimal, retirementYearBounds, retirementCalendarYear, retirementWorkYears,
} from "./parameters.mjs";
import {
  bindYearSlider,
  setYearSlider,
  currencyFactor, moneyScale,
  monthlyCsv,
  renderChart,
  renderAssetAnalytics,
  renderOverview,
} from "./view.mjs";

const elements = Object.fromEntries(
  [...document.querySelectorAll("[id]")].map((element) => [
    element.id,
    element,
  ]),
);
let hadLocal=false;try{hadLocal=!!localStorage.getItem(storageKey)}catch{logDiagnostic("storage-read");}
let { parameters, baseline, views, baselineViews } = loadSettings();
let plan=null,editYear=null,roadmapKey=null,currentGoalKey=null,currentGoalYear=null;
let results = [], calculated=null, lastSimulationKey=null;
const inputs = new Map();
const numericInput = input => input.matches('input[type="number"], input[data-signed]');

const options = (choices) =>
  choices
    .map(([value, label]) => `<option value="${value}">${label}</option>`)
    .join("");

function report(element, message) {
  element.textContent = message;
  element.hidden = !message;
}

function showSaveStatus() {
  if(!storeSettings({parameters,baseline,views,baselineViews}))elements.storageStatus.textContent="本机缓存不可写，请导出备份";
  showBaseline();
}

function showBaseline() {
  elements.baselineStatus.textContent = baseline
    ? "已设个人默认参数"
    : "尚未设置个人默认";
  elements.reset.textContent = baseline ? "恢复个人默认" : "清空参数";
}

function showView(){
 const hash=location.hash.slice(1);
 const active=hash==="cash"?"actual":hash==="parameters"||hash==="compare"?"compare":["fi","annual","overview","retirement"].includes(hash)?"annual":"goal";
 const actual=active==="actual",host=elements.actualExpenses;
 document.body.classList.toggle("show-actual-expenses",actual);host.hidden=!actual;
 if(actual)import("./expenses.mjs").then(m=>m.openExpensePanel(host)).catch(error=>{logDiagnostic("expense-mount");host.textContent=error.message||"现金流暂不可用，联网后切换重试。";});
 elements.annual.hidden=active!=="annual";elements.roadmap.hidden=active!=="goal";
 elements.real.closest("label").hidden=active!=="annual";
 elements.parameters.hidden=elements.modelNotes.hidden=active!=="compare";
 document.querySelector(".fx-panel").hidden=active==="compare";
 if(elements.fxDetails.dataset.view!==active){
  elements.fxDetails.dataset.view=active;elements.fxDetails.open=active!=="goal";
 }
 for(const link of document.querySelectorAll("nav [data-view]")){
  if(link.dataset.view===active)link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");
 }
 if(active==="annual"&&results.length)renderChart(elements.summaryChart,results,calculated,renderOptions());
 if(active==="goal")drawRoadmap();
}
function renderOptions() {
  return {
    currency: elements.currency.value,
    real: elements.real.checked,
    metric: "total",
    selectedRoute: parameters.fiRoute,
    workYears:calculated?.fiWorkYears,
    snapshotYear: Number(elements.snapshotYear.value),
  };
}

function updateAuSalaryPreview(parameters) {
  const output=document.getElementById("auSalaryPreview");
  const required=["base","bonus","auuplift","fx","move","gap"];
  if(!required.every(key=>validValue(key,parameters[key]))) {
    output.textContent="填写工资、奖金、提升比例、赴澳及无工资月数，并取得有效汇率后显示预计年薪。";
    return;
  }
  const money=new Intl.NumberFormat("en-AU",{maximumFractionDigits:1});
  const firstMonth=parameters.move+parameters.gap;
  const gross=auGross(parameters,firstMonth);
  const cur=views.baseCurrency;
  const factor=cur==="USD"&&!validValue("usdfx",parameters.usdfx)||cur==="RMB"&&!validValue("rmbfx",parameters.rmbfx)?null:currencyFactor(parameters,cur);
  output.textContent=factor===null?"尚无所选币种汇率。":"预计税前年薪："+money.format(gross*parameters.fx*factor)+" "+cur+" / 年（含奖金，不含雇主 Super）"+(cur==="AUD"?"":" · 澳洲原币 "+money.format(gross)+" AUD / 年");
  output.dataset.salaryAud=String(gross);
  output.title="采用模型赴澳时的 NZ 工资增长率 "+oneDecimal(growth.nzWage)+"%，按 1 AUD ≈ "+parameters.fx.toFixed(2)+" NZD 换算。";
}
function recalculate() {
  document.getElementById("auSalaryPreview").removeAttribute("data-salary-aud");
  const readiness=calculationReadiness(parameters,{retirement:true});
  const effective=readiness.parameters;
  updateAuSalaryPreview(effective);
  elements.inflationLabel.textContent="以起始年底购买力显示（"+effective.inflation+"% 通胀）";
  for(const [key,input] of inputs){
    input.closest("label").hidden=readiness.inactive.includes(key);
    if(numericInput(input)&&parameters[key]==null&&Number.isFinite(effective[key])){
      input.placeholder=displayInputValue(key,effective[key],effective,views.baseCurrency);
    }else input.removeAttribute("placeholder");
  }
  const start=effective.start,years=effective.fiWorkYears+effective.fiYears;
  const slider=document.getElementById("chinaSaleSlider");
  const maxYear=Math.max(Math.min(years||100,100),parameters.chinaSellYear??0);
  slider.max=String(maxYear);slider.value=String(parameters.chinaSellYear??0);slider.disabled=!years;
  slider.style.setProperty("--range-fill",(100*Number(slider.value)/maxYear)+"%");
  document.getElementById("chinaSaleLabel").textContent=Number(slider.value)===0?"不卖 · 继续持有":`第 ${slider.value} 年末出售（${(start??0)+Number(slider.value)} 年）${Number(slider.value)>years?" · 超出主模拟期":""}`;
  document.getElementById("chinaSaleMax").textContent=`第 ${maxYear} 年`;
  elements.taxStatus.textContent = "按收入、资产与模拟月份自动采用 IRD / ATO / SRO 税表 · 最近核对 " + snapshot.checked + "（UTC） · 每周检查。";
  views=normalizeViews({detailRoute:parameters.fiRoute},parameters,views);
  elements.currency.value=views.currency;
  elements.real.checked=views.real;
  elements.draftStatus.hidden=readiness.ready;
  elements.draftStatus.textContent=readiness.ready?"":"尚缺 "+readiness.missing.filter(key=>inputs.has(key)).length+" 项个人或情景参数。";
  const next=readiness.missing.find(key=>inputs.has(key));
  elements.nextMissing.hidden=!next;
  elements.nextMissing.textContent=next?"填写"+inputs.get(next).closest("label").querySelector(".field-label").textContent:"";
  if(readiness.missing.some(key=>!inputs.has(key)))elements.draftStatus.textContent+=" 汇率尚未就绪，请联网重新打开或导入备份。";
  const horizon=effective.fiWorkYears+effective.fiYears;
  setYearSlider(elements.snapshotYear,{...parameters,years:horizon},views.snapshotYear,readiness.ready);
  for(const control of ["real","detailRoute","goalRoute","exportCsv"])elements[control].disabled=!readiness.ready;
  if(!readiness.ready){
    results=[];calculated=null;lastSimulationKey=null;
    for(const key of ["kpis","summaryChart","summaryChartLegend","summaryUnit","taxComparison","assetVisuals","detailRoute","goalRoute"])elements[key].replaceChildren();
    document.getElementById("nzAutoTaxHelp").textContent="";
    elements.horizon.textContent="所选年份资产快照";elements.fiPeriod.textContent="请先填写财务自由参数";elements.fiStatus.textContent="";drawRoadmap();report(elements.modelStatus,"");return;
  }
  calculated={...readiness.parameters,years:horizon};
  const simulationKey=JSON.stringify(calculated);
  if(simulationKey!==lastSimulationKey){
    results=routeDefs.map((route,i)=>{
      const retired=simulateRetirement({...calculated,fiRoute:i});
      return {...retired,id:route.id,name:route.name,annual:retired.fullAnnual,months:retired.fullMonths};
    });
    lastSimulationKey=simulationKey;
  }
  const nz=results[0].months[0];
  document.getElementById("nzAutoTaxHelp").textContent=`自动估算：首月 PIR ${nz.nzPir}% · IBKR ${nz.nzMethod}；后续按财年和资产变化更新。`;
  const selectedRoute = String(parameters.fiRoute);
  for(const select of [elements.detailRoute,elements.goalRoute]){
    select.innerHTML=options(results.map((route,index)=>[index,`${route.id} · ${route.name}`]));
    select.value=selectedRoute;
  }

  const lowPayment =
    parameters.loan > 0 &&
    calculated.pay <=
      (calculated.loan * calculated.rate) / 100 / calculated.freq;
  const warnings = [];
  if(results.some(r=>r.months.some(x=>x.kiwiOverflow>0))) warnings.push("KiwiSaver 超出可用 NCC / bring-forward 额度时暂留 NZ，等待可全额转移。");
  if(results.some(r=>r.purchaseFundingGap>0)) warnings.push("墨尔本全款购房资金不足：模拟不会卖股票补差额，仍按租房计算。");
  if (lowPayment) warnings.push("长期每期还款可能不足以覆盖利息。");
  report(elements.modelStatus, warnings.join(" "));
  renderOverview(elements, results, calculated, renderOptions());
  renderAssetAnalytics(elements.assetVisuals,results[parameters.fiRoute],calculated,views);
  drawRoadmap();drawRetirementStatus();
}

function syncRetirementYear(input=inputs.get("fiWorkYears")){
 const {min,max}=retirementYearBounds(parameters);
 input.min=String(min);input.max=String(max);input.step="1";
 input.value=String(retirementCalendarYear(parameters));
 input.removeAttribute("aria-invalid");
}
function syncInputs() {
  for (const [key, input] of inputs) {
    if (parameters[key]!==null && ["freq","aptFreq"].includes(key) && !Array.from(input.options).some(o => Number(o.value) === parameters[key])) {
      input.add(new Option("原设置 · 每年 " + parameters[key] + " 次", parameters[key]));
    }
    if(key==="fiWorkYears")syncRetirementYear(input);
    else if(monetaryInputs[key])refreshMoneyInput(input,key,parameters,views.baseCurrency);
    else {input.value=numericInput(input)?displayInputValue(key,parameters[key],parameters,views.baseCurrency):parameters[key]??"";input.removeAttribute("aria-invalid");}
  }
}

function saveAndRecalculate() {
  recalculate();
  showSaveStatus();
}

function onParameterInput({ target }) {
  const key = target.dataset.key ?? target.dataset.range;
  if (!inputs.has(key)) return;
  const input=inputs.get(key);
  const value=key==="fiWorkYears"?retirementWorkYears(target.value,parameters):parseInputValue(key,target.value,parameters,views.baseCurrency);
  const valid = value===null||validValue(key, value);
  if (valid) target.removeAttribute("aria-invalid");
  else target.setAttribute("aria-invalid", "true");

  report(
    elements.inputStatus,
    [...inputs.values()].some(input=>input.getAttribute("aria-invalid")==="true")
      ? "请检查标红的输入。计算结果保留最后一次有效数值。"
      : "",
  );
  if (!valid) return;
  recordMoneyEdit(parameters,key,value,target.value,views.baseCurrency,views.baseCurrency);
  if(key==="start")syncRetirementYear();
  if(monetaryInputs[key]){const hint=target.closest("label").querySelector(".money-input-help");if(hint){const draft=target.value;refreshMoneyInput(target,key,parameters,views.baseCurrency);target.value=draft;}}
  if(target.dataset.range)input.value=value??"";
  saveAndRecalculate();
}

async function importParameters({ target }) {
  const file = target.files[0];
  if (!file) return;
  try {
    const imported = JSON.parse(await file.text());
    if(Object.hasOwn(imported,"roadmapActuals")&&!validActuals(imported.roadmapActuals))throw Error("Invalid roadmap");
    ({ parameters, baseline, views, baselineViews } = importSettings(imported, {parameters,baseline,views,baselineViews}));
    if(Object.hasOwn(imported,"roadmapActuals")){storeSettings({parameters,baseline,views,baselineViews});plan?.replaceActuals(imported.roadmapActuals);}
  } catch {
    logDiagnostic("settings-import");report(elements.inputStatus, "导入失败。请选择含有效参数的 JSON 文件。");
    return;
  } finally {
    target.value = "";
  }
  syncInputs();
  report(elements.inputStatus, "");
  saveAndRecalculate();
}

function download(contents, filename, type) {
  const url = URL.createObjectURL(new Blob([contents], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}


function drawRetirementStatus(){
 if(!calculated||!results.length)return;
 const r=results[parameters.fiRoute],cur=views.currency,y=calculated.years,money=moneyScale(calculated,cur,views.real);
 const last=r.annual.at(-1),first=r.annual[r.workYears],fmt=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1});
 elements.fiPeriod.textContent=`起始 ${calculated.start} 年底 · 工作 ${r.workYears} 年 · ${r.retirementStartYear} 年1月辞职 · 退休模拟至 ${calculated.start+y} 年底`;
 const moneyText=(v,year)=>fmt.format(money(v,year,10000))+" 万 "+cur;
 const short=r.firstRetirementShortfall;
 elements.fiStatus.dataset.funded=String(short===null);
 elements.fiStatus.textContent=`辞职时净资产 ${moneyText(first.total,r.workYears)} · 期末净资产 ${moneyText(last.total,y)} · ${short===null?"模拟期内未出现退休资金缺口":`首次资金缺口：辞职后第 ${Math.floor(short/12)+1} 年、第 ${short%12+1} 个月`}`;
}
let goalVersion=0;
function drawMonthly(){
 const version=++goalVersion,active=()=>version===goalVersion;
 if(elements.roadmap.hidden)return;
 const route=results[parameters.fiRoute];
 elements.targetUnit.textContent=views.currency;
 function unavailable(message){
  for(const id of ["targetPlan","targetActual","targetGap","targetAverage"])elements[id].textContent="—";
  elements.gapLabel.textContent="还差";delete elements.targetGap.dataset.state;
  elements.targetNote.textContent=message;elements.targetHistory.replaceChildren();
  delete elements.targetHistory.dataset.period;elements.targetBar.hidden=true;elements.retryGoal.hidden=true;
 }
 if(!route||!calculated)return unavailable("填写财务自由参数后，按所选路线自动生成每月计划。");
 const year=Number(new Intl.DateTimeFormat("en",{year:"numeric",timeZone:"Pacific/Auckland"}).format(new Date()));
 if(calculated.start>year)return unavailable("尚未到起始年份。");
 function offline(){
  unavailable("现金流暂不可用，联网后再核对。");
  const value=annualInvestment(year,route,calculated);
  const unit=views.currency,rate=roadmapFx(calculated,unit);
  if(value===0)elements.targetAverage.textContent="0";
  if(value!==null&&rate)elements.targetPlan.textContent=(value*rate).toLocaleString("zh-CN",{maximumFractionDigits:2});
  elements.targetGap.textContent=value===0?"无需定投":"待核对";
 }
 if(!navigator.onLine)return offline();
 import("./expenses.mjs").then(m=>{
  if(active())m.showAnnualGoal(elements,route,calculated,views.currency,active);
 }).catch(()=>{if(active())offline();});
}
function drawRoadmap(){
 drawMonthly();
 const r=results[parameters.fiRoute],actuals=plan?.actuals()??{},cur=views.currency;
 const points=roadmapPoints(r,calculated?.start,actuals,calculated),factor=roadmapFx(calculated,cur);
 const summary=currentRoadmapSummary(points,actuals,calculated);
 const key=JSON.stringify([points,cur,factor,parameters.fiRoute]);
 const summaryKey=JSON.stringify([summary,cur,factor,points.some(point=>point.year===summary.year)]);
 const host=elements.roadmapList,top=host.scrollTop;
 const label=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1});
 const format=v=>label.format(v*factor/10000)+" 万 "+cur;
 const exact=v=>new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2,minimumFractionDigits:2}).format(v*factor)+" "+cur;
 const native=record=>new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2}).format(record.amount)+" "+record.currency;
 const available=Number.isFinite(factor)&&factor>0;
 if(summaryKey!==currentGoalKey){
  currentGoalKey=summaryKey;currentGoalYear=summary.year;
  elements.roadmapCurrentYear.textContent=summary.year+" 年目标";
  elements.roadmapCurrentTarget.textContent=summary.target===null?"不在模拟期内":available?exact(summary.target):"等待汇率";
  elements.roadmapCurrentActual.textContent=summary.record?(available&&summary.actual!==null?exact(summary.actual):native(summary.record)):"尚未记录";
  elements.roadmapCurrentSource.textContent=summary.latest===null?"记录今年实际净资产后计算差额":summary.latest===summary.year?"今年已记录的实际净资产":`最近记录：${summary.latest} 年，非实时资产`;
  elements.roadmapCurrentGap.textContent=summary.difference===null||!available?"暂不可计算":summary.difference<0?"还差 "+exact(-summary.difference):"已达标 · 超出 "+exact(summary.difference);
  elements.roadmapCurrentGap.dataset.status=summary.difference===null||!available?"unrecorded":summary.difference<0?"behind":"reached";
  elements.roadmapCurrentEdit.disabled=!points.some(point=>point.year===summary.year);
 }
 // Updating the current-year summary alone must preserve the roadmap DOM.
 if(key===roadmapKey)return;roadmapKey=key;
 if(!points.length||!available){host.textContent="填写起始年份与财务自由参数并取得有效汇率后，将显示每年可记录的目标。";return;}
 const nodes=points.map(point=>{
  const button=document.createElement("button");
  button.type="button";button.className="roadmap-point";button.dataset.year=point.year;button.dataset.status=point.status;
  const year=document.createElement("strong");year.className="roadmap-year";year.textContent=point.year+" 年底";
  const amounts=document.createElement("span");amounts.className="roadmap-amounts";
  const target=document.createElement("span");target.textContent="目标 "+format(point.target);
  const actual=document.createElement("b");actual.textContent=!point.record?"点击记录实际净资产":point.actual===null?"实际 "+native(point.record):"实际 "+format(point.actual);
  amounts.append(target,actual);
  const state=document.createElement("span");state.className="roadmap-badge";
  state.textContent=point.status==="unrecorded"?"待记录":point.status==="rate-unavailable"?"等待汇率":point.status==="reached"?"已达标 · 超出 "+exact(point.difference):"未达标 · 差 "+exact(-point.difference);
  button.append(year,amounts,state);return button;
 });
 host.replaceChildren(...nodes);host.scrollTop=top;
}
// Calendar changes are independent of DB revisions. Recheck on local
// midnight, foreground/resume and before editing. No plan request or write.
function refreshGoalYear(){
 if(currentGoalYear!==new Date().getFullYear())drawRoadmap();
}
function watchGoalYear(){
 let timer;
 function refresh(){
  clearTimeout(timer);refreshGoalYear();
  const now=new Date(),tomorrow=new Date(now.getFullYear(),now.getMonth(),now.getDate()+1);
  timer=setTimeout(refresh,Math.max(1,tomorrow-now+50));
 }
 window.addEventListener("focus",refresh);
 window.addEventListener("pageshow",refresh);
 document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();});
 refresh();
}
function setupRoadmap(){
 // The legacy manual amount survives round trips but never determines a goal.
 for(const name of ["online","offline","focus"])window.addEventListener(name,drawMonthly);
 document.addEventListener("visibilitychange",()=>{if(!document.hidden)drawMonthly();});
 const dialog=elements.roadmapEditor,amount=elements.roadmapAmount;
 let editCurrency="NZD",returnFocus=null;
 function open(year,focus){
  if(!calculated)return;
  const r=results[parameters.fiRoute],point=roadmapPoints(r,calculated.start,plan.actuals(),calculated).find(p=>p.year===year);
  if(!point)return;
  editYear=year;returnFocus=focus;
  // Existing records retain their own denomination even when the configured
  // base currency changes; new records use the configured base currency.
  editCurrency=point.record?.currency??views.baseCurrency;
  const factor=roadmapFx(calculated,editCurrency);
  elements.roadmapEditTitle.textContent=editYear+" 年 · 实际净资产";
  elements.roadmapEditTarget.textContent="该年年底目标："+(factor?new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2}).format(point.target*factor)+" "+editCurrency:"暂无该币种汇率");
  elements.roadmapAmountLabel.textContent="实际净资产（"+editCurrency+"）";
  amount.value=point.record?String(point.record.amount):"";
  elements.roadmapEditError.hidden=true;dialog.showModal();amount.focus();
 }
 elements.roadmapList.addEventListener("click",e=>{
  const button=e.target.closest("button[data-year]");if(button)open(Number(button.dataset.year),button);
 });
 elements.roadmapCurrentEdit.addEventListener("click",()=>{
  refreshGoalYear();
  open(currentGoalYear,elements.roadmapCurrentEdit);
 });
 elements.roadmapCancel.addEventListener("click",()=>dialog.close());
 elements.roadmapForm.addEventListener("submit",e=>{
  e.preventDefault();const value=amount.valueAsNumber;
  if(!Number.isFinite(value)||Math.abs(value)>1e15){elements.roadmapEditError.textContent="请输入有效金额";elements.roadmapEditError.hidden=false;return;}
  plan.record(editYear,value,editCurrency);dialog.close();
  (returnFocus===elements.roadmapCurrentEdit?returnFocus:elements.roadmapList.querySelector(`[data-year="${editYear}"]`))?.focus();
 });
}

function init() {
  const formGroups=[["财务自由","辞职从所选年份1月开始；修改起始年时保留工作年数。",["fiWorkYears","fiLife","fiYears"].map(key=>retirementFields.find(f=>f[0]===key))],...groups.map(([name,description,fields])=>[name,description,fields.filter(f=>f[0]!=="years")])];
  elements.fields.innerHTML = formGroups
    .map(
      ([label, description, fields], index) => `
    <details class="parameter-section" ${index <= 1 ? "open" : ""}>
      <summary><span class="parameter-number" aria-hidden="true">${String(index+1).padStart(2,"0")}</span><span>${label}</span></summary>
      ${index===formGroups.length-1?`<details class="data-disclosure"><summary>查看自动假设与供款规则</summary><p class="muted">${description}</p></details>`:`<p class="muted parameter-description">${description}</p>`}
      <div class="fields">${fields
        .map(
          ([key, fieldLabel, , min, , max = 1e12]) => `
        <label class="field ${key==="chinaSellYear"?"contribution-field china-slider":""}"><span class="field-label">${fieldLabel}</span>
          ${
            key==="chinaSellYear" ? `<input type="hidden" data-key="${key}" /><output class="contribution-state" id="chinaSaleLabel"></output><input type="range" id="chinaSaleSlider" data-range="${key}" min="0" max="100" step="1" aria-label="中国资产卖出年份"><span class="range-endpoints"><span>不卖</span><span id="chinaSaleMax"></span></span>` : fieldChoices[key]
              ? `<select data-key="${key}"><option value="">请选择</option>${options(fieldChoices[key])}</select>`
              : min<0 ? `<input type="text" data-signed data-key="${key}" inputmode="text" autocomplete="off" spellcheck="false" />`
              : `<input type="number" data-key="${key}" min="${key==="chinaAsset"?min/10000:min}" max="${key==="chinaAsset"?max/10000:max}" step="any" inputmode="decimal" />`
          }
          ${key!=="chinaSellYear"?'<span class="field-help">':""}
          ${monetaryInputs[key]?'<small class="muted money-input-help" hidden></small>':""}
          ${key === "auuplift" ? '<output class="salary-preview" id="auSalaryPreview" aria-live="polite"></output><small class="muted">按同币种比较赴澳时税前现金收入（含奖金）的提升比例；赴澳前工资按模型增长，税务计算使用 AUD 原币。</small>' : key === "housegrowth" ? '<small class="muted">−30% 至 +30%；例如 -2 表示房价每年下降 2%。</small>' : key === "ksEmployer" ? '<small class="muted" id="nzAutoTaxHelp"></small>' : key === "gift" ? '<small class="muted">默认连续资助20年，人民币金额固定不增长，第21年起为0。</small>' : key === "pensionReturn" ? '<small class="muted">Super 股息率跟随 IBKR（可单独设置）；总回报含股息。KiwiSaver 投资税按 FIF／PIR 估算。</small>' : key === "superDividendYield" ? '<small class="muted">留空跟随 IBKR；填 0 表示无股息。总回报不变。</small>' : key === "auEmployer" ? '<small class="muted">默认全部现金工资计入雇主 Super 基数（100%），仍受法定 SG 基数上限约束。</small>' : ""}
          ${key!=="chinaSellYear"?"</span>":""}
        </label>`,
        )
        .join("")}</div>
    </details>`,
    )
    .join("");
  for (const input of elements.fields.querySelectorAll("[data-key]")) {
    inputs.set(input.dataset.key, input);
  }
  // The highest-priority settings are above the currency and other assumptions.
  elements.fiFields.append(elements.fields.firstElementChild);
  const sourceLabels = {
    nzIncome: "NZ 所得税", acc: "ACC", esct: "ESCT", auIncome: "AU 所得税 / Medicare",
    auCuts: "已立法减税", mls: "Medicare 附加税", medLow: "低收入减免",
    cap: "Super 上限", contrib: "供款税", div293: "Division 293",
    ppr: "维州自住印花税", generalDuty: "维州一般印花税",
  };
  for (const [key, url] of Object.entries(snapshot.sources)) {
    const link = document.createElement("a");
    link.href = url;
    link.textContent = sourceLabels[key];
    elements.taxSources.append(link);
  }
  syncInputs();
  showView();
  window.addEventListener("hashchange",showView);
  window.addEventListener("pageshow",showView);
  document.querySelector("nav [data-view=annual]").addEventListener("click",event=>{if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;event.preventDefault();location.hash="fi";showView();});
  elements.nextMissing.addEventListener("click",()=>{
    const input=inputs.get(calculationReadiness(parameters,{retirement:true}).missing.find(key=>inputs.has(key)));
    if(input){if(elements.parameters.hidden){location.hash="parameters";showView();}input.closest("details").open=true;input.focus();}
  });
  for(const fields of [elements.fields,elements.fiFields]){
    fields.addEventListener("input",onParameterInput);
    fields.addEventListener("focusout",e=>{const input=e.target,key=input.dataset.key;if(numericInput(input)&&inputs.has(key)&&input.getAttribute("aria-invalid")!=="true"){if(key==="fiWorkYears")syncRetirementYear(input);else input.value=displayInputValue(key,parameters[key],parameters,views.baseCurrency);}});
  }
  for(const control of ["currency","real"]){
    elements[control].addEventListener("change",()=>{
      const value=control==="real"?elements.real.checked:elements[control].value;
      views=normalizeViews({[control]:value},parameters,views);
      showSaveStatus();
      if(!results.length)drawMonthly();
      if(results.length){
        renderOverview(elements,results,calculated,renderOptions());
        renderAssetAnalytics(elements.assetVisuals,results[parameters.fiRoute],calculated,views);
  drawRoadmap();drawRetirementStatus();
      }
    });
  }
  bindYearSlider(elements.snapshotYear, year => {
    views=normalizeViews({snapshotYear:year===calculated.years?null:year},parameters,views);
    renderOverview(elements,results,calculated,renderOptions());
    renderAssetAnalytics(elements.assetVisuals,results[parameters.fiRoute],calculated,views);
  drawRoadmap();drawRetirementStatus();
  }, showSaveStatus);
  for(const select of [elements.detailRoute,elements.goalRoute])select.addEventListener("change",()=>{
    parameters.fiRoute=Number(select.value);
    views=normalizeViews({detailRoute:parameters.fiRoute},parameters,views);
    for(const routeSelect of [elements.detailRoute,elements.goalRoute])routeSelect.value=String(parameters.fiRoute);
    showSaveStatus();if(results.length){
      renderOverview(elements,results,calculated,renderOptions());
      renderAssetAnalytics(elements.assetVisuals,results[parameters.fiRoute],calculated,views);
  drawRoadmap();drawRetirementStatus();
    }
  });

  const reload=()=>{({parameters,baseline,views,baselineViews}=loadSettings());syncInputs();showBaseline();recalculate();};
  window.addEventListener("pageshow",e=>{if(e.persisted)reload();});
  window.addEventListener("storage",e=>{if(e.key===storageKey||e.key===null)reload();});
  elements.load.addEventListener("change", importParameters);
  elements.importParameters.addEventListener("click", () =>
    elements.load.click(),
  );
  elements.saveParameters.addEventListener("click", () =>
    download(
      JSON.stringify({...serializeSettings({parameters,baseline,views,baselineViews}),roadmapActuals:plan?.actuals()??{}}, null, 2),
      "wealth_settings.json",
      "application/json",
    ),
  );
  elements.exportCsv.addEventListener("click", () =>
    download(
      monthlyCsv(results,calculated,views.currency),
      "wealth_monthly_"+views.currency+"_nominal.csv",
      "text/csv;charset=utf-8",
    ),
  );
  elements.makeBaseline.addEventListener("click", () => {
    baseline = { ...parameters };
    baselineViews = {...views};
    showSaveStatus();
  });
  elements.reset.addEventListener("click", () => {
    parameters = { ...(baseline ?? defaults) };
    views=normalizeViews({...(baselineViews??viewDefaults),monthlyTarget:views.monthlyTarget},parameters);
    ({parameters,baseline,views,baselineViews}=reconcileFxSettings({parameters,baseline,views,baselineViews}));
    syncInputs();
    report(elements.inputStatus, "");
    saveAndRecalculate();
  });
  showBaseline();
  recalculate();
  showSaveStatus();
  const chartObserver=new ResizeObserver(()=>{if(results.length)renderChart(elements.summaryChart,results,calculated,renderOptions());});
  chartObserver.observe(elements.summaryChart);
  elements.startup.hidden = true;
  plan=connectPlan({hadLocal,onChange:reload,status:(message,kind)=>{
    for(const el of [elements.storageStatus,elements.planSyncStatus]){el.textContent=message;el.dataset.sync=kind;}
    elements.useServerPlan.hidden=elements.overwritePlan.hidden=kind!=="conflict";
    elements.saveDatabase.hidden=!(kind==="cached"||(kind==="pending"&&message.startsWith("尚未同步")));
  }});
  elements.saveDatabase.addEventListener("click",()=>plan.retry());
  elements.useServerPlan.addEventListener("click",()=>{if(confirm("读取服务器版本并放弃尚未同步的本机修改？"))plan.useServer();});
  elements.overwritePlan.addEventListener("click",()=>{if(confirm("以本机参数和年度记录覆盖服务器当前版本？"))plan.overwrite();});
  setupRoadmap();
  drawRoadmap();watchGoalYear();
  plan.ready.finally(()=>connectFx(reload));
}

try {
  init();
} catch (error) {
  elements.startup.textContent = "计算器加载失败，请刷新页面后重试。";
  logDiagnostic("startup");console.error("Wealth startup failed");
}
