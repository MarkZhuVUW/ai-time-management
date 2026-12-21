import {connectFx} from "./fx.mjs";
import {analyze,drawSensitivity} from "./sensitivity.mjs";
import { snapshot, taxPolicy } from "./tax.mjs";
import { routeDefs, simulate, auGross, growth, compareAuckland } from "./model.mjs";
import {
  defaults,
  fieldChoices,
  groups,
  importSettings,
  loadSettings,
  storeSettings,
  serializeSettings, normalizeViews, storageKey, viewDefaults,
  validValue, calculationReadiness, monetaryInputs, refreshMoneyInput, parseInputValue, recordMoneyEdit, reconcileFxSettings, displayInputValue, oneDecimal,
} from "./parameters.mjs";
import {
  bindYearSlider,
  updateContent,
  setYearSlider,
  currencyFactor, moneyScale, waterfall,
  monthlyCsv,
  renderCash,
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
let { parameters, baseline, views, baselineViews } = loadSettings();
let results = [], calculated=null, lastSimulationKey=null;
const inputs = new Map();
let inflationOrigin;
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
  elements.storageStatus.textContent = storeSettings({ parameters, baseline, views, baselineViews })
    ? "参数及显示设置已保存到此浏览器"
    : "浏览器无法保存参数，可导出 JSON 备份";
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
  const active=hash==="parameters"||hash==="compare"?"compare":["cash","sensitivity"].includes(hash)?hash:"annual";
  const yearSlot=active==="sensitivity"?elements.sensitivityYearSlot:elements.snapshotYearSlot;
  if(elements.snapshotYearControl.parentElement!==yearSlot)yearSlot.append(elements.snapshotYearControl);
  const inflation=inputs.get("inflation")?.closest("label");
  if(inflation&&inflationOrigin){
    if(active==="cash"&&inflation.parentElement!==elements.cashInflationSlot)elements.cashInflationSlot.prepend(inflation);
    else if(active!=="cash"&&inflation.parentElement===elements.cashInflationSlot)inflationOrigin.after(inflation);
  }
  elements.cashInflationSlot.hidden=active!=="cash";
  elements.cash.hidden=active!=="cash";
  elements.cashYearControl.hidden=active!=="cash";
  elements.snapshotYearControl.hidden=active!=="annual"&&active!=="sensitivity";
  elements.annual.hidden=active!=="annual";
  elements.sensitivity.hidden=active!=="sensitivity";
  elements.parameters.hidden=active!=="compare";
  document.querySelector(".fx-panel").hidden=active==="compare";
  elements.modelNotes.hidden=active!=="compare";
  elements.parameterLink.parentElement.hidden=active==="compare";
  for(const link of document.querySelectorAll("nav [data-view]")){
    if(link.dataset.view===active)link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  }
  if(active==="annual"&&results.length)renderChart(elements.summaryChart,results,calculated,renderOptions());
  if(active==="cash"&&results.length)renderCash(elements,results,views.cashYear,calculated,views);
  renderAB();renderSensitivity();
}
let sensitivityKey=null,sensitivityData=null;
function renderSensitivity(){
 if(elements.sensitivity.hidden)return;
 if(!calculated){elements.sensitivityResults.textContent="请先填写模型参数。";return;}
 const follow=parameters.pensionReturn==null,key=JSON.stringify([calculated,follow]);
 if(key!==sensitivityKey){sensitivityData=analyze(calculated,follow);sensitivityKey=key;}
 drawSensitivity(elements.sensitivityResults,sensitivityData,calculated,views,Number(elements.snapshotYear.value));
}
function renderAB(){
 if(!calculated||elements.sensitivity.hidden)return;
 const at=Number(elements.snapshotYear.value),cur=views.currency,scale=moneyScale(calculated,cur,views.real);
 const money=v=>new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1}).format(scale(v,at,10000))+" 万";
  const ab=compareAuckland(results[0],results[1],at);
  const signed=v=>(v>0?"+":"")+money(v);
  const pairs=[["卖房净回款",ab.bridge.sale],["中国资产净差额",ab.bridge.china],["住房现金流差额（含租金及还贷）",ab.bridge.housing],["IBKR 累计投资税差额",ab.bridge.investmentTax],["其他净现金流差额",ab.bridge.otherCash],["股票投资增长差额",ab.bridge.growth],["期末房产净值差额",ab.bridge.equity],["退休金差额",ab.bridge.pension]];
  updateContent(document.querySelector("#abComparison"), waterfall(pairs.map(([label,v])=>[label.replace("差额","").replace("（含租金及还贷）",""),scale(v,at,10000)]),"万 "+cur+(views.real?" · 今天购买力":""))+`<p class="ab-head">B 卖房租住 − A 持房：<strong>${signed(ab.total)} ${cur}</strong></p><div class="ab-grid">${pairs.map(([label,v])=>`<div><span>${label}</span><b class="${v<0?"ab-negative":v>0?"ab-positive":""}">${signed(v)}</b></div>`).join("")}</div><p class="muted">A 累计收到租金 ${money(ab.A.rentalIncome)}，还贷 ${money(ab.A.mortgage)}（其中利息 ${money(ab.A.interest)}），持房费用 ${money(ab.A.holding)}；B 累计自租 ${money(ab.B.rentPaid)}。A ${ab.A.cleared===null?"所选时点尚未还清房贷":`第 ${ab.A.cleared.toFixed(1)} 年还清房贷`}。租金固定涨1%/年、收租扣10%空置，自租全年付费；租金不缴税（模拟假设），不计入 FIF 应税收入基数。以上为${views.real?"今天购买力（累计金额按所选期末统一折现）":"名义金额"} ${cur}，差额逐项加总等于净资产差额。</p>`);
}
function renderOptions() {
  return {
    currency: elements.currency.value,
    real: elements.real.checked,
    metric: "total",
    selectedRoute: views.detailRoute,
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
  const readiness=calculationReadiness(parameters);
  const effective=readiness.parameters;
  updateAuSalaryPreview(effective);
  elements.inflationLabel.textContent="以今天购买力显示（"+effective.inflation+"% 通胀）";
  for(const [key,input] of inputs){
    input.closest("label").hidden=readiness.inactive.includes(key);
    if(numericInput(input)&&parameters[key]==null&&Number.isFinite(effective[key])){
      input.placeholder=displayInputValue(key,effective[key],effective,views.baseCurrency);
    }else input.removeAttribute("placeholder");
  }
  const { start, years } = parameters;
  const slider=document.getElementById("chinaSaleSlider");
  const maxYear=Math.max(years??100,parameters.chinaSellYear??0);
  slider.max=String(maxYear);slider.value=String(parameters.chinaSellYear??0);slider.disabled=!years;
  slider.style.setProperty("--range-fill",(100*Number(slider.value)/maxYear)+"%");
  document.getElementById("chinaSaleLabel").textContent=Number(slider.value)===0?"不卖 · 继续持有":`第 ${slider.value} 年末出售（${(start??0)+Number(slider.value)} 年）${Number(slider.value)>years?" · 超出主模拟期":""}`;
  document.getElementById("chinaSaleMax").textContent=`第 ${maxYear} 年`;
  elements.taxStatus.textContent = "按收入、资产与模拟月份自动采用 IRD / ATO / SRO 税表 · 最近核对 " + snapshot.checked + "（UTC） · 每周检查。";
  views=normalizeViews(views,parameters);
  elements.currency.value=views.currency;
  elements.real.checked=views.real;
  elements.draftStatus.hidden=readiness.ready;
  elements.draftStatus.textContent=readiness.ready?"":"尚缺 "+readiness.missing.filter(key=>inputs.has(key)).length+" 项个人或情景参数。";
  const next=readiness.missing.find(key=>inputs.has(key));
  elements.nextMissing.hidden=!next;
  elements.nextMissing.textContent=next?"填写"+inputs.get(next).closest("label").querySelector(".field-label").textContent:"";
  if(readiness.missing.some(key=>!inputs.has(key)))elements.draftStatus.textContent+=" 汇率尚未就绪，请联网重新打开或导入备份。";
  setYearSlider(elements.snapshotYear, parameters, views.snapshotYear, readiness.ready);
  setYearSlider(elements.cashYear, parameters, views.cashYear, readiness.ready);
  elements.cashMonth.value=String(views.cashMonth);elements.cashMonth.disabled=!readiness.ready||views.cashYear===0;
  for(const control of ["real","detailRoute","cashRoute","exportCsv"])elements[control].disabled=!readiness.ready;
  if(!readiness.ready){
    results=[];calculated=null;lastSimulationKey=null;sensitivityKey=null;sensitivityData=null;elements.sensitivityResults.replaceChildren();elements.abComparison.replaceChildren();renderSensitivity();
    for(const key of ["kpis","summaryChart","summaryChartLegend","summaryUnit","taxComparison","cashVisuals","assetVisuals","detailRoute","cashRoute"])elements[key].replaceChildren();
    document.getElementById("nzAutoTaxHelp").textContent="";
    const help="在「模型参数」中填写必填项后，这里会自动显示计算结果。";
    elements.cashVisuals.textContent=help;
    elements.horizon.textContent="所选年份资产快照";report(elements.modelStatus,"");return;
  }
  calculated=readiness.parameters;
  const simulationKey=JSON.stringify(calculated);
  if(simulationKey!==lastSimulationKey){results=routeDefs.map(route=>simulate(calculated,route));lastSimulationKey=simulationKey;}
  const nz=results[0].months[0];
  document.getElementById("nzAutoTaxHelp").textContent=`自动估算：首月 PIR ${nz.nzPir}% · IBKR ${nz.nzMethod}；后续按财年和资产变化更新。`;
  const selectedRoute = String(views.detailRoute);
  for(const select of [elements.detailRoute,elements.cashRoute]){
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
  renderOverview(elements, results, calculated, renderOptions());renderAB();renderSensitivity();
  renderCash(elements, results, Number(elements.cashYear.value), calculated,views);
  renderAssetAnalytics(elements.assetVisuals,results[views.detailRoute],calculated,views);
}

function syncInputs() {
  for (const [key, input] of inputs) {
    if (parameters[key]!==null && ["freq","aptFreq"].includes(key) && !Array.from(input.options).some(o => Number(o.value) === parameters[key])) {
      input.add(new Option("原设置 · 每年 " + parameters[key] + " 次", parameters[key]));
    }
    if(monetaryInputs[key])refreshMoneyInput(input,key,parameters,views.baseCurrency);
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
  const value=parseInputValue(key,target.value,parameters,views.baseCurrency);
  const valid = value===null||validValue(key, value);
  if (valid) target.removeAttribute("aria-invalid");
  else target.setAttribute("aria-invalid", "true");

  report(
    elements.inputStatus,
    [...inputs.values()].some(input=>input.getAttribute("aria-invalid")==="true")
      ? "请检查标红的输入。计算结果保留最后一次有效数值。"
      : "",
  );
  if(key==="inflation")report(elements.cashInflationStatus,valid?"":"通胀率须为 −5% 至 20%；保留最后有效值。");
  if (!valid) return;
  recordMoneyEdit(parameters,key,value,target.value,views.baseCurrency,views.baseCurrency);
  if(monetaryInputs[key]){const hint=target.closest("label").querySelector(".money-input-help");if(hint){const draft=target.value;refreshMoneyInput(target,key,parameters,views.baseCurrency);target.value=draft;}}
  if(target.dataset.range)input.value=value??"";
  saveAndRecalculate();
}

async function importParameters({ target }) {
  const file = target.files[0];
  if (!file) return;
  try {
    const imported = JSON.parse(await file.text());
    ({ parameters, baseline, views, baselineViews } = importSettings(imported, {parameters,baseline,views,baselineViews}));
  } catch {
    report(elements.inputStatus, "导入失败。请选择含有效参数的 JSON 文件。");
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

function init() {
  elements.fields.innerHTML = groups
    .map(
      ([label, description, fields], index) => `
    <details class="parameter-section" ${index === 0 ? "open" : ""}>
      <summary><span class="parameter-number" aria-hidden="true">${String(index+1).padStart(2,"0")}</span><span>${label}</span></summary>
      ${index===groups.length-1?`<details class="data-disclosure"><summary>查看自动假设与供款规则</summary><p class="muted">${description}</p></details>`:`<p class="muted parameter-description">${description}</p>`}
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
  inflationOrigin=document.createComment("inflation input home");
  inputs.get("inflation").closest("label").before(inflationOrigin);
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
  document.querySelector("nav [data-view=annual]").addEventListener("click",event=>{if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;event.preventDefault();location.hash="annual";showView();});
  document.querySelector("nav [data-view=cash]").addEventListener("click",event=>{if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;event.preventDefault();if(location.hash!=="#cash")history.pushState(null,"","#cash");showView();window.scrollTo(0,0);});
  elements.nextMissing.addEventListener("click",()=>{
    const input=inputs.get(calculationReadiness(parameters).missing.find(key=>inputs.has(key)));
    if(input){if(elements.parameters.hidden){location.hash="parameters";showView();}input.closest("details").open=true;input.focus();}
  });
  for(const fields of [elements.fields,elements.cashInflationSlot]){
    fields.addEventListener("input",onParameterInput);
    fields.addEventListener("focusout",e=>{const input=e.target,key=input.dataset.key;if(numericInput(input)&&inputs.has(key)&&input.getAttribute("aria-invalid")!=="true")input.value=displayInputValue(key,parameters[key],parameters,views.baseCurrency);});
  }
  for(const control of ["currency","real"]){
    elements[control].addEventListener("change",()=>{
      const value=control==="real"?elements.real.checked:elements[control].value;
      views=normalizeViews({[control]:value},parameters,views);
      showSaveStatus();
      if(results.length){
        renderOverview(elements,results,calculated,renderOptions());
        renderAB();renderSensitivity();
        renderCash(elements,results,views.cashYear,calculated,views);
        renderAssetAnalytics(elements.assetVisuals,results[views.detailRoute],calculated,views);
      }
    });
  }
  bindYearSlider(elements.snapshotYear, year => {
    views=normalizeViews({snapshotYear:year===parameters.years?null:year},parameters,views);
    renderOverview(elements,results,calculated,renderOptions());
    renderAB();renderSensitivity();
    renderAssetAnalytics(elements.assetVisuals,results[views.detailRoute],calculated,views);
  }, showSaveStatus);
  elements.cashMonth.innerHTML=options(Array.from({length:12},(_,i)=>[i+1,`第 ${i+1} 月`]));
  elements.cashMonth.addEventListener("change",()=>{
    views=normalizeViews({cashMonth:Number(elements.cashMonth.value)},parameters,views);
    if(results.length)renderCash(elements,results,views.cashYear,calculated,views);showSaveStatus();
  });
  bindYearSlider(elements.cashYear, year => {
    views=normalizeViews({cashYear:year},parameters,views);
    elements.cashMonth.disabled=year===0||!calculated;
    renderCash(elements,results,year,calculated,views);
  }, showSaveStatus);
  for(const select of [elements.detailRoute,elements.cashRoute])select.addEventListener("change",()=>{
    views=normalizeViews({detailRoute:Number(select.value)},parameters,views);
    elements.detailRoute.value=elements.cashRoute.value=String(views.detailRoute);
    showSaveStatus();if(results.length){
      renderOverview(elements,results,calculated,renderOptions());
      renderAssetAnalytics(elements.assetVisuals,results[views.detailRoute],calculated,views);
      renderCash(elements,results,views.cashYear,calculated,views);
    }
  });
  window.addEventListener("wealth-theme-change",e=>{views=normalizeViews({theme:e.detail},parameters,views);showSaveStatus();});
  const reload=()=>{({parameters,baseline,views,baselineViews}=loadSettings());syncInputs();showBaseline();recalculate();};
  window.addEventListener("pageshow",e=>{if(e.persisted)reload();});
  window.addEventListener("storage",e=>{if(e.key===storageKey||e.key===null)reload();});
  elements.load.addEventListener("change", importParameters);
  elements.importParameters.addEventListener("click", () =>
    elements.load.click(),
  );
  elements.saveParameters.addEventListener("click", () =>
    download(
      JSON.stringify(serializeSettings({parameters,baseline,views,baselineViews}), null, 2),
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
    views=normalizeViews(baselineViews??viewDefaults,parameters);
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
  connectFx(reload);
}

try {
  init();
} catch (error) {
  elements.startup.textContent = "计算器加载失败，请刷新页面后重试。";
  console.error(error);
}
