import {connectFx} from "./fx.mjs";
import {routeDefs,simulateRetirement} from "./model.mjs";
import {loadSettings,storeSettings,retirementFields,fieldChoices,validValue,normalizeViews,storageKey,calculationReadiness,monetaryInputs,refreshMoneyInput,parseInputValue,recordMoneyEdit,displayInputValue} from "./parameters.mjs";
import {renderChart,checkpoints,moneyScale,analyticPlot,retirementVariants,bindYearSlider,setYearSlider,updateContent} from "./view.mjs";
const $=id=>document.getElementById(id);
let state=loadSettings(),result=null,workScenarios=[];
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
 const pension=r=>r.ks+r.au;
 const selected=state.views.snapshotYear??p.years;
 const point=result.fullAnnual[selected];
 const at=(v,y)=>fmt.format(scale(v,y,10000));
 $("fiChartUnit").textContent="万 "+cur+(real?" · 今天购买力":" · 名义金额");
 updateContent($("fiSnapshot"),point?`<span>统一对比时点 · ${selected===0?"当前":`第 ${selected} 年`} · ${p.start+selected} 年底 · ${selected<result.workYears?"工作阶段":"退休阶段"}</span><strong>${at(point.total,selected)} 万 ${cur}</strong><span>可动用 ${at(point.liquid,selected)} 万 ${cur} · 中国资产余值 ${at(point.china??0,selected)} 万 ${cur}</span>`:`<span>统一对比时点 · 第 ${selected} 年</span><strong>超出本页模拟范围</strong><small>本页模拟至从现在起第 ${result.workYears+result.retirementYears} 年；可增加退休模拟年限，原参数不会自动修改。</small>`);
 $("fiPeriod").textContent=`基于 ${routeDefs[p.fiRoute].id} · ${routeDefs[p.fiRoute].name}；工作 ${result.workYears} 年，${result.retirementStartYear} 年1月辞职，退休第 ${n} 年末为 ${last.calendarYear} 年底（主页面模拟年限不限制此页）。${real?" 今天购买力（年通胀2%）。":" 名义金额。"}`;
 updateContent($("fiCards"),[["辞职时净资产",first.total,0],["辞职时可动用资产",first.liquid,0],[`辞职 ${n} 年后净资产`,last.total,n],[`辞职 ${n} 年后可动用资产`,last.liquid,n]].map(([label,amount,y])=>`<article><small>${label}</small><strong>${value(amount,y)} 万 ${cur}</strong></article>`).join(""));
 const short=result.firstRetirementShortfall;
 const firstMonth=result.months[0];
 const monthly=(v,m)=>fmt.format(scale(v,m.year));
 if(firstMonth){
  const message=`辞职首月：卖出股票 ${monthly(firstMonth.withdrawal,firstMonth)} ${cur}；股息 ${monthly(firstMonth.dividendCash,firstMonth)}，Super 养老金 ${monthly(firstMonth.superPension,firstMonth)}，股票投资税 ${monthly(firstMonth.ibkrTax,firstMonth)} ${cur}。`;
  $("fiPeriod").textContent+=" "+message;
 }
 $("fiStatus").textContent=short===null?"模拟期内未出现退休资金缺口（并非保证财务自由）。":`首次资金缺口：辞职后第 ${Math.floor(short/12)+1} 年、第 ${short%12+1} 个月；期末累计缺口 ${value(last.short,n)} 万 ${cur}。`;
 const months=result.months;
 const monthLabels=months.map((_,i)=>"第"+(i+1)+"月");
 const selectedMonth=Math.max(0,Math.min(months.length-1,(selected-result.workYears)*12-1));
 const withdrawalChart=analyticPlot("退休每月收入、售股与股票税",cur+"/月"+(real?" · 今天购买力":""),[
  {name:"实际卖出",color:"#0f766e",values:months.map(m=>scale(m.withdrawal,m.year))},
  {name:"IBKR 股息",color:"#3e8de5",values:months.map(m=>scale(m.dividendCash,m.year))},
  {name:"Super 养老金",color:"#d4a04b",values:months.map(m=>scale(m.superPension,m.year))},
  {name:"股票投资税",color:"#be185d",values:months.map(m=>scale(m.ibkrTax,m.year))},
 ],monthLabels,selectedMonth);
 const labels=result.annual.map(r=>r.year),cursor=Math.max(0,Math.min(n,selected-result.workYears)),unit="万 "+cur+(real?" · 今天购买力":""),line=(name,color,fn)=>({name,color,values:labels.map((y)=>fn(y))}),annualValue=(key,y)=>y?result.months.slice((y-1)*12,y*12).reduce((s,m)=>s+scale(m[key]??0,m.year,10000),0):0;
 updateContent($("fiVisuals"),withdrawalChart+analyticPlot("退休资金缺口与可动用资产",unit,[line("可动用资产","#0f766e",y=>scale(result.annual[y].liquid,result.workYears+y,10000)),line("未融资缺口","#d97587",y=>scale(result.annual[y].short,result.workYears+y,10000))],labels,cursor)+analyticPlot("退休年度生活及住房支出",unit,[["生活","life"],["租房","ownRent"],["房贷","mortgage"],["持房","propertyCost"]].map(([name,key],i)=>line(name,["#3e8de5","#19a889","#d4a04b","#a78bfa"][i],y=>annualValue(key,y))),labels,cursor,"stack")+analyticPlot("延后辞职 · 同一退休年限末可动用资产",unit, [{name:"期末可动用",color:"#0f766e",values:workScenarios.map(s=>scale(s.annual.at(-1).liquid,s.workYears+s.retirementYears,10000))},{name:"期末未融资缺口",color:"#d97587",values:workScenarios.map(s=>scale(s.annual.at(-1).short,s.workYears+s.retirementYears,10000))}],workScenarios.map(s=>"工作"+s.workYears+"年"),0,"line",workScenarios.map(s=>s.workYears))+"<p class=\"muted\">每个情景退休年限相同，结束年份不同。并非收益保证。</p>");
 const rows=checkpoints(n).map(y=>{const r=result.annual[y];return `<tr><td>${y===0?"辞职时（第0年）":`第${y}年`} · ${r.calendarYear}年底</td>${[r.total,r.liquid,pension(r),r.home-r.debt,r.china??0,r.short].map(x=>`<td>${value(x,y)}</td>`).join("")}</tr>`}).join("");
 updateContent($("fiTable"),`<table><thead><tr><th>辞职后年份 · 万 ${cur}</th><th>净资产</th><th>可动用资产</th><th>退休金</th><th>纽澳房产净权益</th><th>中国未售资产</th><th>资金缺口</th></tr></thead><tbody>${rows}</tbody></table>`);
 renderChart($("fiChart"),[{id:"净资产",color:"#2563eb",annual:result.annual},{id:"可动用资产",color:"#0f766e",annual:result.annual.map(r=>({...r,total:r.liquid}))}],{...p,years:n},{metric:"total",currency:cur,real,yearOffset:result.workYears,snapshotYear:selected>=result.workYears&&selected<=result.workYears+n?selected-result.workYears:null});
}
let lastKey=null;function recalc(){
 const ready=calculationReadiness(state.parameters,{retirement:true});
 setYearSlider(yearSlider,state.parameters,state.views.snapshotYear,ready.ready);
 if(!ready.ready){result=null;lastKey=null;$("fiPeriod").textContent="请先填写基础及本页退休参数（尚缺 "+ready.missing.length+" 项）。";for(const id of ["fiCards","fiChart","fiVisuals","fiTable","fiStatus","fiSnapshot","fiChartUnit"])$(id).replaceChildren();return;}
 const key=JSON.stringify(ready.parameters);
 if(key!==lastKey){result=simulateRetirement(ready.parameters);workScenarios=retirementVariants(ready.parameters,result,simulateRetirement);lastKey=key;}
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
