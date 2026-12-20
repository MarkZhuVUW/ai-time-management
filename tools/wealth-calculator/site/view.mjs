import { power, annualInflation } from "./model.mjs";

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
  const label = year === 0 ? "第 0 年（当前）" : `第 ${year} 年${start ? ` · ${start + year} 年末` : ""}`;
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

function reconcileChildren(target, source) {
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
      for (const { name } of [...current.attributes]) {
        if (!incoming.hasAttribute(name)) current.removeAttribute(name);
      }
      for (const { name, value } of incoming.attributes) {
        if (current.getAttribute(name) !== value) current.setAttribute(name, value);
      }
      reconcileChildren(current, incoming);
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

// One pointer/keyboard behavior for timelines, categorical charts and allocation rings.
export function scrubPlot(name,unit,svg,points,{axis="x",start=0,end=0,initial=0}={}){
  const i=Math.max(0,Math.min(points.length-1,initial));
  const label=points[i]?.[1]??"";
  const settings=attribute(JSON.stringify({points,axis,start,end,unit}));
  return `<div class="plot-scrub" data-axis="${axis}" data-scrub="${settings}">${svg.replace("<svg",`<svg role="slider" tabindex="0" aria-label="${attribute(name)}" aria-valuemin="0" aria-valuemax="${Math.max(0,points.length-1)}" aria-valuenow="${i}" aria-valuetext="${attribute(label)}"`).replace("</svg>",'<path class="plot-scrub-marker" visibility="hidden"/></svg>')}<div class="plot-scrub-tip" hidden></div></div>`;
}

const pointFor = (data,x,y) => {
  const values=data.points;
  if(data.axis==="ring"){
    const turn=(Math.atan2(y-80,x-80)/(2*Math.PI)+1.25)%1;
    const index=values.findIndex((point,i)=>turn>=point[0]&&turn<(values[i+1]?.[0]??1));
    return index<0?0:index;
  }
  const at=data.axis==="y"?y:x;
  return values.reduce((best,p,i)=>Math.abs(p[0]-at)<Math.abs(values[best][0]-at)?i:best,0);
};
const chartData = new WeakMap();
function plotTarget(node){
  const root=node?.closest?.("[data-scrub]");
  if(!root)return null;
  const raw=root.dataset.scrub, prior=chartData.get(root);
  if(prior?.raw===raw)return prior;
  const data={...JSON.parse(raw),raw,root,svg:root.querySelector("svg"),tip:root.querySelector(".plot-scrub-tip")};
  chartData.set(root,data);
  return data;
}
let visiblePlot=null;
function selectPlotPoint(data,i){
  const {svg,tip,axis,unit,start,end,points}=data;
  if(!points.length)return;
  if(visiblePlot&&visiblePlot.root!==data.root)clearPlot(visiblePlot);
  visiblePlot=data;
  i=Math.min(points.length-1,Math.max(0,i));
  if(!tip.hidden&&Number(svg.getAttribute("aria-valuenow"))===i)return;
  const [at,label,entries]=points[i];
  const marker=svg.querySelector(".plot-scrub-marker");
  tip.dataset.side=axis==="x"&&at>svg.viewBox.baseVal.width/2?"left":"right";
  marker.setAttribute("d",axis==="x"?`M ${at} ${start} V ${end}`:axis==="y"?`M ${start} ${at} H ${end}`:"");
  marker.setAttribute("visibility",axis==="ring"?"hidden":"visible");
  svg.setAttribute("aria-valuenow",String(i));
  const heading=svg.ownerDocument.createElement("strong");
  heading.textContent=label;
  const rows=entries.map(([series,value])=>{
    const text=fmtPlotValue(value,unit),row=svg.ownerDocument.createElement("div");
    row.textContent=series?`${series}：${text}`:text;
    return row;
  });
  tip.replaceChildren(heading,...rows);
  svg.setAttribute("aria-valuetext",[label,...rows.map(row=>row.textContent)].join("，"));
  tip.hidden=false;
}
const fmtPlotValue=(value,unit)=>typeof value==="number"?`${format(value,1)}${unit?" "+unit:""}`:String(value);
function clearPlot(data){
  if(visiblePlot?.root===data.root)visiblePlot=null;
  data.tip.hidden=true;
  data.svg.querySelector(".plot-scrub-marker").setAttribute("visibility","hidden");
}
function scrubPointer(event){
  const data=plotTarget(event.target);
  if(!data||event.type==="pointermove"&&event.pointerType!=="mouse"&&activePointers.get(event.pointerId)!==data.root)return;
  const matrix=data.svg.getScreenCTM();
  if(!matrix)return;
  const point=data.svg.createSVGPoint();
  point.x=event.clientX;point.y=event.clientY;
  const {x,y}=point.matrixTransform(matrix.inverse());
  if(event.type==="pointerdown"){
    activePointers.set(event.pointerId,data.root);
    // Preserve native vertical scrolling over timeline charts.
    if(event.isTrusted)data.svg.setPointerCapture?.(event.pointerId);
  }
  selectPlotPoint(data,pointFor(data,x,y));
}
const activePointers=new Map();
function dismissOutside(event){
  if(visiblePlot&&!visiblePlot.root.contains(event.target))clearPlot(visiblePlot);
}
if(typeof document!=="undefined"){
  document.addEventListener("pointerdown",event=>{
    dismissOutside(event);
    scrubPointer(event);
  },true);
  document.addEventListener("click",dismissOutside,true);
  document.addEventListener("pointermove",scrubPointer);
  document.addEventListener("pointerup",event=>activePointers.delete(event.pointerId));
  document.addEventListener("pointercancel",event=>{
    const data=plotTarget(event.target);
    if(data)clearPlot(data);
    activePointers.delete(event.pointerId);
  });
  document.addEventListener("pointerout",event=>{
    const data=plotTarget(event.target);
    if(data&&event.pointerType==="mouse"&&!data.root.contains(event.relatedTarget))clearPlot(data);
  });
  document.addEventListener("keydown",event=>{
    const data=plotTarget(event.target);
    if(!data)return;
    const current=Number(data.svg.getAttribute("aria-valuenow"));
    const next={Home:0,End:data.points.length-1,ArrowLeft:current-1,ArrowRight:current+1,ArrowDown:current-1,ArrowUp:current+1}[event.key];
    if(next===undefined&&event.key!=="Escape")return;
    event.preventDefault();
    if(next===undefined)clearPlot(data);else selectPlotPoint(data,next);
  });
}

export function renderChart(target, results, parameters, options) {
  const { metric, snapshotYear } = options;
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
  const right = 19;
  const top = 11;
  const bottom = height - 28;
  const x = (year) => left + ((width - left - right) * year) / parameters.years;
  const y = (value) => top + ((bottom - top) * (max - value)) / (max - min);
  const grid = Array.from({ length: 5 }, (_, index) => {
    const value = min + (index * (max - min)) / 4;
    const position = y(value);
    return `<line x1="${left}" x2="${width - right}" y1="${position}" y2="${position}" stroke="var(--line)"/>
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
  const lines = results.map(({ color }, index) => {
    const series = values[index];
    const points = series
      .map((value, year) => `${x(year)},${y(value)}`)
      .join(" ");
    return `<polyline pathLength="1" points="${points}" fill="none" stroke="${color}" stroke-width="2.5"
      stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="${x(markerYear)}" cy="${y(series[markerYear])}" r="4"
      fill="${color}" stroke="var(--surface)" stroke-width="1.5" visibility="${markerVisibility}"/>`;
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
    ${grid.join("")}${labels.join("")}${markers}
    <path d="M ${x(markerYear)} ${top} V ${bottom}" stroke="#849bb3" stroke-dasharray="4 4" visibility="${markerVisibility}"/>
    ${lines.join("")}</svg>`;
  const names=target.id==="fiChart"?["净资产","可动用金融资产"]:[];
  const entries=results.map((route,i)=>[route.id??names[i]??"",values[i]]);
  const pointLabels=results[0].annual.map(row=>row.year);
  const unit=(metric==="avgDca"?"":"万 ")+options.currency;
  updateContent(target,scrubPlot(target.getAttribute("aria-label")??"净资产走势",unit,svg,seriesPoints(pointLabels,entries,x).map((point,i)=>events.has(i)?[point[0],point[1]+" · "+eventText(i),point[2]]:point),{start:top,end:bottom,initial:markerYear}));
}

export function renderOverview(elements, results, parameters, options) {
  const { currency, real, snapshotYear: year } = options;
  const netAssetScale = displayScale(parameters, {
    ...options,
    metric: "total",
  });
  const display = (value) => format(netAssetScale(value, year), 1);
  const basis = real ? ` · 今天购买力（${parameters.inflation??annualInflation}% 年通胀）` : "";
  elements.horizon.textContent = `${year ? `第 ${year} 年` : "当前"}净资产 · 万 ${currency}`;
  if(elements.summaryUnit)elements.summaryUnit.textContent=`万 ${currency}`+basis;
  if(elements.summaryChart)renderChart(elements.summaryChart,results,parameters,{...options,metric:"total"});
  updateContent(elements.kpis, results
    .map((route) => {
      const row = route.annual[year];
      return `<article class="kpi" style="--route:${route.color}">
      <h3><span class="route-code">${route.id}</span>${route.name}</h3>
      ${row.purchaseFundingGap>0?'<small class="muted" data-purchase-unfunded>购房款不足，仍按租房计算</small>':""}<strong>${display(row.total)}</strong>${sparkline(route.annual.slice(0,year+1).map(a=>netAssetScale(a.total,a.year)),route.color,"万 "+currency,route.id)}
      <dl><div><dt>股票</dt><dd>${display(row.stock)}</dd></div>${row.housingCash>0?`<div><dt>购房预留现金</dt><dd>${display(row.housingCash)}</dd></div>`:""}
      <div><dt>退休金</dt><dd>${display(sumSuper(row))}</dd></div><div><dt>当地房产净值</dt><dd>${display(row.home-row.debt)}</dd></div><div><dt>中国资产余值</dt><dd data-china-value>${display(row.china??0)}</dd></div>${row.short>0?`<div><dt>资金缺口</dt><dd>${display(row.short)}</dd></div>`:""}<div><dt>相对 A 差额</dt><dd>${display(row.total-results[0].annual[year].total)}</dd></div></dl>
    </article>`;
    })
    .join(""));
  updateContent(elements.taxComparison,taxComparisonMarkup(results,parameters,options));
}


export function sparkline(values,color,unit="",name=""){
  const min=Math.min(...values),span=Math.max(1,Math.max(...values)-min),x=i=>2+116*i/Math.max(1,values.length-1);
  const svg=`<svg class="sparkline" viewBox="0 0 120 28"><polyline fill="none" stroke="${color}" stroke-width="1.6" points="${values.map((v,i)=>x(i)+","+(26-24*(v-min)/span)).join(" ")}"/></svg>`;
  return scrubPlot(name+" 净资产走势",unit,svg,seriesPoints(values.map((_,i)=>i),[["净资产",values]],x),{start:2,end:26,initial:values.length-1});
}
const palette=["#3e8de5","#19a889","#d4a04b","#a78bfa","#d97587","#7899ad"];
const axisNumber=new Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:1});
const legend=(series,i)=>'<div class="analytics-legend">'+series.map(s=>'<span><i style="background:'+s.color+'"></i>'+s.name+' <b>'+format(s.values[i]??0,1)+'</b></span>').join("")+'</div>';
const frame=(name,unit,body)=>'<article class="analytic-card"><h3>'+name+'</h3><small>'+unit+'</small>'+body+'</article>';
const series=(name,color,values)=>({name,color,values});
export function analyticPlot(name,unit,sets,labels,selected,kind="line",positions=null,compact=false){
 const w=compact?360:480,h=225,l=compact?55:49,r=compact?18:12,t=15,b=188,n=labels.length;
 const sum=(i,positive)=>sets.reduce((v,s)=>v+(positive?Math.max(0,s.values[i]):Math.min(0,s.values[i])),0);
 const vals=kind==="line"?sets.flatMap(s=>s.values):labels.flatMap((_,i)=>[sum(i,true),sum(i,false)]);
 const min=Math.min(0,...vals),max=Math.max(1,...vals),y=v=>t+(b-t)*(max-v)/(max-min);
 const continuous=kind==="line"||kind==="area",step=(w-l-r)/Math.max(1,n-(continuous?1:0)),x=i=>positions&&positions.at(-1)>positions[0]?l+(w-l-r)*(positions[i]-positions[0])/(positions.at(-1)-positions[0]):l+step*(i+(continuous?0:.5));
 const grid=Array.from({length:5},(_,i)=>{const v=min+(max-min)*i/4;return '<line x1="'+l+'" x2="'+(w-r)+'" y1="'+y(v)+'" y2="'+y(v)+'" stroke="var(--line)"/><text x="'+(l-5)+'" y="'+(y(v)+4)+'" text-anchor="end">'+axisNumber.format(v)+'</text>';}).join("");
 const stride=compact?[1,2,5,10,20,25,50].find(step=>step>=(n-1)/5):Math.ceil(n/6);
 // Reserve the actual estimated label widths, including the end-aligned last label.
 const font=compact?14:11,width=v=>[...String(v)].reduce((a,c)=>a+font*(c.charCodeAt(0)>255?1:.65),0);
 const endLeft=x(n-1)-width(labels.at(-1));let lastRight=x(0)+width(labels[0])/2;
 const show=i=>{if(i===0||i===n-1)return true;if(i%stride!==0)return false;
  const half=width(labels[i])/2,centre=x(i);
  if(centre-half<lastRight+4||centre+half>endLeft-4)return false;
  lastRight=centre+half;return true;};
 const ticks=labels.map((v,i)=>show(i)?'<text x="'+x(i)+'" y="207" text-anchor="'+(i===n-1?'end':'middle')+'">'+v+'</text>':"").join("");
 const cursor='<line x1="'+x(selected)+'" x2="'+x(selected)+'" y1="'+t+'" y2="'+b+'" stroke="var(--muted)" stroke-dasharray="3 4"/>';
 const areas=()=>{let lower=labels.map(()=>0);return sets.map(s=>{const upper=lower.map((v,i)=>v+Math.max(0,s.values[i])),points=upper.map((v,i)=>x(i)+","+y(v)).concat(lower.map((v,i)=>x(i)+","+y(v)).reverse());lower=upper;return '<polygon points="'+points.join(" ")+'" fill="'+s.color+'" fill-opacity=".8"><title>'+s.name+'</title></polygon>';}).join("");};
 const marks=kind==="area"?areas():kind==="line"?sets.map(s=>'<polyline fill="none" stroke="'+s.color+'" stroke-width="2.4" stroke-linejoin="round" points="'+s.values.map((v,i)=>x(i)+','+y(v)).join(" ")+'"/><circle cx="'+x(selected)+'" cy="'+y(s.values[selected])+'" r="4" fill="'+s.color+'"><title>'+s.name+' '+format(s.values[selected],1)+'</title></circle>').join(""):labels.map((label,i)=>{let pos=0,neg=0;return sets.map(s=>{const v=s.values[i],start=v>=0?pos:neg;if(v>=0)pos+=v;else neg+=v;return '<rect x="'+(x(i)-Math.min(16,step*.35))+'" y="'+Math.min(y(start),y(start+v))+'" width="'+Math.min(32,step*.7)+'" height="'+Math.abs(y(start+v)-y(start))+'" rx="1" fill="'+s.color+'"><title>'+label+' '+s.name+' '+format(v,1)+'</title></rect>';}).join("");}).join("");
 const svg='<svg viewBox="0 0 '+w+' '+h+'" fill="var(--muted)" font-size="'+(compact?14:11)+'">'+grid+ticks+cursor+marks+'</svg>';
 return frame(name,unit,scrubPlot(name,unit,svg,seriesPoints(labels,plotEntries(sets),x),{start:t,end:b,initial:selected})+legend(sets,selected));
}
function allocation(sets,i,unit,net,debt,short){
 const vals=sets.map(s=>Math.max(0,s.values[i])),total=vals.reduce((a,b)=>a+b,0);
 let offset=0;const rings=vals.map((v,j)=>{const arc=total?v/total*377:0,markup=arc?'<circle cx="80" cy="80" r="60" fill="none" stroke="'+sets[j].color+'" stroke-width="21" stroke-dasharray="'+arc+' '+(377-arc)+'" stroke-dashoffset="'+(-offset)+'" transform="rotate(-90 80 80)"/>':"";offset+=arc;return markup;}).join("");
 const svg='<svg viewBox="0 0 160 160"><circle cx="80" cy="80" r="60" fill="none" stroke="var(--line)" stroke-width="21"/>'+rings+'<text x="80" y="76" text-anchor="middle" fill="var(--muted)" font-size="11">正资产合计</text><text x="80" y="94" text-anchor="middle" fill="var(--ink)" font-size="15" font-weight="700">'+format(total,1)+'</text></svg>';
 const points=[];let turn=0;
 vals.forEach((value,j)=>{
  const share=total?value/total:0;
  if(share>0)points.push([turn,sets[j].name,[["金额",value],["占比",format(share*100,1)+"%"]]]);
  turn+=share;
 });
 if(!points.length)points.push([0,"无正资产",[["金额",0]]]);
 return frame("所选年份资产配置",unit,'<div class="allocation">'+scrubPlot("正资产配置比例",unit,svg,points,{axis:"ring"})+'<div class="analytics-legend">'+sets.map((s,j)=>'<span><i style="background:'+s.color+'"></i>'+s.name+' <b>'+format(vals[j],1)+' · '+format(total?vals[j]/total*100:0,1)+'%</b></span>').join("")+'</div></div><div class="analytics-legend"><span>房贷 <b>'+format(debt,1)+'</b></span><span>未融资缺口 <b>'+format(short,1)+'</b></span><span>净资产 <b>'+format(net,1)+'</b></span></div>');
}
function cashAnalytics(target,results,year,parameters,views){
 if(!target)return;const scale=moneyScale(parameters,views.currency,views.real),basis=views.real?" · 今天购买力":"",unit=views.currency+basis,labels=Array.from({length:parameters.years+1},(_,i)=>i);
 const flow=(route,key,y)=>y?route.months.slice((y-1)*12,y*12).reduce((s,m)=>s+scale(m[key]??0,m.year),0)/12:0;
 const all=(key,div=1)=>results.map(r=>series(r.id,r.color,r.annual.map(a=>scale(a[key]??0,a.year,div))));
 const annual=key=>results.map(r=>series(r.id,r.color,labels.map(y=>flow(r,key,y))));
 const balance=all("debt",10000),interest=all("cumInterest",10000),dca=annual("dca"),cum=all("cumDca",10000),route=results[0];
 const principal=["principal","interest"].map((key,i)=>series(i?"利息":"本金",palette[i],labels.map(y=>flow(route,key,y)*12/10000)));
 const sources=[["税后到手","net"],["父母资助","gift"],["收到租金","rent"],["房贷还款","mortgage",-1],["住房及生活费","life",-1],["其他住房与一次性费用","special",-1],["股票股息","dividendCash"],["Super 养老金派发","superPension"]].map(([name,key,sign=1],i)=>series(name,[...palette,"#0b7285","#b05b25"][i],results.map(r=>sign*(flow(r,key,year)+(key==="life"?flow(r,"propertyCost",year)+flow(r,"ownRent",year):key==="special"?flow(r,"purchaseEquity",year):0)))));
 updateContent(target, analyticPlot("月均股票净投入",unit+"/月",dca,labels,year)+analyticPlot("月均现金来源与支出",unit+"/月（不含资产出售回款）",sources,results.map(r=>r.id),0,"stack")+analyticPlot("剩余房贷", "万 "+unit,balance,labels,year)+analyticPlot("A · 每年偿还本金与利息","万 "+unit,principal,labels,year,"stack")+analyticPlot("累计房贷利息","万 "+unit,interest,labels,year)+analyticPlot("累计股票净投入","万 "+unit,cum,labels,year)+analyticPlot("A · 累计还本与付息","万 "+unit,[series("本金",palette[0],all("cumPrincipal",10000)[0].values),series("利息",palette[1],interest[0].values)],labels,year)+analyticPlot("期末未融资缺口","万 "+unit,all("short",10000),labels,year));
 target.querySelectorAll(".analytic-card")[1].querySelector(".analytics-legend").remove();
 target.querySelectorAll(".analytic-card")[1].insertAdjacentHTML("beforeend",'<div class="analytics-legend">'+sources.map(s=>'<span><i style="background:'+s.color+'"></i>'+s.name+'</span>').join("")+'</div>');
}
export function renderAssetAnalytics(target,route,parameters,views){
 if(!target)return;const scale=moneyScale(parameters,views.currency,views.real),unit="万 "+views.currency+(views.real?" · 今天购买力":""),labels=route.annual.map(a=>a.year),i=views.snapshotYear??parameters.years,row=route.annual[i];
 const make=(name,key,color)=>series(name,color,route.annual.map(a=>scale(a[key]??0,a.year,10000)));
 const assets=[["IBKR / 股票","stock",0],["KiwiSaver","ks",1],["AU Super","au",3],["当地房产","home",4],["中国资产","china",5],["购房预留现金","housingCash",6]].filter(([,key])=>key!=="housingCash"||route.annual.some(a=>a.housingCash>0)).map(([name,key,j])=>make(name,key,palette[j]??"#0b7285"));
 const value=key=>scale(row[key]??0,i,10000);
 // Cumulative flows use the same per-month purchasing-power convention as the tax comparison.
 const cumulative=(name,color,amount)=>{
   let total=0;const values=[0];
   route.months.forEach((m,j)=>{total+=scale(amount(m),m.year,10000);if((j+1)%12===0)values.push(total);});
   return series(name,color,values);
 };

 updateContent(target, allocation(assets,i,unit,value("total"),value("debt"),value("short"))+analyticPlot("年度正资产构成",unit,assets,labels,i,"area")+analyticPlot("净资产与可动用金融资产",unit,[make("净资产","total",palette[0]),make("可动用金融资产","liquid",palette[1])],labels,i)+analyticPlot("累计投资税及税后 Super 供款",unit,[cumulative("投资税",palette[4],m=>(m.ibkrTax??0)+(m.nzPensionTax??0)+(m.superTax??0)+(m.div296??0)),cumulative("税后供款",palette[1],m=>m.ncc??0)],labels,i).replace("</article>",route.au?'<p class="muted" data-ncc-note>税后供款（NCC）并非全部 Super 供款。上一财年末 Super 总余额达到适用门槛（2026–27 财年为 A$210 万），或当年可用 NCC 额度用完时，税后供款暂停；剩余可投资资金进入 IBKR。雇主及符合额度的税前供款仍可继续。未来按已公布税表，未知年份沿用最近一期。</p></article>':"</article>"));
}

const cashItems = [
  ["税前现金工资", "gross"],
  ["税后到手（扣本人退休金）", "net"],
  ["父母资助", "gift"],
  ["自住期间收到的租金", "rent"],
  ["股票股息（用于退休开支）", "dividendCash"],
  ["Super 养老金派发", "superPension"],
  ["房贷总还款", "mortgage", -1],
  ["其中：利息", "interest", -1],
  ["持房成本", "propertyCost", -1],
  ["自己租房支出", "ownRent", -1],
  ["生活费", "life", -1],
  ["购房首付或全款（资产划转）", "purchaseEquity", -1],
  ["搬家、过户及印花税", "special", -1],
  ["收支结余（缺口优先回补）", "surplus"],
  ["股票月均净投入（负数＝提款）", "dca"],
  ["IBKR 月均必要提款", "withdrawal", -1],
  ["IBKR 投资税", "ibkrTax", -1],
  ["NZ 退休金投资税", "nzPensionTax", -1],
  ["AU Super 投资税", "superTax", -1],
  ["AU Division 296 估算", "div296", -1],
  ["AU 税后 Super 供款", "ncc"],
  ["澳洲额外税前供款", "sacrifice"],
  ["澳洲 Super 供款税（含雇主份额）", "fundTax"],
  ["澳洲 Division 293（含雇主份额）", "division293"],
  ["额外供款节省的工资税费", "wageTaxSaved"],
  ["额外供款净节税（已反映在工资及 Super）", "netTaxSaved"],
  ["另：退休金月均净供款", "superIn"],
];

export function renderCash(elements, results, year, years, parameters, {currency,real}) {
  const discount=moneyScale(parameters,currency,real);
  const basis=real?" · 今天购买力":"";
  const monthly = results.map(({ months }) =>
    months.slice((year - 1) * 12, year * 12),
  );
  const routeIds = results.map(({ id }) => id);
  updateContent(elements.cashflow, year === 0
    ? '<p class="muted">第 0 年为模拟起点，尚无月度现金流。</p>'
    : table(
    ["月均 · "+currency+basis, ...routeIds],
    cashItems.map(([label, key, sign = 1]) => [
      label,
      ...monthly.map((rows) => {
        const value = format(
          (sign * rows.reduce((total, row,i) => total + discount(row[key]??0,year-1+(i+1)/12), 0)) / 12 || 0,
        );
        return key === "dca" ? { value } : value;
      }),
    ]),
  ));
  const mortgageItems = [
    [
      "奥克兰房贷清偿",
      ({ cleared, sale }) => {
        if (cleared !== null) return `${format(cleared, 1)} 年`;
        return sale ? "卖房时清偿" : `超过 ${years} 年`;
      },
    ],
    ["出售时房价", ({ sale }) => (sale ? format(discount(sale.home,sale.month/12)) : "—")],
    ["出售时剩余贷款", ({ sale }) => (sale ? format(discount(sale.debt,sale.month/12)) : "—")],
    ["卖房净套现", ({ sale }) => (sale ? format(discount(sale.proceeds,sale.month/12)) : "—")],
    ["墨尔本购入月份（从起点起）", ({ purchase }) => purchase ? String(purchase.month) : "—"],
    ["公寓成交价", ({ purchase }) => purchase ? format(discount(purchase.price,purchase.month/12)) : "—"],
    ["购房印花税", ({ purchase }) => purchase ? format(discount(purchase.duty,purchase.month/12)) : "—"],
    ["澳洲房贷还清", ({ purchase }) => !purchase?.loan ? "—" : purchase.cleared == null ? "模拟期内未还清" : `${format(purchase.cleared - purchase.month / 12, 1)} 年（购入后）`],
    ["澳洲初始贷款", ({ purchase }) => purchase ? format(discount(purchase.loan,purchase.month/12)) : "—"],
    ["累计利息（模拟期内）", ({ annual }) => format(discount(annual[years].cumInterest,years))],
    ["期末房贷余额", ({ annual }) => format(discount(annual[years].debt,years))],
  ];
  cashAnalytics(elements.cashVisuals,results,year,parameters,{currency,real});
  updateContent(elements.mortgage, table(
    ["金额 · "+currency+basis, ...routeIds],
    mortgageItems.map(([label, value]) => [label, ...results.map(value)]),
  ));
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
    "superIn",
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
  const svg='<svg viewBox="0 0 480 '+(rows.length*31+12)+'" fill="var(--muted)" font-size="11"><path d="M260 0 V'+rows.length*31+'" stroke="var(--line)"/>'+rows.map((r,i)=>'<text x="4" y="'+(i*31+19)+'">'+r.name+'</text><rect x="'+Math.min(x(r.start),x(r.end))+'" y="'+(i*31+5)+'" width="'+Math.abs(x(r.end)-x(r.start))+'" height="17" fill="'+(i===rows.length-1?'#3e8de5':r.value<0?'#d97587':'#19a889')+'"><title>'+format(r.value,1)+'</title></rect><text x="476" y="'+(i*31+19)+'" text-anchor="end">'+format(r.value,1)+'</text>').join("")+'</svg>';
  return frame("A/B 净资产差额瀑布图",unit,scrubPlot("A/B 差额归因瀑布图",unit,svg,
    rows.map((r,i)=>[i*31+13.5,r.name,[["差额",r.value],["累积",r.end]]]),{axis:"y",start:0,end:480}));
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
  return {id:route.id,color:route.color,totals,investment};
 });
}
export function taxComparisonMarkup(results,parameters,options,{workYears=null}={}){
 const data=taxComparisonData(results,parameters,options),year=options.snapshotYear;
 const unit="万 "+options.currency+(options.real?" · 今天购买力":"");
 const sets=taxCategories.map(([name],i)=>series(name,[...palette,"#64748b"][i],data.map(r=>r.totals[i])));
 const lines=data.map(r=>series(r.id,r.color,r.investment));
 const labels=results[0].annual.map(a=>a.year);
 let ratioMarkup="";
 if(workYears===null){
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
 const breakdown=analyticPlot("各路径累计税费",unit,sets,data.map(r=>r.id),0,"stack",null,true)
  .replace(/<div class="analytics-legend">[\s\S]*?<\/div>/,'<div class="analytics-legend">'+sets.map(s=>'<span><i style="background:'+s.color+'"></i>'+s.name+'</span>').join("")+'</div>');
 const trend=analyticPlot("累计投资税走势",unit,lines,labels.map(year=>year+"年"),year,"line",null,true);
 const fi=workYears!==null;
 return '<section class="tax-analysis" aria-label="税务负担对比"><h3>'+(fi?'财务自由 · ':'')+'税费对比 · 第 '+year+' 年</h3>'
  +(fi?'<p class="muted">第 0 年为现在，第 '+workYears+' 年末辞职。从现在累计至所选对比年份，默认截至本页退休模拟期末；包含工作和退休期间实际扣税，超过本页期限则以期末为准。</p>':'')
  +'<p class="muted">按实际模拟扣税月份累计；股票投资税包含 FIF 或 CGT 与股息税。不含未单列的 ESCT、印花税及未实现利得潜在税款。</p>'
  +'<div class="analytics-grid tax-charts">'+trend+breakdown+'</div>'+ratioMarkup+'</section>';
}
