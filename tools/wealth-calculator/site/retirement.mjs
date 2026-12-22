import {connectFx} from "./fx.mjs";
import {routeDefs,simulateRetirement} from "./model.mjs";
import {loadSettings,storeSettings,retirementFields,fieldChoices,validValue,normalizeViews,storageKey,calculationReadiness,monetaryInputs,refreshMoneyInput,parseInputValue,recordMoneyEdit,displayInputValue} from "./parameters.mjs";
import {renderChart,moneyScale,analyticPlot,taxComparisonMarkup,bindYearSlider,setYearSlider,updateContent} from "./view.mjs";
const $=id=>document.getElementById(id);
let state=loadSettings(),result=null,routeResults=[];
const fmt=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1,minimumFractionDigits:1});
const fields=$("fiFields");
const yearSlider=$("fiSnapshotYear");
fields.innerHTML=retirementFields.map(([key,label,_,min,step,max=1e12])=>`<label class="field"><span class="field-label">${label}</span>${fieldChoices[key]?`<select data-key="${key}"><option value="">请选择</option>${fieldChoices[key].map(([v,n])=>`<option value="${v}">${n}</option>`).join("")}</select>`:`<input data-key="${key}" type="number" ${key==="fiLife"?'placeholder="沿用所在国预算"':""} min="${min}" max="${max}" step="${step}" inputmode="decimal">`}<span class="field-help">${monetaryInputs[key]?'<small class="muted money-input-help" hidden></small>':""}</span></label>`).join("");
function sync(){for(const input of fields.querySelectorAll("[data-key]")){const key=input.dataset.key;if(monetaryInputs[key])refreshMoneyInput(input,key,state.parameters,state.views.baseCurrency);else input.value=input.type==="number"?displayInputValue(key,state.parameters[key],state.parameters,state.views.baseCurrency):state.parameters[key]??"";}$("fiCurrency").value=state.views.currency;$("fiReal").checked=state.views.real;}
function draw(){
 if(!result)return;
 const p=state.parameters,cur=$("fiCurrency").value,real=$("fiReal").checked;
 const scale=moneyScale(p,cur,real);
 const value=(v,y)=>fmt.format(scale(v,result.workYears+y,10000));
 const first=result.annual[0],last=result.annual.at(-1),n=result.retirementYears;
 const selected=state.views.snapshotYear??p.years;
 const horizon=result.workYears+n,year=Math.min(horizon,selected);
 const point=result.fullAnnual[selected];
 const at=(v,y)=>fmt.format(scale(v,y,10000));
 $("fiChartUnit").textContent="万 "+cur+(real?" · 今天购买力":" · 名义金额");
 $("fiCompareUnit").textContent=$("fiChartUnit").textContent+" · 从现在起第0–"+horizon+"年 · 第"+result.workYears+"年末辞职";
 const chartOptions={metric:"total",currency:cur,real,snapshotYear:year};
 renderChart($("fiCompareChart"),routeDefs.map((route,i)=>({...routeResults[i],...route,annual:routeResults[i].fullAnnual})),{...p,years:horizon},{...chartOptions,selectedRoute:p.fiRoute});

 const taxYear=year;
 const taxRoutes=routeResults.map((r,i)=>({...routeDefs[i],annual:r.fullAnnual,months:r.fullMonths}));
 updateContent($("fiTaxComparison"),taxComparisonMarkup(taxRoutes,p,{currency:cur,real,snapshotYear:taxYear,selectedRoute:p.fiRoute},{workYears:result.workYears}));

 updateContent($("fiSnapshot"),point?`<span>统一对比时点 · ${selected===0?"当前":`第 ${selected} 年`} · ${p.start+selected} 年底 · ${selected<result.workYears?"工作阶段":"退休阶段"}</span><strong>${at(point.total,selected)} 万 ${cur}</strong><span>可动用 ${at(point.liquid,selected)} 万 ${cur} · 中国资产余值 ${at(point.china??0,selected)} 万 ${cur}</span>`:`<span>统一对比时点 · 第 ${selected} 年</span><strong>超出本页模拟范围</strong><small>本页模拟至从现在起第 ${result.workYears+result.retirementYears} 年；可增加退休模拟年限，原参数不会自动修改。</small>`);
 $("fiPeriod").textContent=`基于 ${routeDefs[p.fiRoute].id} · ${routeDefs[p.fiRoute].name}；工作 ${result.workYears} 年，${result.retirementStartYear} 年1月辞职，退休第 ${n} 年末为 ${last.calendarYear} 年底（主页面模拟年限不限制此页）。${real?` 今天购买力（年通胀${p.inflation??2}%）。`:" 名义金额。"}`;
 updateContent($("fiCards"),[["辞职时净资产",first.total,0],["辞职时可动用资产",first.liquid,0],[`辞职 ${n} 年后净资产`,last.total,n],[`辞职 ${n} 年后可动用资产`,last.liquid,n]].map(([label,amount,y])=>`<article class="kpi"><h3>${label}</h3><strong>${value(amount,y)} 万 ${cur}</strong></article>`).join(""));
 const short=result.firstRetirementShortfall;
 $("fiStatus").dataset.funded=String(short===null);
 const firstMonth=result.months[0];
 const monthly=(v,m)=>fmt.format(scale(v,m.year));
 if(firstMonth){
  const message=`辞职首月：卖出股票 ${monthly(firstMonth.withdrawal,firstMonth)} ${cur}；股息 ${monthly(firstMonth.dividendCash,firstMonth)}，Super 养老金 ${monthly(firstMonth.superPension,firstMonth)}，KiwiSaver 提款 ${monthly(firstMonth.kiwiPension,firstMonth)}，IBKR 投资税 ${monthly(firstMonth.ibkrTax,firstMonth)}，Super 实际投资税 ${monthly(firstMonth.superTax+firstMonth.div296,firstMonth)} ${cur}。`;
  $("fiPeriod").textContent+=" "+message;
 }
 $("fiStatus").textContent=short===null?"模拟期内未出现退休资金缺口（并非保证财务自由）。":`首次资金缺口：辞职后第 ${Math.floor(short/12)+1} 年、第 ${short%12+1} 个月；${last.short<=1e-7?"期末缺口已弥补。":fmt.format(scale(last.short,result.workYears+n,10000))==="0.0"?`期末累计缺口 ${fmt.format(scale(last.short,result.workYears+n))} ${cur}。`:`期末累计缺口 ${value(last.short,n)} 万 ${cur}。`}`;
 const labels=result.fullAnnual.map(r=>r.year),cursor=year,unit="万 "+cur+(real?" · 今天购买力":""),line=(name,key,direction)=>({name,direction,values:labels.map(y=>scale(result.fullAnnual[y][key],y,10000))});
 updateContent($("fiVisuals"),analyticPlot("资金缺口与可动用资产",unit,[line("可动用资产","liquid",1),line("未融资缺口","short",-1)],labels,cursor));
 renderChart($("fiChart"),[{id:"净资产",annual:result.fullAnnual},{id:"可动用资产",annual:result.fullAnnual.map(r=>({...r,total:r.liquid}))}],{...p,years:horizon},chartOptions);
}
let lastKey=null;function recalc(){
 const ready=calculationReadiness(state.parameters,{retirement:true});
 $("fiInflationLabel").textContent="以今天购买力显示（"+ready.parameters.inflation+"% 通胀）";
 setYearSlider(yearSlider,state.parameters,state.views.snapshotYear,ready.ready);
 $("fiResult").hidden=!ready.ready;
 if(!ready.ready){result=null;routeResults=[];lastKey=null;$("fiPeriod").textContent="请先填写基础及本页退休参数（尚缺 "+ready.missing.length+" 项）。";for(const id of ["fiCards","fiChart","fiChartLegend","fiCompareChartLegend","fiVisuals","fiStatus","fiSnapshot","fiChartUnit","fiCompareChart","fiCompareUnit","fiTaxComparison"])$(id).replaceChildren();return;}
 const {fiRoute,...shared}=ready.parameters,key=JSON.stringify(shared);
 if(key!==lastKey){routeResults=routeDefs.map((_,i)=>simulateRetirement({...shared,fiRoute:i}));lastKey=key;}
 result=routeResults[fiRoute];
 draw();
}
fields.addEventListener("input",e=>{const input=e.target,key=input.dataset.key;if(!key)return;const value=parseInputValue(key,input.value,state.parameters,state.views.baseCurrency);if(value!==null&&!validValue(key,value)){input.setAttribute("aria-invalid","true");$("fiError").hidden=false;$("fiError").textContent="请输入有效的年份或金额。保留上次有效计算。";return;}input.removeAttribute("aria-invalid");$("fiError").hidden=!!fields.querySelector('[aria-invalid="true"]')?false:true;recordMoneyEdit(state.parameters,key,value,input.value,state.views.baseCurrency,state.views.baseCurrency);if(monetaryInputs[key]){const draft=input.value;refreshMoneyInput(input,key,state.parameters,state.views.baseCurrency);input.value=draft;}storeSettings(state);recalc();});
fields.addEventListener("focusout",e=>{const input=e.target,key=input.dataset.key;if(input.type==="number"&&key&&input.getAttribute("aria-invalid")!=="true")input.value=displayInputValue(key,state.parameters[key],state.parameters,state.views.baseCurrency);});
function saveDisplay(){state=loadSettings();state.views=normalizeViews({currency:$("fiCurrency").value,real:$("fiReal").checked},state.parameters,state.views);storeSettings(state);draw();}
$("fiCurrency").addEventListener("change",saveDisplay);$("fiReal").addEventListener("change",saveDisplay);
bindYearSlider(yearSlider,year=>{
 state.views=normalizeViews({snapshotYear:year===state.parameters.years?null:year},state.parameters,state.views);
 draw();
},()=>storeSettings(state));
window.addEventListener("wealth-theme-change",e=>{state.views=normalizeViews({theme:e.detail},state.parameters,state.views);storeSettings(state);});
window.addEventListener("resize",draw);window.addEventListener("pageshow",e=>{if(e.persisted){state=loadSettings();sync();recalc();}});window.addEventListener("storage",e=>{if(e.key===storageKey||e.key===null){state=loadSettings();sync();recalc();}});sync();recalc();
connectFx(()=>{state=loadSettings();sync();recalc();});

function showExpenseView(){
 const actual=location.hash==="#cash",host=$("actualExpenses");
 document.body.classList.toggle("show-actual-expenses",actual);host.hidden=!actual;
 for(const [selector,active] of [["[data-expense-tab]",actual],["[data-fi-tab]",!actual]]){
  const tab=document.querySelector(selector);active?tab.setAttribute("aria-current","page"):tab.removeAttribute("aria-current");
 }
 if(actual)import("./expenses.mjs").then(m=>m.openExpensePanel(host)).catch(error=>{host.textContent=error.message||"现金流暂不可用，联网后切换重试。";});
}
window.addEventListener("hashchange",showExpenseView);showExpenseView();
