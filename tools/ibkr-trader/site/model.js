export const benchmarkNames = {sp500:'S&P 500',nasdaq100:'Nasdaq 100',dax:'DAX',csi300:'CSI 300',hsi:'Hang Seng',nikkei225:'Nikkei 225',kospi:'KOSPI',asx200:'ASX 200',nzx50:'NZX 50'};
export function sortPositions(positions) {
  // Same NZD amount as displayed; unavailable values last. Do not mutate broker data.
  const value=p=>{
    const n=p.marked_value_nzd??p.value_nzd;
    return n==null||n===''||!Number.isFinite(Number(n))?-Infinity:Number(n);
  };
  return [...positions].sort((a,b)=>value(b)-value(a)||String(a.symbol).localeCompare(String(b.symbol))||String(a.conid).localeCompare(String(b.conid)));
}
export function netLiqPercent(position,nav) {
  const raw=position.marked_value_nzd??position.value_nzd;
  if(raw==null||raw===''||nav==null||nav==='')return null;
  const value=Number(raw),denominator=Number(nav);
  if(!Number.isFinite(value)||!Number.isFinite(denominator)||denominator<=0)return null;
  const percent=value/denominator*100;
  return Number.isFinite(percent)?percent:null;
}
export function finite(value) {
  if (value === null || value === undefined || value === '' || !Number.isFinite(Number(value))) throw new Error('数据无效');
  return Number(value);
}
export function range(points, days, now = new Date()) {
  if (!points.length || days === 'ALL') return points;
  const last = new Date(points.at(-1).date+'T00:00:00Z');
  // Previous year-end close is the correct opening NAV for YTD.
  const cutoff = days === 'YTD' ? Date.UTC(last.getUTCFullYear(),0,1)-86400000 : +last - finite(days)*86400000;
  return points.filter(p => +new Date(p.date+'T00:00:00Z') >= cutoff);
}
export function liveHistory(points,nav,date,confirmedThrough) {
  if(!points.length||nav==null||typeof date!=='string'||date<=points.at(-1).date||typeof confirmedThrough!=='string')return points;
  const gap=(Date.parse(date+'T00:00:00Z')-Date.parse(confirmedThrough+'T00:00:00Z'))/86400000;
  // At most a normal long weekend; old reports must not imply zero new flows.
  if(!Number.isFinite(gap)||gap<0||gap>4||confirmedThrough<points.at(-1).date)return points;
  if(!Number.isFinite(Number(nav))||Number(nav)<=0)return points;
  return [...points,{date,value:String(nav),deposits:points.at(-1).deposits,provisional:true}];
}
export function gain(points, inception=false) {
  if (points.length < 2) return null;
  const first = points[0], last = points.at(-1);
  const deposits = finite(last.deposits)-(inception?0:finite(first.deposits));
  const amount = finite(last.value)-(inception?0:finite(first.value))-deposits;
  const capital = (inception?0:finite(first.value))+deposits;
  return {amount,percent: capital>0 ? amount/capital*100 : null,deposits,start:first.date,end:last.date};
}
export function portfolioCurve(points,inception=false) {
  if (points.length < 2) return [];
  return points.map((p,i) => ({date:p.date,value:i===0 ? (inception&&finite(p.deposits)>0?(finite(p.value)-finite(p.deposits))/finite(p.deposits)*100:0) : gain(points.slice(0,i+1),inception).percent})).filter(p=>p.value!==null);
}
export function comparison(portfolio, benchmark) {
  const byDate = new Map(benchmark.map(p=>[p.date,finite(p.value)]));
  const common = portfolio.filter(p=>byDate.has(p.date));
  if (common.length<2) return [];
  const base = byDate.get(common[0].date);
  if (base<=0) throw new Error('指数基准无效');
  const curve = portfolioCurve(common);
  const result=curve.map(p=>({...p,benchmark:(byDate.get(p.date)/base-1)*100}));
  const last=portfolio.at(-1);
  if(last?.provisional&&last.date>common.at(-1).date){
    const current=gain([...common,last]);
    if(current?.percent!==null&&current?.percent!==undefined)result.push({date:last.date,value:current.percent,provisional:true});
  }
  return result;
}
export function indexCurve(points) {
  if(points.length<2)return [];
  const base=finite(points[0].value);if(base<=0)return [];
  return points.map(p=>({date:p.date,value:(finite(p.value)/base-1)*100}));
}
// Report the chart's actual common confirmed interval, not its provisional
// trailing NAV or an unmatched benchmark observation.
export function benchmarkSummary(curve,indexOnly=false,provisionalDate=null) {
  const matched=indexOnly?curve:curve.filter(p=>p.date!==provisionalDate&&p.benchmark!==undefined);
  if(matched.length<2)return null;
  const first=matched[0],last=matched.at(-1);
  return {start:first.date,end:last.date,benchmark:indexOnly?last.value:last.benchmark,portfolio:indexOnly?null:last.value};
}
export function nearest(points, fraction) {
  if (!points.length) return null;
  return points[Math.round(Math.max(0,Math.min(1,finite(fraction)))*(points.length-1))];
}
export function path(points, field, width=900, height=300, bounds=null, domainCount=points.length) {
  if (!points.length) return '';
  const values=points.map(p=>finite(p[field]));
  const lo=bounds?.[0] ?? Math.min(0,...values), hi=bounds?.[1] ?? Math.max(0,...values);
  const span=hi-lo||1;
  return points.map((p,i)=>`${i?'L':'M'}${(20+i*(width-40)/Math.max(1,domainCount-1)).toFixed(2)},${(20+(hi-finite(p[field]))*(height-40)/span).toFixed(2)}`).join(' ');
}

/** Statement-close P&L, using verified cumulative external cash flows only.
 * Missing dates remain unknown; a multi-day interval is not a daily observation.
 * Return uses the same simple cash-adjusted denominator as the Portfolio report.
 */
export function calendarPeriods(points,includeIntraday=false) {
  const result=[];
  for(let i=1;i<points.length;i++){
    const a=points[i-1],b=points[i];
    if(a.provisional||(b.provisional&&!includeIntraday))continue;
    const days=(Date.parse(b.date+'T00:00:00Z')-Date.parse(a.date+'T00:00:00Z'))/86400000;
    if(!Number.isInteger(days)||days<1)continue;
    const starting=finite(a.value),ending=finite(b.value),flow=finite(b.deposits)-finite(a.deposits);
    const amount=ending-starting-flow,capital=starting+flow;
    result.push({date:b.date,start:a.date,days,starting,ending,flow,amount,percent:capital>0?amount/capital*100:null,...(b.provisional?{provisional:true}:{})});
  }
  return result;
}
export function calendarTotal(periods) {
  if(!periods.length)return null;
  const first=periods[0],last=periods.at(-1);
  const amount=periods.reduce((n,p)=>n+p.amount,0),flow=periods.reduce((n,p)=>n+p.flow,0),capital=first.starting+flow;
  return {amount,flow,percent:capital>0?amount/capital*100:null,start:first.start,end:last.date,starting:first.starting,ending:last.ending,count:periods.length,...(periods.some(p=>p.provisional)?{provisional:true}:{})};
}
export function calendarMonth(year,month) {
  const first=new Date(Date.UTC(year,month-1,1)),length=new Date(Date.UTC(year,month,0)).getUTCDate();
  return [...Array(first.getUTCDay()).fill(null),...Array.from({length},(_,i)=>new Date(Date.UTC(year,month-1,i+1)).toISOString().slice(0,10))];
}

/** Only attribute intervals wholly within a month/year (previous calendar
 * day's closing NAV is a valid opening boundary). Never allocate an
 * unobserved cross-boundary gain to the later period. */
export function calendarSelection(periods,prefix){
  const start=prefix.length===4?prefix+'-01-01':prefix+'-01';
  const boundary=new Date(Date.parse(start+'T00:00:00Z')-86400000).toISOString().slice(0,10);
  const selected=periods.filter(p=>p.date.startsWith(prefix));
  const included=selected.filter(p=>p.start>=boundary);
  return {included,excluded:selected.length-included.length,total:calendarTotal(included)};
}

/** Aggregate broker-supplied daily security MTM in base NZD, never NAV
 * differences. Security IDs prevent collisions between same-ticker listings. */
export function rankPnl(days,period='ALL'){
  const byId=new Map(),covered=new Set(),ranges=[];
  // Broker totals cover whole inclusive statement intervals. Never split
  // a multi-day amount across dates or add overlapping intervals.
  const eligible=days.filter(d=>period==='ALL'||(d.date.startsWith(period)&&(d.start||d.date).startsWith(period)));
  // Choose latest ending interval, preferring longer coverage at equal end.
  // Preserve any earlier nonoverlapping statements; report gaps explicitly.
  eligible.sort((a,b)=>b.date.localeCompare(a.date)||(a.start||a.date).localeCompare(b.start||b.date));
  for(const day of eligible){
    const start=day.start||day.date;
    if(ranges.length&&day.date>=ranges.at(-1).start)continue;
    ranges.push({start,end:day.date});covered.add(day.date);
    for(const row of day.rows){
      const amount=finite(row.amount),old=byId.get(row.conid);
      byId.set(row.conid,{conid:row.conid,symbol:row.symbol,amount:(old?.amount||0)+amount});
    }
  }
  const rows=[...byId.values()].map(r=>({...r,amount:Math.round(r.amount*100)/100}));
  const tie=(a,b)=>a.symbol.localeCompare(b.symbol)||a.conid.localeCompare(b.conid);
  const gains=rows.filter(r=>r.amount>0).sort((a,b)=>b.amount-a.amount||tie(a,b));
  const losses=rows.filter(r=>r.amount<0).sort((a,b)=>a.amount-b.amount||tie(a,b));
  return {gains,losses,flat:rows.length-gains.length-losses.length,days:[...covered].sort(),ranges:ranges.reverse(),profit:gains.reduce((a,r)=>a+r.amount,0),loss:losses.reduce((a,r)=>a+r.amount,0)};
}

export function rankOpenPositions(holdings){
  const rows=[];
  for(const p of holdings){
    if(p.unrealized_pnl_nzd==null)continue;
    try{rows.push({conid:String(p.conid),symbol:p.symbol,amount:finite(p.unrealized_pnl_nzd)});}catch{/* unavailable value is not zero */}
  }
  return {...rankPnl(rows.length?[{date:'current',rows}]:[]),available:rows.length,missing:holdings.length-rows.length};
}

// Never mix the broker's instrument-reset live day with settled MTM intervals.
export function rankDailyPositions(holdings){
  const eligible=holdings.filter(p=>p.daily_pnl_nzd!=null&&p.daily_pnl_timestamp!=null&&Number.isFinite(Number(p.daily_pnl_timestamp))&&Number(p.daily_pnl_timestamp)>0);
  const result=rankOpenPositions(eligible.map(p=>({...p,unrealized_pnl_nzd:p.daily_pnl_nzd})));
  return {...result,missing:holdings.length-result.available,timestamp:eligible.length?Math.max(...eligible.map(p=>Number(p.daily_pnl_timestamp))):null};
}
