import {routeDefs,simulate} from "./model.mjs";
import {updateContent,moneyScale,analyticPlot,scrubPlot} from "./view.mjs";
import {amountScale,plotColors,signedColor} from "./chart-colors.mjs";
export const factors=[
 ["return","股票收益率",2,-95,100,"%"],
 ["housegrowth","新西兰房价增长",1,-30,30,"%"],
 ["auuplift","澳洲薪资提升",10,-90,300,"%"],
 ["rate","房贷利率",1,0,30,"%"],
 ["gap","赴澳待业",6,0,1200,"个月"]
];
export function levels(base,step,min,max){
 return [...new Set([-2,-1,0,1,2].map(n=>Math.min(max,Math.max(min,n===0?base:Math.round((base+n*step)*1e8)/1e8))))].sort((a,b)=>a-b);
}
export function scenario(p,patch,follow){
 return {...p,...patch,...(follow&&Object.hasOwn(patch,"return")?{pensionReturn:patch.return}:{})};
}
export function leaders(values){
 const high=Math.max(...values);return values.map((v,i)=>high-v<=.005?routeDefs[i].id:null).filter(Boolean).join("/");
}
export function analyze(p,follow,run=simulate){
 const cache=new Map();
 const get=(patch,i)=>{
  const q=scenario(p,patch,follow),key=JSON.stringify([i,...factors.map(([k])=>q[k]),q.pensionReturn]);
  if(!cache.has(key))cache.set(key,run(q,routeDefs[i]).annual.map(a=>a.total));
  return cache.get(key);
 };
 const sweeps=factors.map(([key,label,step,min,max,unit])=>({
  key,label,unit,base:p[key],rows:levels(p[key],step,min,max).map(value=>({value,totals:routeDefs.map((_,i)=>get({[key]:value},i))}))
 }));
 const returns=sweeps[0].rows.map(r=>r.value),housing=sweeps[1].rows.map(r=>r.value);
 const matrix=returns.map(r=>housing.map(h=>{
  const a=get({return:r,housegrowth:h},0),b=get({return:r,housegrowth:h},1);
  return b.map((v,i)=>v-a[i]);
 }));
 const uplift=sweeps[2].rows.map(r=>r.value),gaps=sweeps[4].rows.map(r=>r.value),auMatrix=gaps.map(g=>uplift.map(u=>[2,3].map(i=>{const a=get({},0);return get({auuplift:u,gap:g},i).map((v,y)=>v-a[y]);})));return {sweeps,returns,housing,matrix,uplift,gaps,auMatrix};
}
export function sensitivityAt(analysis,year){
 return {...analysis,sweeps:analysis.sweeps.map(s=>({...s,rows:s.rows.map(r=>({value:r.value,totals:r.totals.map(t=>t[year]),winner:leaders(r.totals.map(t=>t[year]))}))})),matrix:analysis.matrix.map(row=>row.map(cell=>cell[year])),auMatrix:analysis.auMatrix.map(row=>row.map(cell=>cell.map(v=>v[year])))};
}
export function impactRanges(data,reference=1){return data.sweeps.map(s=>{const base=s.rows.find(r=>r.value===s.base),diff=r=>r.totals[reference]-r.totals[0],baseline=diff(base),delta=s.rows.map(r=>diff(r)-baseline);return {label:s.label,low:Math.min(...delta),high:Math.max(...delta)};}).sort((a,b)=>(b.high-b.low)-(a.high-a.low));}
function tornado(data,scale,unit,reference){
 const ranges=impactRanges(data,reference),extent=Math.max(1,...ranges.flatMap(r=>[Math.abs(scale(r.low)),Math.abs(scale(r.high))]));
 const x=v=>270+145*scale(v)/extent,name="龙卷风图 · "+routeDefs[reference].id+"−A";
 const color=signedColor;
 const svg='<svg viewBox="0 0 480 180" font-size="11" fill="var(--muted)"><path d="M270 0 V175" stroke="var(--line)"/>'+ranges.map((r,i)=>'<text x="4" y="'+(i*34+21)+'">'+r.label+'</text><rect x="'+x(r.low)+'" y="'+(i*34+5)+'" width="'+(270-x(r.low))+'" height="20" fill="'+color(r.low)+'"><title>'+scale(r.low).toFixed(1)+'</title></rect><rect x="270" y="'+(i*34+5)+'" width="'+(x(r.high)-270)+'" height="20" fill="'+color(r.high)+'"><title>'+scale(r.high).toFixed(1)+'</title></rect><text x="475" y="'+(i*34+21)+'" text-anchor="end">'+(scale(r.high-r.low)).toFixed(1)+'</text>').join("")+'</svg>';
 const points=ranges.map((r,i)=>[i*34+15,r.label,[["下限",scale(r.low)],["上限",scale(r.high)],["区间宽度",scale(r.high-r.low)]]]);
 return '<article class="analytic-card"><h3>'+name+' 差额变化</h3><small>'+unit+' · 相对于基准的变动，范围为所有离散测试点</small>'
  +scrubPlot(name,unit,svg,points,{axis:"y",start:0,end:480,colors:ranges.map(r=>[color(r.low),color(r.high)])})+'<small>右侧数值：完整波动区间宽度</small></article>';
}

export function drawSensitivity(target,analysis,p,views,year){
 const expanded=[...(target.querySelectorAll?.(".sensitivity-factor")??[])].map(detail=>detail.open);
 const data=sensitivityAt(analysis,year),scale=moneyScale(p,views.currency,views.real),fmt=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1});
 const value=v=>fmt.format(scale(v,year,10000)),signed=v=>(v>0?"+":"")+value(v),num=(v,u)=>fmt.format(v)+u;
 const rank=data.sweeps.map(s=>({...s,changes:s.rows.map(r=>r.totals[1]-r.totals[0]),winners:[...new Set(s.rows.map(r=>r.winner))]}));
 const unit="万 "+views.currency+(views.real?" · 今天购买力":""),sc=v=>scale(v,year,10000);
 const heat=(title,xs,ys,values,xUnit,yUnit,xBase,yBase)=>{const color=amountScale(values.flat());return '<h3>'+title+'</h3><div class="table-scroll"><table><thead><tr><th>↓ / →</th>'+xs.map(x=>'<th>'+num(x,xUnit)+'</th>').join("")+'</tr></thead><tbody>'+values.map((row,i)=>'<tr><th>'+num(ys[i],yUnit)+'</th>'+row.map((v,j)=>'<td class="heat-cell" style="--heat:'+color(v)+'" '+(xs[j]===xBase&&ys[i]===yBase?'data-baseline="true"':"")+' >'+signed(v)+'</td>').join("")+'</tr>').join("")+'</tbody></table></div>';};
 const charts='<div class="analytics-grid stress-charts">'+data.sweeps.map(s=>{
  const sets=routeDefs.map((r,i)=>({name:r.id,values:s.rows.map(row=>sc(row.totals[i]))}));
  const colors=plotColors(sets);
  const plot=analyticPlot(s.label+" · 四路线净资产",unit,sets,s.rows.map(r=>num(r.value,s.unit)),s.rows.findIndex(r=>r.value===s.base),"line",{positions:s.rows.map(r=>r.value),colors,selectedRoute:views.detailRoute??0});
  const winners=s.rows.map((r,i)=>'<span style="border-color:'+colors[i][r.totals.indexOf(Math.max(...r.totals))]+'">'+num(r.value,s.unit)+'<b>'+r.winner+'</b></span>').join("");
  return plot.replace("</article>",'<div class="winner-strip" aria-label="离散测试点领先路线">'+winners+'</div></article>');
 }).join("")+[1,2,3].map(i=>tornado(data,sc,unit,i)).join("")+'</div>';
 updateContent(target, '<p class="muted">第 '+year+' 年 · 万 '+views.currency+(views.real?' · 今天购买力':' · 名义金额')+'。独立改变单项；联合矩阵同时改变两项。路线颜色固定；矩阵采用绿正红负、深浅表示差额大小，数值为相对 A 的净资产差额。</p>'+charts+heat("股票 × 房价 · B−A",data.housing,data.returns,data.matrix,"%","%",p.housegrowth,p.return)+[0,1].map(i=>heat("澳洲薪资提升 × 待业 · "+routeDefs[i+2].id+"−A",data.uplift,data.gaps,data.auMatrix.map(row=>row.map(c=>c[i])),"%","个月",p.auuplift,p.gap)).join("")+'<h3>单因素压力测试</h3><p class="muted">领先方案变化表示测试点发生排名反转；不保证区间内只有一个交点。</p>'+rank.map((s,i)=>{
 const spread=Math.max(...s.changes)-Math.min(...s.changes);
 return '<details class="data-disclosure sensitivity-factor"'+(expanded[i]?' open':'')+'><summary>'+s.label+' · 领先 '+s.winners.join(' → ')+' · B−A 变动范围 '+value(spread)+'</summary><div class="table-scroll"><table><thead><tr><th>假设</th><th>A</th><th>B</th><th>C</th><th>D</th><th>领先</th></tr></thead><tbody>'+s.rows.map(r=>'<tr '+(Math.abs(r.value-s.base)<1e-8?'data-baseline="true"':'')+'><th>'+num(r.value,s.unit)+'</th>'+r.totals.map(v=>'<td>'+value(v)+'</td>').join('')+'<td>'+r.winner+'</td></tr>').join('')+'</tbody></table></div></details>';
 }).join(''));
}
