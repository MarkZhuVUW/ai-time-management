import {routeDefs,simulateRetirement} from "./model.mjs";
import {moneyScale,updateContent} from "./view.mjs";

const horizon=50, tolerance=.005;
const grid=(min,max,current)=>[...new Set([...Array.from({length:9},(_,i)=>min+(max-min)*i/8),current])].filter(Number.isFinite).sort((a,b)=>a-b);
const sign=v=>Math.abs(v)<=tolerance?0:Math.sign(v);
const pause=()=>new Promise(r=>setTimeout(r,0));

// Sample the full range, then refine every detected sign change independently.
// A coarse grid may miss a tangential or multiple crossing inside one interval.
export async function crossings(points,compare,{signal,yieldControl=pause}={}){
 const evaluate=async x=>{signal?.throwIfAborted();const value=compare(x);if(!Number.isFinite(value))throw new RangeError("nonfinite parity result");await yieldControl();return {x,value,sign:sign(value)};};
 const samples=[];for(const x of points)samples.push(await evaluate(x));
 const roots=[];
 for(let i=0;i<samples.length;i++){
  const a=samples[i],b=samples[i+1];
  if(!a.sign&&(i===0||samples[i-1].sign))roots.push(a.x);
  if(!b||a.sign*b.sign!==-1)continue;
  let lo=a.x,hi=b.x;
  for(let j=0;j<14;j++){const m=await evaluate((lo+hi)/2);if(m.sign===0){lo=hi=m.x;break;}if(m.sign===a.sign)lo=m.x;else hi=m.x;}
  roots.push((lo+hi)/2);
 }
 return {roots,bounds:[points[0],points.at(-1)],ties:samples.every(a=>!a.sign)};
}

export async function decisionReport(p,{signal,yieldControl=pause,run=simulateRetirement,pensionFollowsStocks=false}={}){
 const work=p.fiWorkYears??10,retirement=p.fiYears??30;
 const project=(q,i)=>run({...q,fiRoute:i,fiWorkYears:work,fiYears:Math.max(retirement,horizon-work,1)});
 const end=r=>r.fullAnnual[horizon].total;
 const base=routeDefs.map((_,i)=>project(p,i));
 const rows=base.map((r,i)=>{
  const months=r.months.slice(0,retirement*12),at=r.annual[0],gap=Math.max(at.short??0,0,...months.map(x=>x.short));
  const first=(at.short??0)>.005?0:months.findIndex(x=>x.short>.005),peakIndex=months.findIndex(x=>x.short===gap);
  return {id:routeDefs[i].id,liquid:at.liquid,gap,first,initialGap:(at.short??0)>.005,gapYear:peakIndex<0?work:work+(peakIndex+1)/12,net:end(r),purchaseGap:r.purchaseFundingGap};
 });
 const sold=base[1].sale,gross=sold?.home,share=1-(p.salePct??0)/100;
 const gap=(q,a,b)=>end(project(q,a))-end(project(q,b));
 const specs=[
  ["奥克兰成交价 · B 对 A","price",sold&&gross>0&&sold.month<horizon*12&&share>0?grid(0,Math.max(3000000,gross*3),gross):null,
    x=>end(project({...p,saleFixed:(p.saleFixed??0)+(gross-x)*share},1))-end(base[0])],
  ["赴澳薪资提升 · C 对 B","pct",grid(-90,300,p.auuplift),x=>end(project({...p,auuplift:x},2))-end(base[1])],
  ["奥克兰房价回报 · B 对 A","pct",grid(-30,30,p.housegrowth),x=>gap({...p,housegrowth:x},1,0)],
  ["股票年回报 · B 对 A","pct",grid(Math.min(-10,p.return),Math.max(30,p.return),p.return),
    x=>gap({...p,return:x,...(pensionFollowsStocks?{pensionReturn:x}:{})},1,0)],
 ];
 const thresholds=[];
 for(const [label,kind,points,compare] of specs){
  signal?.throwIfAborted();
  thresholds.push({label,kind,...(points?await crossings(points,compare,{signal,yieldControl}):{roots:[],bounds:[],unavailable:true})});
 }
 return {horizon,work,retirement,rows,thresholds};
}
const fmt=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:1});
const table=(headers,rows)=>'<div class="table-scroll"><table><thead><tr>'+headers.map(x=>'<th scope="col">'+x+'</th>').join("")+'</tr></thead><tbody>'+rows.map(([label,...cells])=>'<tr><th scope="row">'+label+'</th>'+cells.map(v=>'<td>'+v+'</td>').join("")+'</tr>').join("")+'</tbody></table></div>';
export function decisionMarkup(report,p,views){
 const scale=moneyScale(p,views.currency,views.real),unit="万 "+views.currency,amount=(v,y)=>fmt.format(scale(v,y,10000));
 const rows=report.rows.map(r=>[r.id+(r.purchaseGap>0?"*":""),amount(r.liquid,report.work),r.initialGap?"辞职时已存在":r.first<0?"未出现":"第"+(Math.floor(r.first/12)+1)+"年"+(r.first%12+1)+"月",amount(r.gap,r.gapYear),amount(r.net,report.horizon)]);
 const thresholds=report.thresholds.map(t=>{
  const value=x=>t.kind==="price"?amount(x,(p.sellNZ??0)/12)+" "+unit:fmt.format(x)+"%";
  return [t.label,t.unavailable?"未在期内卖房":t.ties?"采样值均打平":t.roots.length?t.roots.map(value).join(" / "):"未找到交点",t.bounds.length?t.bounds.map(value).join("–"):"—"];
 });
 return '<p class="muted">沿用当前统一辞职年份和退休预算，不自动寻找辞职时间。首次及峰值缺口仅检查所设退休 '+report.retirement+' 年；第50年净资产从今天起算（超出退休期限则沿用预算延伸）。净资产含房产及锁定退休金，按模型已计税费，不预扣一次性变现税。'+(views.real?"缺口峰值按发生时点折算。":"")+'</p>'+'<p class="muted">金额：'+unit+'；* 表示购房资金不足，仍租住。</p>'+table(["路线","辞职可动用","首次缺口","峰值缺口","第50年净资产"],rows)+table(["条件（其他不变）","第50年打平阈值","搜索范围"],thresholds)+'<p class="muted">成交价仅改变卖房回款，不改变 A 持房估值。对有限采样范围内的符号变化估算交叉点；税费等跳变时只表示领先切换，不保证恰好相等。未找到不代表区间外或采样间不存在交点。</p>';
}
export function mountDecision(target){
 target.innerHTML='<details><summary><strong>路线决策与盈亏平衡点</strong></summary><button type="button" disabled>计算当前计划</button><p role="status" class="muted"></p><div data-decision-results></div></details>';
 const button=target.querySelector("button"),note=target.querySelector("[role=status]"),output=target.querySelector("[data-decision-results]");
 let p=null,views=null,key=null,report=null,controller=null;
 const draw=()=>{if(report)updateContent(output,decisionMarkup(report,p,views));};
 button.addEventListener("click",async()=>{
  if(!p)return;controller?.abort();const own=new AbortController();controller=own;
  button.disabled=true;report=null;output.replaceChildren();note.textContent="正在计算…";
  try{const r=await decisionReport(p,{signal:own.signal,pensionFollowsStocks:views.pensionFollowsStocks});if(controller!==own)return;report=r;draw();note.textContent="已计算当前方案。";}
  catch(error){if(controller===own)note.textContent="计算未完成，请检查参数后重试。";}
  finally{if(controller===own){controller=null;button.disabled=!p;}}
 });
 return {update(parameters,display){
  const next=parameters?JSON.stringify([parameters,display.pensionFollowsStocks]):null;
  p=parameters;views=display;
  if(next!==key){key=next;controller?.abort();controller=null;report=null;output.replaceChildren();button.disabled=!p;note.textContent=p?"点击计算；参数修改后需重新计算。":"请先填写模型参数。";}else draw();
 }};
}
