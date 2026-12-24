import { power, annualInflation } from "./model.mjs";
import { ticks as axisTicks, stack, stackOffsetDiverging, area, arc, pie } from "./d3-charts.mjs";
import { scrubPlot, captureInspection, restoreInspection } from "./chart-interaction.mjs";
import { signedColor, seriesColor, plotColors } from "./chart-colors.mjs";
export { scrubPlot };

const formatters = [0, 1].map(
  (digits) =>
    new Intl.NumberFormat("en-NZ", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }),
);
const format = (value, digits = 0) => formatters[Math.min(digits,1)].format(value);
const sumSuper = ({ ks, au }) => ks + au;
const metricValue = (year, key) => {
  if (key === "super") return sumSuper(year);
  if (key === "equity") return year.home - year.debt + (year.china??0);
  return year[key] ?? 0;
};

export const checkpoints = (years) =>
  Array.from({ length: years + 1 }, (_, year) => year).filter(
    (year) => year % 5 === 0 || year === years,
  );

function showSliderYear(input) {
  const year = input.valueAsNumber;
  const start = Number(input.dataset.startYear);
  const label = year === 0 ? "起始年底"+(start?" · "+start+" 年":"") : `第 ${year} 年${start ? ` · ${start + year} 年末` : ""}`;
  input.closest(".year-slider").querySelector("[data-year-value]").textContent = input.disabled ? "—" : label;
  input.setAttribute("aria-valuetext", label);
}

export function setYearSlider(input, { years, start }, year, ready) {
  input.max = years ?? 0;
  input.value = year ?? years ?? 0;
  input.dataset.startYear = start ?? "";
  input.disabled = !ready;
  input.closest(".year-slider").querySelector("[data-year-max]").textContent = years ? `第 ${years} 年` : "—";
  showSliderYear(input);
}

export function bindYearSlider(input, preview, commit) {
  let frame;
  function draw() {
    frame = undefined;
    if (!input.disabled) preview(input.valueAsNumber);
  }
  input.addEventListener("input", () => {
    showSliderYear(input);
    frame ??= requestAnimationFrame(draw);
  });
  input.addEventListener("change", () => {
    if (frame !== undefined) {
      cancelAnimationFrame(frame);
      draw();
    }
    commit();
  });
}

// Keep SVG nodes and their running animations when a year changes.
export function updateContent(target, markup) {
  if (!target.ownerDocument) {
    target.innerHTML = markup;
    return;
  }
  const template = target.ownerDocument.createElement("template");
  template.innerHTML = markup;
  reconcileChildren(target, template.content);
}

function reconcileChildren(target, source, preserveInspection = false) {
  for (const [index, incoming] of [...source.childNodes].entries()) {
    const current = target.childNodes[index];
    if (current?.isEqualNode(incoming)) continue;
    if (!current) {
      target.append(incoming.cloneNode(true));
    } else if (current.nodeType !== incoming.nodeType || current.nodeName !== incoming.nodeName) {
      current.replaceWith(incoming.cloneNode(true));
    } else if (current.nodeType !== 1) {
      if (current.nodeValue !== incoming.nodeValue) current.nodeValue = incoming.nodeValue;
    } else {
      // A resize or cross-tab storage event can redraw the same plot just after
      // a user presses Home. Its model data did not change: only reconcile the
      // static plot, leaving the live accessible readout and inspection overlays.
      const keep = preserveInspection || (current.hasAttribute("data-inspecting") &&
        current.hasAttribute("data-scrub") &&
        current.getAttribute("data-scrub") === incoming.getAttribute("data-scrub"));
      if (keep && current.matches(".plot-scrub-tip,.plot-scrub-marker,.plot-scrub-dots")) continue;
      const inspection=keep?null:captureInspection(current,incoming);
      const transient = name => keep && (name === "data-inspecting" || name === "data-pointer-focus" ||
        (current.getAttribute("role") === "slider" && ["aria-valuenow","aria-valuetext"].includes(name)));
      for (const { name } of [...current.attributes]) {
        if (!transient(name) && !incoming.hasAttribute(name)) current.removeAttribute(name);
      }
      for (const { name, value } of incoming.attributes) {
        if (!transient(name) && current.getAttribute(name) !== value) current.setAttribute(name, value);
      }
      reconcileChildren(current, incoming, keep);
      restoreInspection(current,inspection);
    }
  }
  while (target.childNodes.length > source.childNodes.length) target.lastChild.remove();
}

// Table cells are composed only from fixed labels and formatted numbers.
function table(headers, rows) {
  return `<table>
    <thead><tr>${headers.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
    <tbody>${rows
      .map(
        ([label, ...cells]) => `<tr><th scope="row">${label}</th>
      ${cells
        .map((cell) =>
          typeof cell === "object"
            ? `<td class="best">${cell.value}</td>`
            : `<td>${cell}</td>`,
        )
        .join("")}</tr>`,
      )
      .join("")}</tbody>
  </table>`;
}

export function currencyFactor(parameters, currency) {
  return {NZD:1,AUD:1/parameters.fx,RMB:parameters.rmbfx,USD:parameters.usdfx??0.60}[currency]??1;
}
// Model balances and flows are NZD. Input presentation converts separately; storage retains native units.
export function moneyScale(parameters, currency, real=false) {
  const factor=currencyFactor(parameters,currency);
  return (value, year=0, divisor=1)=>value*factor/(real?power(parameters.inflation??annualInflation,year):1)/divisor;
}
function displayScale(parameters, { metric, currency, real, yearOffset=0 }) {
  const scale=moneyScale(parameters,currency,real);
  return (value, year)=>scale(value,year+yearOffset,metric==="avgDca"?1:10000);
}

const attribute = value => String(value).replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[ch]);
const yearLabel = value => typeof value === "number" ? `第 ${value} 年` : value;
const plotEntries = sets => sets.map(s=>[s.name,s.values]);
const seriesPoints = (labels, sets, x) =>
  labels.map((label,i)=>[x(i),yearLabel(label),sets.map(([name,values])=>[name,values[i]??0])]);

export function renderChart(target, results, parameters, options) {
  const { metric, snapshotYear, selectedRoute=0 } = options;
  const markerYear = snapshotYear ?? 0;
  const markerVisibility = snapshotYear == null ? "hidden" : "visible";
  const width = target.clientWidth;
  const height = target.clientHeight;
  if (!width || !height) return;
  const scale = displayScale(parameters, options);
  const values = results.map(({ annual }) =>
    annual.map((row) => scale(metricValue(row, metric), row.year)),
  );
  const min = Math.min(0, ...values.flat());
  const max = Math.max(1, ...values.flat());
  const axisFormat = new Intl.NumberFormat("zh-CN", {
    notation: "compact",
    maximumFractionDigits: 1,
  });
  const left = Math.min(
    width / 3,
    Math.max(
      42,
      13 +
        Math.max(axisFormat.format(min).length, axisFormat.format(max).length) *
          7,
    ),
  );
  const sets = results.map((route,i)=>series(route.id,values[i]));
  const ends = routeEnds(sets,11);
  const right = ends.margin;
  const top = 11;
  const bottom = height - 28;
  const x = (year) => left + ((width - left - right) * year) / parameters.years;
  const y = (value) => top + ((bottom - top) * (max - value)) / (max - min);
  const grid = axisTicks(min,max,4).map(value => {
    const position = y(value);
    return `<line x1="${left}" x2="${width - right}" y1="${position}" y2="${position}" stroke="${value===0?"var(--muted)":"var(--line)"}" stroke-width="${value===0?1.2:1}"/>
      <text x="${left - 7}" y="${position + 4}" text-anchor="end">${axisFormat.format(value)}</text>`;
  });
  const yearSpacing = Math.max(5, 5 * Math.ceil(40 / (x(5) - x(0))));
  const labels = checkpoints(parameters.years)
    .filter(
      (year) =>
        year === 0 ||
        year === parameters.years ||
        (year % yearSpacing === 0 && x(parameters.years) - x(year) >= 40),
    )
    .map(
      (year) =>
        `<text x="${x(year)}" y="${height - 7}" text-anchor="middle">${year}年</text>`,
    );
  const colors = plotColors(sets);
  const lines = results.map((_, index) => {
    const series = values[index];
    const points = series
      .map((value, year) => `${x(year)},${y(value)}`)
      .join(" ");
    return `<polyline ${dashAttribute(routePattern(index,selectedRoute))} points="${points}" fill="none" stroke="${colors[0][index]}" stroke-width="${index===selectedRoute?3.5:2.4}"
      stroke-linecap="round" stroke-linejoin="round"/>
      <circle data-snapshot-marker cx="${x(markerYear)}" cy="${y(series[markerYear])}" r="4"
      fill="${colors[markerYear][index]}" stroke="var(--surface)" stroke-width="1.5" visibility="${markerVisibility}"/>`;
  });
  const offset=options.yearOffset??0,events=new Map();
  if(["summaryChart","fiCompareChart"].includes(target.id)){
   const add=(route,label,month)=>{
    if(month==null||!Number.isFinite(month))return;
    const year=month/12-offset;if(year<0||year>parameters.years)return;
    const at=Math.round(year),name=label+"（起点后 "+Math.round(month*10)/10+" 个月）";
    const found=events.get(at)??new Map(),ids=found.get(name)??[];
    if(!ids.includes(route.id))ids.push(route.id);found.set(name,ids);events.set(at,found);
   };
   for(const route of results){
    if(route.sale?.home>0)add(route,"卖房",route.sale.month);add(route,"赴澳",route.moveMonth);
    add(route,"购房",route.purchase?.month);if(parameters.loan>0)add(route,"还清房贷",route.cleared==null?null:route.cleared*12);
    add(route,"辞职",route.retirementMonth);
    const age=parameters.currentAge??30;
    if(route.annual.some(row=>row.ks>0||row.auLockedNZ>0))add(route,"NZ退休金65岁解锁",Math.max(0,(65-age)*12));
    if(route.annual.some(row=>row.au>(row.auLockedNZ??0)))add(route,"AU退休金达到领取条件",Math.max(0,Math.min((65-age)*12,route.retirementMonth==null?Infinity:Math.max(route.retirementMonth,(60-age)*12))));
   }
  }
  const eventText=at=>[...events.get(at)].map(([name,ids])=>ids.join("/")+" "+name).join("、");
  const markers=[...events].map(([year])=>`<path data-event-marker d="M ${x(year)} ${top} v 7" stroke="var(--muted)" stroke-width="2"><title>${attribute(eventText(year))}</title></path>`).join("");
  const svg=`<svg viewBox="0 0 ${width} ${height}" fill="var(--muted)" font-size="11">
    <g>${grid.join("")}</g><g>${labels.join("")}</g><g>${markers}</g>
    <path data-snapshot-marker d="M ${x(markerYear)} ${top} V ${bottom}" stroke="var(--muted)" stroke-dasharray="4 4" visibility="${markerVisibility}"/>
    <g>${lines.join("")}</g>${ends.draw(width-right,y,bottom)}</svg>`;
  const entries=plotEntries(sets);
  const pointLabels=results[0].annual.map(row=>row.year);
  const unit=(metric==="avgDca"?"":"万 ")+options.currency;
  updateContent(target,scrubPlot(target.getAttribute("aria-label")??"净资产走势",unit,svg,seriesPoints(pointLabels,entries,x).map((point,i)=>events.has(i)?[point[0],point[1]+" · "+eventText(i),point[2]]:point),{start:top,end:bottom,initial:markerYear,colors,line:true,patternKey:selectedRoute}));
  const key = target.ownerDocument?.getElementById(target.id+"Legend");
  if (key) {
    const titles = results.map(r=>r.name?r.id+" "+r.name.replace("卖房 · ","").replace("买一室老公寓","购房"):r.id);
    updateContent(key,legend(titles,colors[markerYear],true,null,selectedRoute));
  }
}

export function renderOverview(elements, results, parameters, options) {
  const { currency, real, snapshotYear: year, selectedRoute=0 } = options;
  const reference=results[selectedRoute];
  const netAssetScale = displayScale(parameters, {
    ...options,
    metric: "total",
  });
  const display = (value) => format(netAssetScale(value, year), 1);
  const basis = real ? ` · 起始年底购买力（${parameters.inflation??annualInflation}% 年通胀）` : "";
  elements.horizon.textContent = `${year ? `${parameters.start+year} 年底 · 第 ${year} 年` : `${parameters.start} 年底 · 起始`}净资产 · 万 ${currency}`;
  if(elements.summaryUnit)elements.summaryUnit.textContent=`万 ${currency}`+basis;
  if(elements.summaryChart)renderChart(elements.summaryChart,results,parameters,{...options,metric:"total"});
  const balances = results.map(r=>series(r.id,r.annual.map(a=>netAssetScale(a.total,a.year))));
  const colors = plotColors(balances);
  updateContent(elements.kpis, results
    .map((route,j) => {
      const row = route.annual[year];
      return `<article class="kpi" ${j===selectedRoute?'data-selected-route="true" aria-current="true"':""} style="--route:${colors[year][j]}">
      <h3><span class="route-code">${route.id}</span>${route.name}</h3>
      <small class="muted" ${row.purchaseFundingGap>0?'data-purchase-unfunded':'hidden'}>购房款不足，仍按租房计算</small><strong>${display(row.total)}</strong>${sparkline(balances[j].values.slice(0,year+1),colors.slice(0,year+1).map(row=>[row[j]]),"万 "+currency,route.id,routePattern(j,selectedRoute))}
      <dl><div><dt>股票</dt><dd>${display(row.stock)}</dd></div>${row.housingCash>0?`<div><dt>购房预留现金</dt><dd>${display(row.housingCash)}</dd></div>`:""}
      <div><dt>退休金</dt><dd>${display(sumSuper(row))}</dd></div><div><dt>当地房产净值</dt><dd>${display(row.home-row.debt)}</dd></div><div><dt>中国资产余值</dt><dd data-china-value>${display(row.china??0)}</dd></div>${row.short>0?`<div><dt>资金缺口</dt><dd>${display(row.short)}</dd></div>`:""}<div><dt>相对 ${reference.id} 差额</dt><dd>${display(row.total-reference.annual[year].total)}</dd></div></dl>
    </article>`;
    })
    .join(""));
  updateContent(elements.taxComparison,taxComparisonMarkup(results,parameters,options,{workYears:options.workYears??null}));
}


export function sparkline(values,colors=plotColors([{values}]),unit="",name="",index=0){
  const min=Math.min(...values),span=Math.max(1,Math.max(...values)-min),x=i=>2+116*i/Math.max(1,values.length-1);
  const svg=`<svg class="sparkline" viewBox="0 0 120 28"><polyline ${dashAttribute(index)} fill="none" stroke="${colors[0][0]}" stroke-width="2" points="${values.map((v,i)=>x(i)+","+(26-24*(v-min)/span)).join(" ")}"/></svg>`;
  return scrubPlot(name+" 净资产走势",unit,svg,seriesPoints(values.map((_,i)=>i),[["净资产",values]],x),{start:2,end:26,initial:values.length-1,colors,line:true,patternKey:index});
}

// End labels make even perfectly coincident routes identifiable. Leave room
// for joined labels and move close neighbours apart without shifting the data.
function routeEnds(sets,font){
  const groups=new Map();
  if(sets.length===4 && sets.every(s=>/^[A-D]$/.test(s.name))){
    for(const {name,values} of sets){
      const end=values.at(-1);
      groups.set(end,groups.has(end)?groups.get(end)+"/"+name:name);
    }
  }
  const margin=12+font*.7*Math.max(1,...[...groups.values()].map(s=>s.length));
  function draw(x,y,bottom){
    const rows=[...groups].map(([v,label])=>({at:y(v),label})).sort((a,b)=>a.at-b.at);
    let previous=-Infinity;
    for(const row of rows){
      row.pos=Math.max(previous+font*1.25,row.at);
      previous=row.pos;
    }
    for(let i=rows.length-1;i>=0;i--){
      rows[i].pos=Math.min(rows[i].pos,i===rows.length-1?bottom:rows[i+1].pos-font*1.25);
    }
    return rows.map(({pos,at,label})=>
      `<path d="M${x+1} ${at} L${x+5} ${pos}" stroke="${label.length===1?seriesColor(label):"var(--muted)"}" /><text x="${x+6}" y="${pos+font*.35}" fill="${label.length===1?seriesColor(label):"var(--muted)"}" font-weight="700">${label}</text>`).join("");
  }
  return {margin,draw};
}

// Swap the selected route with A so only the selected route is solid.
const routePattern=(index,selected=0)=>index===selected?0:index===0?selected:index;
const dashAttribute=j=>`data-pattern="${j}" `+(j?`data-route-dash="" stroke-dasharray="${["","9 5","1 5","9 4 1 4"][j]}"`:'pathLength="1"');
const axisNumber=new Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:1});
function legend(names,colors,line=false,amounts=null,selectedRoute=0){
  return '<div class="analytics-legend">'+names.map((name,j)=>
    `<span><i ${line?'data-line="'+routePattern(j,selectedRoute)+'" ':''}style="background:${colors[j]}"></i>${name}${amounts?' <b>'+format(amounts[j],1)+'</b>':''}</span>`
  ).join("")+'</div>';
}
const frame=(name,unit,body)=>'<article class="analytic-card"><h3>'+name+'</h3><small>'+unit+'</small>'+body+'</article>';
const series=(name,values,direction=1)=>({name,values,direction});
export function analyticPlot(name,unit,sets,labels,selected,kind="line",{positions=null,compact=true,colors=plotColors(sets),routeKey=false,selectedRoute=0,axisLabels=labels,tickEvery=null}={}){
 const font=compact?14:11,ends=routeEnds(sets,font);
 const w=compact?360:480,h=225,l=compact?55:49,r=ends.margin,t=15,b=188,n=labels.length;
 const sum=(i,positive)=>sets.reduce((v,s)=>v+(positive?Math.max(0,s.values[i]):Math.min(0,s.values[i])),0);
 const vals=kind==="line"?sets.flatMap(s=>s.values):labels.flatMap((_,i)=>[sum(i,true),sum(i,false)]);
 const min=Math.min(0,...vals),max=Math.max(1,...vals),y=v=>t+(b-t)*(max-v)/(max-min);
 const continuous=kind==="line"||kind==="area",step=(w-l-r)/Math.max(1,n-(continuous?1:0)),x=i=>positions&&positions.at(-1)>positions[0]?l+(w-l-r)*(positions[i]-positions[0])/(positions.at(-1)-positions[0]):l+step*(i+(continuous?0:.5));
 const grid=axisTicks(min,max,4).map(v=>{return '<line x1="'+l+'" x2="'+(w-r)+'" y1="'+y(v)+'" y2="'+y(v)+'" stroke="'+(v===0?"var(--muted)":"var(--line)") +'" stroke-width="'+(v===0?1.2:1)+'"/><text x="'+(l-5)+'" y="'+(y(v)+4)+'" text-anchor="end">'+axisNumber.format(v)+'</text>';}).join("");
 const stride=tickEvery??(compact?([1,2,5,10,20,25,50].find(step=>step>=(n-1)/5)??Math.ceil(n/6)):Math.ceil(n/6));
 // Reserve the actual estimated label widths, including the end-aligned last label.
 const width=v=>[...String(v)].reduce((a,c)=>a+font*(c.charCodeAt(0)>255?1:.65),0);
 const endLeft=x(n-1)-width(axisLabels.at(-1));let lastRight=x(0)+width(axisLabels[0])/2;
 const show=i=>{if(i===0||i===n-1)return true;if(i%stride!==0)return false;
  const half=width(axisLabels[i])/2,centre=x(i);
  if(centre-half<lastRight+4||centre+half>endLeft-4)return false;
  lastRight=centre+half;return true;};
 const ticks=axisLabels.map((v,i)=>show(i)?'<text x="'+x(i)+'" y="207" text-anchor="'+(i===n-1?'end':'middle')+'">'+v+'</text>':"").join("");
 const cursor='<line data-snapshot-marker x1="'+x(selected)+'" x2="'+x(selected)+'" y1="'+t+'" y2="'+b+'" stroke="var(--muted)" stroke-dasharray="3 4"/>';
 const layers=kind==="line"?[]:stack().keys(sets.map((_,j)=>j)).value((i,j)=>kind==="area"?Math.max(0,sets[j].values[i]):sets[j].values[i]).offset(stackOffsetDiverging)(labels.map((_,i)=>i));
 const areas=()=>layers.map((layer,j)=>{
   const path=area().x((_,i)=>x(i)).y0(v=>y(v[0])).y1(v=>y(v[1]))(layer);
   return `<path class="segment" d="${path}" fill="${colors[0][j]}"><title>${sets[j].name}</title></path>`;
 }).join("");
 const lines=()=>sets.map((s,j)=>`<polyline ${dashAttribute(routePattern(j,selectedRoute))} fill="none" stroke="${colors[0][j]}" stroke-width="${j===selectedRoute?3.5:2.4}" stroke-linecap="round" stroke-linejoin="round" points="${s.values.map((v,i)=>x(i)+','+y(v)).join(" ")}"/><circle class="segment" data-snapshot-marker cx="${x(selected)}" cy="${y(s.values[selected])}" r="4" fill="${colors[selected][j]}"><title>${s.name} ${format(s.values[selected],1)}</title></circle>`).join("");
 const bars=()=>labels.map((label,i)=>layers.map((layer,j)=>{
   const v=sets[j].values[i],[low,high]=layer[i],half=Math.min(16,step*.35);
   return `<rect class="segment" x="${x(i)-half}" y="${y(high)}" width="${half*2}" height="${Math.abs(y(low)-y(high))}" rx="1" fill="${colors[i][j]}"><title>${label} ${sets[j].name} ${format(v,1)}</title></rect>`;
 }).join("")).join("");
 const marks=kind==="area"?areas():kind==="line"?lines():bars();
 const svg='<svg viewBox="0 0 '+w+' '+h+'" fill="var(--muted)" font-size="'+(compact?14:11)+'">'+'<g>'+grid+'</g><g>'+ticks+'</g>'+cursor+'<g>'+marks+'</g>'+(kind==='line'?ends.draw(w-r,y,b):'')+'</svg>';
 const key=!routeKey?legend(sets.map(s=>s.name),colors[selected],kind==="line",sets.map(s=>s.values[selected]),selectedRoute)
  :legend(sets.map(s=>s.name),colors[0]);
 return frame(name,unit,scrubPlot(name,unit,svg,seriesPoints(labels,plotEntries(sets),x),{start:t,end:b,initial:selected,colors,line:kind==="line",patternKey:selectedRoute})+key);
}
function allocationRing(sets,colors,i,unit,label,centre,empty,compact=false){
 const vals=sets.map(s=>Math.max(0,s.values[i])),total=vals.reduce((a,b)=>a+b,0);
 const rings=pie().sort(null)(vals).map((slice,j)=>slice.value?'<path d="'+arc().innerRadius(49.5).outerRadius(70.5)(slice)+'" transform="translate(80 80)" class="segment" fill="'+colors[j]+'"><title>'+sets[j].name+'</title></path>':"").join("");
 const svg='<svg viewBox="0 0 160 160"><circle cx="80" cy="80" r="60" fill="none" stroke="var(--line)" stroke-width="21"/>'+rings+'<text x="80" y="76" text-anchor="middle" fill="var(--muted)" font-size="11">'+centre+'</text><text x="80" y="94" text-anchor="middle" fill="var(--ink)" font-size="15" font-weight="700">'+(compact?axisNumber.format(total):format(total,1))+'</text></svg>';
 const points=[],ringColors=[];let turn=0;
 vals.forEach((value,j)=>{
  const share=total?value/total:0;
  if(share>0){points.push([turn,sets[j].name,[["金额",value],["占比",format(share*100,1)+"%"]]]);ringColors.push(colors[j]); }
  turn+=share;
 });
 if(!points.length)points.push([0,empty,[["金额",0]]]);
 return '<div class="allocation">'+scrubPlot(label,unit,svg,points,{axis:"ring",colors:ringColors})+'<div class="analytics-legend">'+sets.map((s,j)=>'<span><i style="background:'+colors[j]+'"></i>'+s.name+' <b>'+format(vals[j],1)+' · '+format(total?vals[j]/total*100:0,1)+'%</b></span>').join("")+'</div></div>';
}
function allocation(sets,colors,i,unit,net,debt,short){
 return frame("所选年份资产配置",unit,allocationRing(sets,colors,i,unit,"正资产配置比例","正资产合计","无正资产")+'<div class="analytics-legend"><span>房贷 <b>'+format(debt,1)+'</b></span><span>未融资缺口 <b>'+format(short,1)+'</b></span><span>净资产 <b>'+format(net,1)+'</b></span></div>');
}
export function renderAssetAnalytics(target,route,parameters,views){
 if(!target)return;const scale=moneyScale(parameters,views.currency,views.real),unit="万 "+views.currency+(views.real?" · 起始年底购买力":""),labels=route.annual.map(a=>a.year),i=views.snapshotYear??parameters.years,row=route.annual[i];
 const make=(name,key)=>series(name,route.annual.map(a=>scale(a[key]??0,a.year,10000)));
 const assets=[["IBKR / 股票","stock"],["KiwiSaver","ks"],["AU Super","au"],["当地房产","home"],["中国资产","china"],["购房预留现金","housingCash"]].filter(([,key])=>key!=="housingCash"||route.annual.some(a=>a.housingCash>0)).map(([name,key])=>make(name,key));
 const value=key=>scale(row[key]??0,i,10000);
 // Cumulative flows use the same per-month purchasing-power convention as the tax comparison.
 const cumulative=(name,amount,direction=1)=>{
   let total=0;const values=[0];
   route.months.forEach((m,j)=>{total+=scale(amount(m),m.year,10000);if((j+1)%12===0)values.push(total);});
   return series(name,values,direction);
 };

 const colors=plotColors(assets);
 updateContent(target, allocation(assets,colors[i],i,unit,value("total"),value("debt"),value("short"))
  +analyticPlot("年度正资产构成",unit,assets,labels,i,"area",{colors})
  +analyticPlot("净资产与可动用金融资产",unit,[make("净资产","total"),make("可动用金融资产","liquid")],labels,i)
  +analyticPlot("累计投资税及税后 Super 供款",unit,[cumulative("投资税",m=>(m.ibkrTax??0)+(m.nzPensionTax??0)+(m.superTax??0)+(m.div296??0),-1),cumulative("税后供款",m=>m.ncc??0)],labels,i).replace("</article>",route.au?'<p class="muted" data-ncc-note>税后供款（NCC）并非全部 Super 供款。上一财年末 Super 总余额达到适用门槛（2026–27 财年为 A$210 万），或当年可用 NCC 额度用完时，税后供款暂停；剩余可投资资金进入 IBKR。雇主及符合额度的税前供款仍可继续。未来按已公布税表，未知年份沿用最近一期。</p></article>':"</article>"));
}

// Signed household cash-flow ledger. Gross income and gross employer contributions
// enter once; fresh pension contributions are net of their contribution taxes.
// Reinvested gains, in-account investment taxes and asset sales/transfers are not
// household cash flows. A positive financing-gap entry is unpaid costs, not income.
const cashCategories=[
 ["税前工资",m=>m.gross],
 ["雇主退休金供款",m=>m.employer],
 ["房租收入",m=>m.rent],
 ["其他收入",m=>m.otherIncome+m.gift+m.dividendCash+m.kiwiPension+m.superPension],
 ["税费",m=>-(m.tax+m.ibkrTax+m.employee+m.employer+m.ncc-m.kiwiIn-m.auIn)],
 ["房贷还款",m=>-m.mortgage-m.extra],
 ["房租及持房成本",m=>-m.ownRent-m.propertyCost],
 ["生活及一次性支出",m=>-m.life-m.cashSpecial],
 ["KiwiSaver",m=>-m.kiwiIn],
 ["AU Super",m=>-m.auIn],
 ["IBKR 定投 / 提款",m=>-m.dca],
 ["未融资 / 回补缺口",m=>m.cashShort],
];

// Split positive and negative flows before averaging. A year containing both
// deposits and withdrawals must show both uses and sources, not just the net.
export function cashAllocationData(results,parameters,{currency,real}){
 const scale=moneyScale(parameters,currency,real);
 const zero=()=>Array.from({length:parameters.years+1},()=>cashCategories.map(()=>0));
 return results.map(({id,months})=>{
   const received=zero(),spent=zero();
   for(const [i,m] of months.entries())cashCategories.forEach(([,amount],j)=>{
     const signed=amount(m),value=scale(Math.abs(signed)<1e-8?0:signed,m.year)/12,y=Math.floor(i/12)+1;
     (value>=0?received:spent)[y][j]+=Math.abs(value);
   });
   const annual=received.map((row,y)=>row.map((v,j)=>v-spent[y][j]));
   return {id,annual,received,spent};
 });
}
// Keep household income and expenses distinct from transfers into or out of
// investments. In an unfunded year, unpaid bills are not income.
export function cashYearBreakdown(route,year,parameters,views){
 const {received,spent}=cashAllocationData([route],parameters,views)[0];
 const inc=received[year].map(v=>v*12),out=spent[year].map(v=>v*12);
 const scale=moneyScale(parameters,views.currency,views.real);
 const months=year===0?[]:route.months.slice((year-1)*12,year*12);
 const sum=fn=>months.reduce((n,m)=>n+scale(fn(m),m.year),0);
 const gift=sum(m=>m.gift),dividend=sum(m=>m.dividendCash),kiwiDraw=sum(m=>m.kiwiPension),superDraw=sum(m=>m.superPension);
 const clean=v=>Math.abs(v)<1e-7?0:v;
 const row=(label,value,color)=>({label,value:clean(value),color});
 const source=seriesColor("税前工资"),expenseColor=seriesColor("税费");
 const income=[row("税前工资（含奖金）",inc[0]-out[0],source),row("雇主退休金供款",inc[1]-out[1],source),
   row("房租收入",inc[2]-out[2],source),row("父母资助",gift,source),row("股息现金收入",dividend,source),
   row("其他收入",inc[3]-out[3]-gift-dividend-kiwiDraw-superDraw,source),
   ...[4,5,6,7].filter(j=>inc[j]>0).map(j=>row(cashCategories[j][0]+"退回",inc[j],source))];
 const expenses=[4,5,6,7].map(j=>row(cashCategories[j][0],out[j],expenseColor));
 const ncc=sum(m=>m.ncc??0);
 const deposits=[row("KiwiSaver 供款",out[8],seriesColor("KiwiSaver")),row("AU Super 税前供款净额",out[9]-ncc,seriesColor("AU Super")),row("AU Super 税后供款（NCC）",ncc,seriesColor("税后供款")),row("IBKR 定投",out[10],seriesColor("IBKR"))];
 const withdrawals=[row("KiwiSaver 提款",kiwiDraw+inc[8],seriesColor("KiwiSaver")),row("AU Super 提款",superDraw+inc[9],seriesColor("AU Super")),row("IBKR 提款",inc[10],seriesColor("IBKR"))];
 const total=rows=>clean(rows.reduce((n,r)=>n+r.value,0));
 const incomeTotal=total(income),expenseTotal=total(expenses),difference=clean(incomeTotal-expenseTotal);
 const investmentTotal=clean(total(deposits)-total(withdrawals));
 return {income,expenses,deposits,withdrawals,incomeTotal,expenseTotal,difference,investmentTotal,unfunded:inc[11],repaid:out[11]};
}

// The fixed income → budget → allocation topology needs only proportional
// ribbons, not a general graph layout. Both sides conserve the same quantity.
const cashShortLabels={
 "税前工资（含奖金）":"税前工资","雇主退休金供款":"雇主供款","股息现金收入":"股息收入",
 "房租及持房成本":"住房成本","生活及一次性支出":"生活/其他","KiwiSaver 供款":"KiwiSaver",
 "AU Super 税前供款净额":"Super 税前","AU Super 税后供款（NCC）":"Super NCC",
 "本期新增未融资缺口":"未融资缺口","偿还之前的资金缺口":"回补缺口"
};
export function cashFlowLayout(data){
 const left=[],right=[];
 const add=(rows,source)=>rows.forEach(r=>(source===(r.value>=0)?left:right).push({...r,width:Math.abs(r.value)}));
 add(data.income,true);add(data.expenses,false);add(data.deposits,false);
 add(data.withdrawals.filter(r=>r.value!==0),true);
 const gap=(label,value,color)=>({label,value,color});
 if(data.unfunded)add([gap("本期新增未融资缺口",data.unfunded,seriesColor("未融资缺口（非收入）"))],true);
 if(data.repaid)add([gap("偿还之前的资金缺口",data.repaid,seriesColor("回补缺口"))],false);
 const total=rows=>rows.reduce((v,r)=>v+r.width,0),imbalance=total(left)-total(right);
 if(Math.abs(imbalance)>1e-6)add([gap("未对账差额",Math.abs(imbalance),seriesColor("未融资缺口（非收入）"))],imbalance<0);
 const amount=Math.max(total(left),total(right)),height=Math.max(248,34*Math.max(left.length,right.length)+24);
 const span=height-30,slot=(r,k)=>Math.max(28,r.width*k),extent=(rows,k)=>rows.reduce((v,r)=>v+slot(r,k),0)+Math.max(0,rows.length-1)*4;
 let lo=0,hi=amount?span/amount:0;
 for(let i=0;i<22;i++){const k=(lo+hi)/2;if(Math.max(extent(left,k),extent(right,k))<=span)lo=k;else hi=k;}
 const middle=(height-amount*lo)/2;
 const layout=rows=>{
  let y=(height-extent(rows,lo))/2,centre=middle;
  return rows.map(r=>{
   const h=r.width*lo,box=slot(r,lo),node={...r,h,y:y+box/2,centre};
   y+=box+4;centre+=h;return node;
  });
 };
 return {left:layout(left),right:layout(right),height,middle,band:amount*lo,amount,imbalance};
}
function cashFlowPlot(data,unit,label,divisor){
 const {left,right,height,middle,band,amount,imbalance}=cashFlowLayout(data);
 const points=[],colors=[],labels=[],ribbons=[];
 const number=v=>{const exact=format(v/divisor,1);return exact.length>13?axisNumber.format(v/divisor):exact;};
 const ribbon=(x,y,X,Y,h)=>{const m=(x+X)/2;return `M${x},${y} C${m},${y} ${m},${Y} ${X},${Y} L${X},${Y+h} C${m},${Y+h} ${m},${y+h} ${x},${y+h} Z`;};
 for(const [rows,source] of [[left,true],[right,false]])for(const r of rows){
  const i=points.length,x=source?104:252,y=r.y-r.h/2,tx=source?98:266,anchor=source?"end":"start";
  const short=cashShortLabels[r.label]??(r.label.endsWith("退回")?(cashShortLabels[r.label.slice(0,-2)]??r.label.slice(0,-2))+"退回":r.label);
  points.push([r.y,r.label,[["金额",r.value/divisor]],x+4]);colors.push([r.color]);
  if(r.h>0){
   const path=source?ribbon(x+8,y,176,r.centre,r.h):ribbon(184,r.centre,x,y,r.h);
   ribbons.push(`<path data-flow-index="${i}" d="${path}" fill="${r.color}" class="cash-ribbon"/>`);
  }
  labels.push(`<g data-flow-index="${i}"><rect class="cash-hit" x="${source?0:260}" y="${r.y-14}" width="${source?104:100}" height="28" fill="transparent"/><rect class="cash-node" x="${x}" y="${y}" width="8" height="${r.h}" rx="1" fill="${r.color}"/><text x="${tx}" y="${r.y-2}" text-anchor="${anchor}" fill="var(--muted)">${short}</text><text x="${tx}" y="${r.y+11}" text-anchor="${anchor}" fill="var(--ink)" font-weight="${r.width?600:400}">${number(r.value)}</text></g>`);
 }
 const svg=`<svg viewBox="0 0 360 ${height}" font-size="11.5"><text x="98" y="12" text-anchor="end" fill="var(--muted)" font-weight="600">资金来源</text><text x="266" y="12" fill="var(--muted)" font-weight="600">资金去向</text>${ribbons.join("")}<rect x="176" y="${middle}" width="8" height="${band}" rx="2" fill="var(--muted)"/>${labels.join("")}</svg>`;
 return scrubPlot(label,unit,svg,points,{axis:"flow",colors})+(amount===0?'<p class="muted">本年无现金流。</p>':"")+(Math.abs(imbalance)>1e-6?'<p class="muted">存在未对账差额，请核对现金流。</p>':"");
}
function cashBreakdownChart(data,year,route,views,monthly){
 const divisor=monthly?12:1,amount=v=>format(v/divisor,1);
 const label=monthly?"月均现金流":"年度现金流",unit=views.currency+(monthly?"/月":"/年")+(views.real?" · 起始年底购买力":"");
 const title=label+" · "+route.id+" · 第 "+year+" 年";
 const stat=(name,value,color="var(--ink)")=>'<div><span>'+name+'</span><strong style="color:'+color+'">'+amount(value)+'</strong></div>';
 const summary='<div class="cash-summary">'+stat("收入合计",data.incomeTotal)+stat("支出合计",data.expenseTotal)+stat("收入 − 支出",data.difference,signedColor(data.difference))+stat("净投资合计",data.investmentTotal,signedColor(data.investmentTotal))+'</div>';
 return frame(title,unit,summary+cashFlowPlot(data,unit,label,divisor)+(data.withdrawals.some(r=>r.value!==0)||data.unfunded||data.repaid?'<p class="muted">投资提款（非收入）和未融资缺口不计收入；净投资已扣提款。</p>':""));
}

export function renderCash(elements,results,year,parameters,views){
 const route=results[views.detailRoute??0],data=cashYearBreakdown(route,year,parameters,views);
 updateContent(elements.cashVisuals,cashBreakdownChart(data,year,route,views,false)+cashBreakdownChart(data,year,route,views,true));
}

export function monthlyCsv(results, parameters, currency="NZD") {
  const keys = [
    "year",
    "retired", "withdrawal", "preInvestmentTaxCash", "superTaxSale", "dividendCash", "superPension", "kiwiPension",
    "gross",
    "net",
    "gift",
    "rent",
    "mortgage",
    "interest",
    "principal",
    "extra",
    "propertyCost",
    "ownRent",
    "life",
    "special",
    "china", "chinaProceeds", "chinaTransfer", "chinaSold",
    "purchaseEquity", "kiwiToSuper", "nzPir",
    "tax",
    "surplus",
    "dca",
    "sacrifice", "fundTax", "division293", "wageTaxSaved", "netTaxSaved",
    "ibkrTax","nzPensionTax","superTax","div296","auTaxable","auTaxBasisReset","ncc","nccRemaining","ccFiscalCap","ccCarryUsed","ccCarryRemaining","cumInvestmentTax","cumNcc","kiwiOverflow","liquid",
    "superIn", "kiwiIn", "auIn", "employer", "employee", "otherIncome", "cashSpecial", "cashShort",
    "stock",
    "ks",
    "au", "auPension", "auAccumulation", "auLockedNZ",
    "home",
    "debt",
    "short",
    "total","cumGrossReturn",
  ];
  // Fiscal CC/NCC limits are tracked natively in AUD; other money fields are NZD.
  // CSV is nominal audit data, independent of the purchasing-power toggle.
  const nativeAud=new Set(["nccRemaining","ccFiscalCap","ccCarryUsed","ccCarryRemaining"]);
  const nonMoney=new Set(["year","retired","chinaSold","nzPir","auTaxable"]);
  const scale=moneyScale(parameters,currency);
  const headers=keys.map(key=>nonMoney.has(key)?key:key+"_"+currency);
  const rows=results.flatMap(({id,months})=>months.map((month,index)=>
    [id,index+1,...keys.map(key=>(nonMoney.has(key)?month[key]:scale(month[key]*(nativeAud.has(key)?parameters.fx:1))).toFixed(1))].join(",")
  ));
  return "\ufeff"+[["route","month",...headers].join(","),...rows].join("\n");
}

export function waterfallSteps(pairs){let running=0;const rows=pairs.map(([name,value])=>{const start=running;running+=value;return {name,value,start,end:running};});return [...rows,{name:"B−A 合计",value:running,start:0,end:running}];}
export function waterfall(pairs,unit){
  const rows=waterfallSteps(pairs),max=Math.max(1,...rows.flatMap(r=>[Math.abs(r.start),Math.abs(r.end)])),x=v=>260+150*v/max;
  const color=signedColor;
  const svg='<svg viewBox="0 0 480 '+(rows.length*31+12)+'" fill="var(--muted)" font-size="11"><path d="M260 0 V'+rows.length*31+'" stroke="var(--line)"/>'+rows.map((r,i)=>'<text x="4" y="'+(i*31+19)+'">'+r.name+'</text><rect x="'+Math.min(x(r.start),x(r.end))+'" y="'+(i*31+5)+'" width="'+Math.abs(x(r.end)-x(r.start))+'" height="17" fill="'+color(r.value)+'"><title>'+format(r.value,1)+'</title></rect><text x="476" y="'+(i*31+19)+'" text-anchor="end">'+format(r.value,1)+'</text>').join("")+'</svg>';
  return frame("A/B 净资产差额瀑布图",unit,scrubPlot("A/B 差额归因瀑布图",unit,svg,
    rows.map((r,i)=>[i*31+13.5,r.name,[["差额",r.value],["累积",r.end]]]),{axis:"y",start:0,end:480,colors:rows.map(r=>[color(r.value)])}));
}

export function retirementVariants(p,baseline,run){return [baseline,...[1,3,5].filter(extra=>baseline.workYears+extra<=100).map(extra=>run({...p,fiWorkYears:baseline.workYears+extra}))];}

const taxCategories=[["工资税及 ACC","tax"],["股票投资税（FIF / CGT / 股息）","ibkrTax"],["NZ 退休金投资税","nzPensionTax"],["AU Super 投资税","superTax"],["AU Super 供款税","fundTax"],["Division 293","division293"],["Division 296","div296"]];
export function taxComparisonData(results,parameters,{currency,real,snapshotYear}){
 const scale=moneyScale(parameters,currency,real);
 return results.map(route=>{
  const totals=taxCategories.map(()=>0),investment=[0];let running=0;
  for(const [i,row] of route.months.entries()){
   const amounts=taxCategories.map(([,key])=>scale(row[key]??0,row.year,10000));
   if(i<snapshotYear*12)amounts.forEach((value,j)=>totals[j]+=value);
   running+=amounts[1]+amounts[2]+amounts[3]+amounts[6];
   if((i+1)%12===0)investment.push(running);
  }
  return {id:route.id,totals,investment};
 });
}
export function taxComparisonMarkup(results,parameters,options,{workYears=null}={}){
 const data=taxComparisonData(results,parameters,options),year=options.snapshotYear;
 const unit="万 "+options.currency+(options.real?" · 起始年底购买力":"");
 const sets=taxCategories.map(([name],i)=>series(name,data.map(r=>r.totals[i]),-1));
 const lines=data.map(r=>series(r.id,r.investment,-1));
 const labels=results[0].annual.map(a=>a.year);
 let ratioMarkup="";
 {
 const scale=moneyScale(parameters,options.currency,options.real);
 const ratios=results.map((route,i)=>{
   let prior=0,gross=0;
   for(const row of route.months.slice(0,year*12)){
     const total=row.cumGrossReturn??0;gross+=scale(total-prior,row.year,10000);prior=total;
   }
   const tax=data[i].investment[year];
   const money=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:3,minimumFractionDigits:1});
   return [route.id,money.format(gross),money.format(tax),gross>0?format(100*tax/gross,1)+"%":"—"];
 });
 const taxRatio=table(["路线","税前收益","投资税","税 / 收益"],ratios);
  ratioMarkup='<details class="data-disclosure"><summary>累计投资税占税前投资收益</summary><p class="muted">金额：'+unit+'</p><div class="table-scroll tax-ratio-table">'+taxRatio+'</div><p class="muted">股票及退休账户税前投资收益，不含房产升值、工资、本金及供款税；收益非正时比例不显示。</p></details>';
 }
 const breakdown=analyticPlot("各路径累计税费",unit,sets,data.map(r=>r.id),options.selectedRoute??0,"stack",{compact:true,routeKey:true});
 const trend=analyticPlot("累计投资税走势",unit,lines,labels.map(year=>year+"年"),year,"line",{compact:true,selectedRoute:options.selectedRoute??0});
 const fi=workYears!==null;
 return '<section class="tax-analysis" aria-label="税务负担对比"><h3>'+(fi?'财务自由 · ':'')+'税费对比 · 第 '+year+' 年</h3>'
  +(fi?'<p class="muted">第 0 年为起始年底，第 '+workYears+' 年末辞职。从起始年底累计至所选对比年份；包含工作和退休期间实际扣税，辞职后工资税及 ACC 不再增加。超过本页期限则以期末为准。</p>':'')
  +'<p class="muted">按实际模拟扣税月份累计；股票投资税包含 FIF 或 CGT 与股息税。不含未单列的 ESCT、印花税及未实现利得潜在税款。</p>'
  +'<div class="analytics-grid tax-charts">'+trend+breakdown+'</div>'+ratioMarkup+'</section>';
}
