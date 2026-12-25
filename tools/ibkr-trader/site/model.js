export const benchmarkNames = {sp500:'S&P 500',nasdaq100:'Nasdaq 100',dax:'DAX',csi300:'CSI 300',hsi:'Hang Seng',nikkei225:'Nikkei 225',kospi:'KOSPI',asx200:'ASX 200',nzx50:'NZX 50'};
// Authoritative-source rule (owner): display the same figures IBKR
// displays. The IBKR portfolio value is verbatim; a locally marked
// estimate is only a fallback when IBKR's value is unavailable, and the
// two never alternate for the same figure.
export function positionValue(position) {
  for(const [raw,estimated] of [[position?.value_nzd,false],[position?.marked_value_nzd,true]]){
    if(raw!=null&&String(raw).trim()!==''&&Number.isFinite(Number(raw)))return {value:Number(raw),estimated};
  }
  return {value:null,estimated:false};
}
// Carry a missing broker value only across a brief gap for the same open
// lot. The caller owns one cache per login and clears it on account changes.
export function displayPositions(holdings,cache,now){
  const present=new Set();
  const rows=holdings.map(p=>{
    const key=String(p.conid),lot=JSON.stringify([p.symbol,p.currency,p.quantity,p.cost_basis_local]);
    present.add(key);
    const {value,estimated}=positionValue(p);
    if(value!==null&&!estimated){
      cache.set(key,{lot,value,at:now});
      return p;
    }
    const previous=cache.get(key);
    if(previous?.lot===lot&&now>=previous.at&&now-previous.at<=15000){
      return {...p,value_nzd:previous.value,lastReported:true};
    }
    cache.delete(key);
    return {...p,value_nzd:null,marked_value_nzd:value};
  });
  for(const key of cache.keys())if(!present.has(key))cache.delete(key);
  return sortPositions(rows);
}
export function sortPositions(positions) {
  // Same NZD amount as displayed; unavailable values last. Do not mutate broker data.
  const value=p=>positionValue(p).value??-Infinity;
  return [...positions].sort((a,b)=>value(b)-value(a)||String(a.symbol).localeCompare(String(b.symbol))||String(a.conid).localeCompare(String(b.conid)));
}
export function netLiqPercent(position,nav) {
  const {value}=positionValue(position);
  if(value===null||nav==null||nav==='')return null;
  const denominator=Number(nav);
  if(!Number.isFinite(value)||!Number.isFinite(denominator)||denominator<=0)return null;
  const percent=value/denominator*100;
  return Number.isFinite(percent)?percent:null;
}
export function finite(value) {
  if (value === null || value === undefined || value === '' || !Number.isFinite(Number(value))) throw new Error('数据无效');
  return Number(value);
}
const valuationClock = new Intl.DateTimeFormat('en-CA',{
  timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'
});
// One valuation per dashboard response. Use only timestamps of inputs to
// that valuation. A later cash callback or HTTP poll is not a newer mark.
export function accountValuation(account) {
  // IBKR NetLiquidation verbatim whenever present; the local estimate is
  // a marked fallback only, never alternating with the IBKR figure.
  const official=account?.nav_nzd;
  const hasOfficial=official!=null&&official!==''&&Number.isFinite(Number(official))&&Number(official)>0;
  const estimate=account?.estimated_nav_nzd;
  const estimated=!hasOfficial&&Number.isFinite(Number(estimate))&&Number(estimate)>0;
  const nav=hasOfficial?official:estimated?estimate:official;
  const seconds=value=>{
    const n=Number(value);
    return n>0&&Number.isFinite(new Date(n*1000).getTime())?n:0;
  };
  const broker=seconds(account?.nav_timestamp);
  const quote=estimated?seconds(account.mark_timestamp??account.quote_timestamp):0;
  const stamp=Math.max(broker,quote)||seconds(account?.timestamp);
  if(!stamp)return {nav,estimated,date:'',time:''};
  const parts=Object.fromEntries(valuationClock.formatToParts(stamp*1000).map(p=>[p.type,p.value]));
  return {nav,estimated,date:[parts.year,parts.month,parts.day].join('-'),
    time:[parts.hour,parts.minute,parts.second].join(':')};
}
export function range(points, days, now = new Date()) {
  if (!points.length || days === 'ALL') return points;
  const last = new Date(points.at(-1).date+'T00:00:00Z');
  if(days==='YTD'){
    // Previous year-end close is the correct opening NAV for YTD: keep
    // the last statement point before Jan 1 (usually Dec 29/30, not
    // exactly Dec 31) plus every point in the current year.
    const jan1=last.getUTCFullYear()+'-01-01';
    const opening=[...points].reverse().find(p=>p.date<jan1&&(Date.parse(jan1)-Date.parse(p.date))<=14*86400000);
    return points.filter(p=>p.date>=jan1||p===opening);
  }
  const cutoff = +last - finite(days)*86400000;
  return points.filter(p => +new Date(p.date+'T00:00:00Z') >= cutoff);
}
export function liveHistory(points,nav,date,confirmedThrough) {
  if(!points.length||nav==null||typeof date!=='string'||date<=points.at(-1).date||typeof confirmedThrough!=='string')return points;
  const gap=(Date.parse(date+'T00:00:00Z')-Date.parse(confirmedThrough+'T00:00:00Z'))/86400000;
  // At most a normal long weekend; old reports must not imply zero new flows.
  if(!Number.isFinite(gap)||gap<=0||gap>4||confirmedThrough<points.at(-1).date)return points;
  if(Date.parse(date)-Date.parse(points.at(-1).date)>4*86400000)return points;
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
/** IBKR PortfolioAnalyst TWR: geometrically linked daily factors
 * ending NAV / (opening NAV + net external cash flow). Verified against
 * IBKR's white-paper example (BMV 4,629,129.14, EMV 4,197,829.64,
 * CF -225,000 -> -4.68%). Inception: the first funded close is measured
 * against its own net deposits, so a flat unfunded lead-in adds nothing.
 * Multi-day statement gaps form one factor (flows inside the gap are
 * treated as opening flows, a labelled approximation). Invalid capital
 * restarts the chain instead of manufacturing a return. A provisional
 * intraday endpoint is included but flagged, with the confirmed-only
 * figure reported alongside so the two are never conflated. */
// Broker TWR values are percentage returns for explicit statement intervals.
// An official interval may replace multiple estimated links, but only when its
// opening boundary is in the same uninterrupted chain. Never stretch it over
// a different requested period or a provisional account snapshot.
function officialIndex(intervals){
  const index=new Map();
  if(!Array.isArray(intervals))return index;
  for(const row of intervals){
    if(!row||typeof row.start!=='string'||typeof row.date!=='string'||row.start>=row.date||row.percent==null||String(row.percent).trim()==='')continue;
    const percent=Number(row.percent);
    if(!Number.isFinite(percent)||percent< -100)continue;
    const values=index.get(row.date)||[];
    values.push({start:row.start,factor:1+percent/100});index.set(row.date,values);
  }
  for(const values of index.values())values.sort((a,b)=>a.start.localeCompare(b.start));
  return index;
}
function officialLink(index,anchors,point){
  if(point.provisional)return null;
  const candidates=(index.get(point.date)||[]).flatMap(interval=>{
    const anchor=anchors.get(interval.start);
    return anchor?[{growth:anchor.growth*interval.factor,source:anchor.source==null||anchor.source==='official'?'official':'mixed',approximate:anchor.approximate}]:[];
  });
  return candidates.find(c=>c.source==='official'&&Number.isFinite(c.growth))||candidates.find(c=>Number.isFinite(c.growth))||null;
}
const estimatedSource=source=>source==='official'||source==='mixed'?'mixed':'estimated';
function linkedReturns(points,inception,curve,officialIntervals){
  if(!points?.length)return null;
  let growth=1,started=null,restarted=false,intervals=0,confirmedGrowth=null,confirmedEnd=null,approximate=false,source=null,confirmedSource=null;
  const official=officialIndex(officialIntervals),anchors=new Map();
  if(inception)for(const rows of official.values())for(const row of rows)if(row.start<points[0].date)anchors.set(row.start,{growth:1,source:null,approximate:false});
  for(let i=0;i<points.length;i++){
    const p=points[i],prior=points[i-1],nav=finite(p.value);
    if(!inception&&started===null){
      if(nav>0){started=p.date;anchors.set(p.date,{growth,source,approximate});curve?.push({date:p.date,value:0});}
      continue;
    }
    const flow=finite(p.deposits)-(prior?finite(prior.deposits):0);
    const capital=(prior?finite(prior.value):0)+flow;
    if(capital===0&&nav===0){
      if(started===null){anchors.set(p.date,{growth,source,approximate});continue;}
    }else if(capital<=0||nav<0||!Number.isFinite(nav/capital)){
      growth=1;intervals=0;restarted=true;started=nav>0?p.date:null;
      confirmedGrowth=null;confirmedEnd=null;approximate=false;source=null;confirmedSource=null;anchors.clear();
      if(started){anchors.set(p.date,{growth,source,approximate});curve?.push({date:p.date,value:0,restarted:true});}
      continue;
    }else{
      if(started===null)started=p.date;
      const direct=officialLink(official,anchors,p);
      if(direct){({growth,source,approximate}=direct);}
      else{
        growth*=nav/capital;source=estimatedSource(source);
        if(prior&&flow!==0&&dayNumber(p.date)-dayNumber(prior.date)>1)approximate=true;
      }
    }
    intervals++;
    anchors.set(p.date,{growth,source,approximate});
    if(!p.provisional){confirmedGrowth=growth;confirmedEnd=p.date;confirmedSource=source;}
    curve?.push({date:p.date,value:(growth-1)*100,...(p.provisional?{provisional:true}:{})});
  }
  if(started===null||!intervals)return null;
  const last=points.at(-1);
  return {percent:(growth-1)*100,start:started,end:last.date,restarted,intervals,approximate,
    provisional:last.provisional===true,
    confirmedPercent:confirmedGrowth===null?null:(confirmedGrowth-1)*100,confirmedEnd,source:source||"estimated",confirmedSource};
}
export function twr(points,inception=false,officialIntervals=[]){
  return linkedReturns(points,inception,null,officialIntervals);
}
export function twrCurve(points,inception=false,officialIntervals=[]){
  const curve=[];
  linkedReturns(points,inception,curve,officialIntervals);
  return curve;
}
/** Monotonic snapshot gate: an older or duplicate response never
 * overwrites a newer applied snapshot. */
export function shouldApplySnapshot(appliedSeq,incomingSeq){
  return Number.isFinite(incomingSeq)&&incomingSeq>(appliedSeq??0);
}
export function portfolioCurve(points,inception=false) {
  if (points.length < 2) return [];
  // Cumulative flows are already stored on each point. Avoid copying every
  // prefix of a multi-year history for each incoming price tick.
  return points.map((p,i) => ({date:p.date,value:i===0 ? (inception&&finite(p.deposits)>0?(finite(p.value)-finite(p.deposits))/finite(p.deposits)*100:0) : gain([points[0],p],inception).percent})).filter(p=>p.value!==null);
}
// Use the latest observation at or before the valuation date. Never
// extrapolate beyond the source's coverage, or bridge a long data outage.
const dayNumber=date=>Date.parse(date+'T00:00:00Z')/86400000;
function observationAt(points,date) {
  let lo=0,hi=points.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(points[mid].date<=date)lo=mid+1;else hi=mid;}
  const p=points[lo-1];
  if(!p||date>points.at(-1).date||dayNumber(date)-dayNumber(p.asOf??p.date)>4)return null;
  const v=finite(p.value);if(v<=0)throw new Error('指数基准无效');
  return {...p,value:v};
}
const levelAt=(points,date)=>observationAt(points,date)?.value??null;

/** Convert published local levels to NZD with same-day or preceding ECB
 * reference rates. Carry only across short non-trading gaps, not stale tails. */
const convertedBenchmarks=new WeakMap();
// History responses replace their immutable series objects. Avoid recomputing
// all historical FX joins on every one-second portfolio price update.
export function benchmarkNzd(series) {
  if(convertedBenchmarks.has(series))return convertedBenchmarks.get(series);
  const result=convertBenchmarkNzd(series);
  convertedBenchmarks.set(series,result);return result;
}
function convertBenchmarkNzd(series) {
  if(series.method==='TOTAL_RETURN_NZD'||series.currency==='NZD')return series.points;
  const fx=series.fx_points||[],index=series.points;
  if(!fx.length||!index.length)return [];
  const dates=[...new Set([...index,...fx].map(p=>p.date))].sort();
  return dates.flatMap(date=>{
    const price=observationAt(index,date),rate=observationAt(fx,date);
    return price===null||rate===null?[]:[{date,value:price.value*rate.value,asOf:price.date<rate.date?price.date:rate.date}];
  });
}

/** Compare geometrically linked NZD time-weighted returns (IBKR's daily
 * account formula: ending NAV / (opening NAV + external cash flow)).
 * Anchor both series to the same funded closing observation. The index is
 * a market return, not a hypothetical account forced to mirror withdrawals.
 * Unfunded intervals have no portfolio return; invalid capital breaks the
 * chain rather than manufacturing a return or a leveraged index position. */
export function comparison(portfolio, benchmark, officialIntervals=[]) {
  let result=[],base=null,growth=1,restarted=false,source=null;
  const official=officialIndex(officialIntervals),anchors=new Map();
  for(let i=0;i<portfolio.length;i++){
    const p=portfolio[i],nav=finite(p.value);
    const price=p.provisional?null:levelAt(benchmark,p.date);
    if(base!==null){
      const prior=portfolio[i-1];
      const capital=finite(prior.value)+finite(p.deposits)-finite(prior.deposits);
      if(capital>0&&nav>=0){
        const direct=officialLink(official,anchors,p);
        if(direct){growth=direct.growth;source=direct.source;}
        else{growth*=nav/capital;source=estimatedSource(source);}
        if(!Number.isFinite(growth)){base=null;result=[];restarted=true;anchors.clear();source=null;}
        else {
          anchors.set(p.date,{growth,source,approximate:false});
          result.push({date:p.date,value:(growth-1)*100,twrSource:source,
            ...(price!==null?{benchmark:(price/base-1)*100}:{}),
            ...(p.provisional?{provisional:true}:{})});
          continue;
        }
      }else if(capital===0&&nav===0){
        anchors.set(p.date,{growth,source,approximate:false});
        result.push({date:p.date});
        continue;
      }else{
        base=null;result=[];restarted=true;anchors.clear();source=null;
      }
    }
    if(nav>0&&price!==null){
      base=price;growth=1;source=null;anchors.set(p.date,{growth,source,approximate:false});
      result.push({date:p.date,value:0,benchmark:0,...(restarted?{restarted:true}:{})});
    }
  }
  return result.filter(p=>p.benchmark!==undefined).length>=2?result:[];
}
export function indexCurve(points) {
  if(points.length<2)return [];
  const base=finite(points[0].value);if(base<=0)return [];
  return points.map(p=>({date:p.date,value:(finite(p.value)/base-1)*100}));
}
// Report the chart's actual common confirmed interval, not its provisional
// trailing NAV or an unmatched benchmark observation.
export function benchmarkSummary(curve,indexOnly=false,provisionalDate=null) {
  const matched=indexOnly?curve:curve.filter(p=>!p.provisional&&p.date!==provisionalDate&&p.benchmark!==undefined);
  if(matched.length<2)return null;
  const first=matched[0],last=matched.at(-1);
  return {start:first.date,end:last.date,benchmark:indexOnly?last.value:last.benchmark,portfolio:indexOnly?null:last.value,
    ...(!indexOnly&&last.twrSource?{portfolioSource:last.twrSource}:{}),...(first.restarted?{restarted:true}:{})};
}
// The portfolio headline follows its own latest plotted value, while the
// benchmark and confirmed comparison retain their actual common closing dates.
export function benchmarkHeadline(curve,matched) {
  const latest=curve.at(-1);
  if(latest&&Number.isFinite(latest.value)&&(!matched||latest.date>matched.end)){
    return {portfolio:latest.value,date:latest.date,provisional:latest.provisional===true,
      source:latest.twrSource||"estimated",extendsMatched:true};
  }
  if(!matched||matched.portfolio==null)return null;
  return {portfolio:matched.portfolio,date:matched.end,source:matched.portfolioSource||"estimated",
    provisional:false,extendsMatched:false};
}
export function nearest(points, fraction) {
  if (!points.length) return null;
  return points[Math.round(Math.max(0,Math.min(1,finite(fraction)))*(points.length-1))];
}
export function path(points, field, width=900, height=300, bounds=null, domainCount=points.length) {
  if (!points.length) return '';
  const values=points.filter(p=>p[field]!==undefined).map(p=>finite(p[field]));
  if(!values.length)return '';
  const lo=bounds?.[0] ?? Math.min(0,...values), hi=bounds?.[1] ?? Math.max(0,...values);
  const span=hi-lo||1;
  let previous=false;
  return points.flatMap((p,i)=>{
    if(p[field]===undefined){previous=false;return [];}
    const segment=previous&&!p.restarted?'L':'M';previous=true;
    return [`${segment}${(20+i*(width-40)/Math.max(1,domainCount-1)).toFixed(2)},${(20+(hi-finite(p[field]))*(height-40)/span).toFixed(2)}`];
  }).join(' ');
}

export function principalReturn(amount,principal){
  if(amount==null||principal==null)return null;
  try{const p=finite(principal),a=finite(amount);return p>0?a/p*100:null;}catch{return null;}
}

/** Statement-close P&L, using verified cumulative external cash flows only.
 * Missing dates remain unknown; a multi-day interval is not a daily observation.
 * Calendar return uses simple cash-adjusted capital. Portfolio TWR is linked separately.
 */
export function calendarPeriods(points,includeIntraday=false,openingDate=null,principalBased=false) {
  const result=[];
  // A verified zero opening NAV may not have a separate row. Include the
  // first statement's actual P&L only with an explicit inception boundary.
  const first=points[0];
  if(first&&!first.provisional&&openingDate&&openingDate<=first.date){
    const days=dayNumber(first.date)-dayNumber(openingDate)+1;
    if(Number.isInteger(days)&&days>0){
      const ending=finite(first.value),flow=finite(first.deposits),amount=ending-flow;
      result.push({date:first.date,start:openingDate,days,starting:0,ending,flow,amount,
        percent:flow>0?amount/flow*100:null,...(principalBased?{principal:flow}:{})});
    }
  }
  for(let i=1;i<points.length;i++){
    const a=points[i-1],b=points[i];
    if(a.provisional||(b.provisional&&!includeIntraday))continue;
    const days=(Date.parse(b.date+'T00:00:00Z')-Date.parse(a.date+'T00:00:00Z'))/86400000;
    if(!Number.isInteger(days)||days<1)continue;
    const starting=finite(a.value),ending=finite(b.value),flow=finite(b.deposits)-finite(a.deposits);
    const amount=ending-starting-flow,capital=starting+flow;
    result.push({date:b.date,start:a.date,days,starting,ending,flow,amount,percent:principalBased?principalReturn(amount,openingDate?b.deposits:null):capital>0?amount/capital*100:null,...(principalBased?{principal:openingDate?finite(b.deposits):null}:{}),...(b.provisional?{provisional:true}:{})});
  }
  return result;
}
export function calendarTotal(periods) {
  if(!periods.length)return null;
  const first=periods[0],last=periods.at(-1);
  const amount=periods.reduce((n,p)=>n+p.amount,0),flow=periods.reduce((n,p)=>n+p.flow,0),capital=first.starting+flow;
  return {amount,flow,percent:'principal' in last?principalReturn(amount,last.principal):capital>0?amount/capital*100:null,...('principal' in last?{principal:last.principal}:{}),start:first.start,end:last.date,starting:first.starting,ending:last.ending,count:periods.length,...(periods.some(p=>p.provisional)?{provisional:true}:{})};
}
export function calendarMonth(year,month) {
  const first=new Date(Date.UTC(year,month-1,1)),length=new Date(Date.UTC(year,month,0)).getUTCDate();
  return [...Array(first.getUTCDay()).fill(null),...Array.from({length},(_,i)=>new Date(Date.UTC(year,month-1,i+1)).toISOString().slice(0,10))];
}

/** Only attribute intervals wholly within a month/year (previous calendar
 * day's closing NAV is a valid opening boundary). Never allocate an
 * unobserved cross-boundary gain to the later period. */
export function calendarSelection(periods,prefix){
  if(prefix==='ALL')return {included:periods,excluded:0,total:calendarTotal(periods)};
  const start=prefix.length===4?prefix+'-01-01':prefix+'-01';
  const boundary=new Date(Date.parse(start+'T00:00:00Z')-86400000).toISOString().slice(0,10);
  const selected=periods.filter(p=>p.date.startsWith(prefix));
  // A statement close a few days before the period (year/month-end
  // trading day, e.g. Dec 29) is the period's opening boundary; a long
  // cross-boundary interval stays excluded and is reported partial.
  const included=selected.filter(p=>p.start>=boundary
    ||(p.start<start&&p.days<=7&&(Date.parse(start)-Date.parse(p.start))<=7*86400000));
  return {included,excluded:selected.length-included.length,total:calendarTotal(included)};
}

/** Select the maximum nonoverlapping report coverage, not merely the
 * latest interval. A recent overlapping monthly report must not discard an
 * otherwise complete annual archive. Same algorithm is used by backfill. */
export function bestReportCoverage(reports){
  const ordered=[...reports].sort((a,b)=>a.date.localeCompare(b.date)||(a.start||a.date).localeCompare(b.start||b.date));
  const scores=[0],previous=[],take=[];
  for(let i=0;i<ordered.length;i++){
    const r=ordered[i],start=r.start||r.date;
    let lo=0,hi=i;
    while(lo<hi){const mid=(lo+hi)>>1;if(ordered[mid].date<start)lo=mid+1;else hi=mid;}
    previous[i]=lo;
    const score=scores[lo]+(start===r.date?1:dayNumber(r.date)-dayNumber(start)+1);
    take[i]=score>scores[i];
    scores.push(take[i]?score:scores[i]);
  }
  const selected=[];
  for(let i=ordered.length;i>0;){if(take[i-1]){selected.push(ordered[i-1]);i=previous[i-1];}else i--;}
  return selected.reverse();
}

/** Aggregate broker-supplied security and FX cash MTM in base NZD. */
export function rankPnl(days,period='ALL'){
  const byId=new Map(),covered=new Set(),ranges=[],fxRanges=[];
  const eligible=days.filter(d=>d.rows.length&&(period==='ALL'||(d.date.startsWith(period)&&(d.start||d.date).startsWith(period))));
  for(const day of bestReportCoverage(eligible)){
    const start=day.start||day.date;
    ranges.push({start,end:day.date});covered.add(day.date);
    if(day.rows.some(r=>r.conid.startsWith('fx:')))fxRanges.push({start,end:day.date});
    for(const row of day.rows){
      const amount=finite(row.amount),old=byId.get(row.conid);
      byId.set(row.conid,{conid:row.conid,symbol:old?.symbol??row.symbol,amount:(old?.amount||0)+amount});
    }
  }
  const rawNet=[...byId.values()].reduce((total,r)=>total+r.amount,0);
  const rows=[...byId.values()].map(r=>({...r,amount:Math.round(r.amount*100)/100}));
  const tie=(a,b)=>a.symbol.localeCompare(b.symbol)||a.conid.localeCompare(b.conid);
  const gains=rows.filter(r=>r.amount>0).sort((a,b)=>b.amount-a.amount||tie(a,b));
  const losses=rows.filter(r=>r.amount<0).sort((a,b)=>a.amount-b.amount||tie(a,b));
  return {gains,losses,flat:rows.length-gains.length-losses.length,days:[...covered].sort(),ranges,fxRanges,rawNet,profit:gains.reduce((a,r)=>a+r.amount,0),loss:losses.reduce((a,r)=>a+r.amount,0)};
}

/** Largest absolute per-symbol MTM contributor for a calendar block
 * (prefix 'YYYY-MM' month, 'YYYY-MM-DD' day, 'ALL' full history), from
 * the same ranking attribution. Ties break by symbol then conid so the
 * label is deterministic. Null when the period has no attribution. */
export function topMover(days,prefix){
  const {gains,losses}=rankPnl(days,prefix);
  const best=[gains.find(r=>!r.conid.startsWith('fx:')),losses.find(r=>!r.conid.startsWith('fx:'))].filter(Boolean)
    .sort((a,b)=>Math.abs(b.amount)-Math.abs(a.amount)||a.symbol.localeCompare(b.symbol)||a.conid.localeCompare(b.conid))[0];
  return best?{symbol:best.symbol,amount:best.amount}:null;
}

export function rankOpenPositions(holdings){
  const rows=[];
  for(const p of holdings){
    if(p.unrealized_pnl_nzd==null)continue;
    try{rows.push({conid:String(p.conid),symbol:p.symbol,amount:finite(p.unrealized_pnl_nzd)});}catch{/* unavailable value is not zero */}
  }
  return {...rankPnl(rows.length?[{date:'current',rows}]:[]),available:rows.length,missing:holdings.length-rows.length};
}

/** Overlay only a fresh, date-qualified broker daily P&L on the latest
 * uncovered trading day. A settled interval always wins, even if a period
 * selector excludes that interval. Intraday coverage is provisional and
 * limited to positions still open. */
export function rankLatestPnl(days,holdings,period='ALL',now=Date.now()/1000,snapshots=[]){
  const day=accountValuation({timestamp:now}).date;
  // Never let provisional rows displace a broker statement, including a
  // multi-day interval that covers the estimate but is excluded by a filter.
  const settledCovers=date=>days.some(d=>d.rows.length&&(d.start||d.date)<=date&&date<=d.date);
  const eligible=date=>date<=day&&(period==='ALL'||date.startsWith(period))&&!settledCovers(date);
  const pending=new Map(snapshots.filter(d=>eligible(d.date)&&d.rows.length).map(d=>[d.date,d]));
  if(eligible(day)){
    const rows=[],stamps=[];
    for(const p of holdings){
      const age=now-Number(p.daily_pnl_timestamp);
      if(p.daily_pnl_date!==day||p.daily_pnl_timestamp==null||age<0||age>60||!Number.isFinite(age))continue;
      try{rows.push({conid:String(p.conid),symbol:p.symbol,amount:finite(p.daily_pnl_nzd)});stamps.push(Number(p.daily_pnl_timestamp));}catch{/* unknown is not zero */}
    }
    if(rows.length){
      const as_of=Math.min(...stamps);
      if(as_of>=(pending.get(day)?.as_of??0))pending.set(day,{date:day,rows,as_of,missing:holdings.length-rows.length,live:true});
    }
  }
  const estimates=[...pending.values()].sort((a,b)=>a.date.localeCompare(b.date));
  const latest=estimates.at(-1);
  return {...rankPnl([...days,...estimates],period),provisional:!!latest,liveMissing:latest?.missing??(eligible(day)?holdings.length:0),
    estimate:latest??null,estimateDays:estimates.length};
}

/** NZD account-level change, not a sum of security-level daily P&L. The
 * live figure uses the same marked NAV as the headline, so FX is included.
 * Unconfirmed flows are never represented as known zero. */
export function accountDailyPnl(points, nav, day, confirmedThrough) {
  if(!Array.isArray(points)||!points.length||typeof day!=='string'||typeof confirmedThrough!=='string')return null;
  const last=points.at(-1),days=(a,b)=>(Date.parse(a+'T00:00:00Z')-Date.parse(b+'T00:00:00Z'))/86400000;
  const gap=days(day,last.date);
  if(!Number.isInteger(gap)||gap<0||gap>4||confirmedThrough<last.date)return null;
  try {
    const sameDay=gap===0,base=sameDay?points.at(-2):last;
    if(!base||base.provisional||last.provisional)return null;
    // The statement replaces the provisional day on all three views at once.
    const ending=finite(sameDay?last.value:nav);if(ending<=0)return null;
    if(!sameDay&&day<=confirmedThrough)return null;
    const interval=days(day,base.date);if(!Number.isInteger(interval)||interval<1||interval>4)return null;
    const starting=finite(base.value);if(starting<=0)return null;
    const flow=sameDay?finite(last.deposits)-finite(base.deposits):0;
    const capital=starting+flow;if(capital<=0)return null;
    const amount=ending-starting-flow;
    const startWeekday=new Date(base.date+'T00:00:00Z').getUTCDay();
    const multiDay=Array.from({length:interval-1},(_,i)=>(startWeekday+i+1)%7).some(d=>d>0&&d<6);
    return {amount,percent:amount/capital*100,start:base.date,end:day,provisional:!sameDay,cashFlowsPending:!sameDay,multiDay};
  }catch{return null;}
}

/** The homepage uses the same cash-adjusted NZD NAV interval as
 * Calendar and the portfolio curve. The broker's separate Daily P&L
 * field can use a different reset time or exclude currency movements.
 * Do not substitute that amount when the comparable interval is missing.
 */
export function dailyPnlFigure(account,points,confirmedThrough,inception=false){
  const last=points?.at(-1);
  const deposits=inception&&last&&!last.provisional&&confirmedThrough>=last.date&&last.deposits!=null?Number(last.deposits):NaN;
  const valuation=accountValuation(account);
  const estimate=accountDailyPnl(points,valuation.nav,valuation.date,confirmedThrough);
  return estimate?{...estimate,percent:Number.isFinite(deposits)&&deposits>0?estimate.amount/deposits*100:null}:null;
}
/** Open-position price return in its trading currency, excluding historical FX,
 * dividends and realized trades. Current FX is not a historical cost basis. */
export function positionCostReturn(position){
  try{const cost=finite(position.cost_basis_local),value=finite(position.marked_value_local);if(cost<=0||value<0)return null;const pct=(value-cost)/cost*100;return Number.isFinite(pct)?pct:null;}catch{return null;}
}

/** One source label for the selected valuation, not two competing clocks.
 * A broker mark is not an exchange-entitled real-time last trade. */
export function positionSource(p,now=Date.now()/1000){
  const source=p.return_source;
  const age=now-Number(p.return_timestamp);
  const current=Number.isFinite(age)&&age>=0&&age<=60;
  const label=source==='IBKR P&L'&&current?'IBKR mark':
    source==='Streaming'&&current?'Real-time':
    source==='Delayed'&&current?'Delayed':
    source==='IBKR portfolio'&&current?'IBKR mark':
    source==='Frozen'?'Close':'Last mark';
  return label;
}

/** RTH and the active/last outside-hours session are different returns.
 * The position's valuation and cost return still use the broker mark. */
export function positionSessions(p,now=Date.now()/1000){
  if(!p.quote_phase)return {price:p.market_price,pct:p.change_percent,extended:false,source:positionSource(p,now)};
  const extended=p.quote_phase!=='Regular';
  const session=p.extended_session||p.quote_phase;
  const rawSource=extended?p.extended_source:p.regular_source;
  let source= p.quote_phase==='Closed'?'Closed':
    ({Streaming:'Real-time',Delayed:'Delayed','Last trade':'Last trade',Historical:'Last quote',
      'IBKR mark':'IBKR mark','Last mark':'Last mark','RTH close':'Close'}[rawSource]||'No quote');
  const stamp=Number(p.change_timestamp);
  if(p.change_timestamp!=null&&Number.isFinite(stamp)){
    const age=now-stamp;
    if(age>60||age<0){
      if(source==='Real-time')source='Last trade';
      if(source==='IBKR mark')source='Last mark';
    }
    if(source==='Delayed'&&(age>21*60||age<0))source='Last trade';
  }
  return {price:p.regular_price,pct:p.regular_change_percent,extended,
    extendedPrice:p.extended_price,extendedPct:p.extended_change_percent,
    label:({ 'After-hours':'盘后','Pre-market':'盘前',Overnight:'24h',Early:'24h',Closed:p.extended_source==='Last mark'?'闭市估值':'闭市'}[session]||'闭市'),
    source,quoteSource:rawSource};
}

/** Memory-only display continuity for quotes. Never feed retained prices back
 * to valuation, broker requests, or order previews. Cache is scoped to the
 * authenticated account, open lot and quote session by the caller. */
export function displayQuoteSessions(holdings,cache,now=Date.now()/1000){
  const present=new Set(),result=new Map();
  const valid=(value,price)=>value!=null&&String(value).trim()!==''&&Number.isFinite(Number(value))&&(!price||Number(value)>0);
  for(const p of holdings){
    const key=String(p.conid),scope=JSON.stringify([p.symbol,p.currency,p.quantity,p.cost_basis_local,p.quote_phase,p.extended_session]);
    present.add(key);
    const fresh=positionSessions(p,now),previous=cache.get(key);
    const fields=previous?.scope===scope?previous.fields:{};
    const reference=p.regular_reference??(previous?.scope===scope?previous.reference:null);
    if(previous?.scope===scope&&previous.reference!=null&&reference!=null&&String(reference)!==String(previous.reference)){delete fields.pct;delete fields.extendedPct;}
    const stamp=Number(p.change_timestamp??p.return_timestamp);
    const observed=Number.isFinite(stamp)&&stamp>0&&stamp<=now?stamp:now;
    const retained={};
    for(const field of fresh.extended?['price','pct','extendedPrice','extendedPct']:['price','pct']){
      if(valid(fresh[field],field.toLowerCase().includes('price'))){
        fields[field]={value:fresh[field],at:observed};
      }else if(fields[field]){
        fresh[field]=fields[field].value;
        retained[field]=fields[field].at;
      }
    }
    cache.set(key,{scope,fields,reference});
    if(Object.keys(retained).length)fresh.source='Last quote';
    result.set(key,{...fresh,retained});
  }
  for(const key of cache.keys())if(!present.has(key))cache.delete(key);
  return result;
}

/** A running page must not keep rendering data using an older release.
 * Ignore absent/invalid headers and never clear an already-detected change. */
export function releaseChange(loaded,incoming) {
  if(typeof incoming!=='string'||!(/^[a-f0-9]{40}$/).test(incoming))return {loaded,changed:false};
  return {loaded:loaded||incoming,changed:Boolean(loaded&&loaded!==incoming)};
}

/** Account-level components not already included in a security's broker MTM Total.
 * IBKR Total includes commissions and dividends: never add them a second time.
 * Only attribute ambiguous components independently when no security interval
 * overlaps the bridge interval; otherwise leave them in the unattributed net.
 * Explicitly separate missing historical coverage and live timing differences.
 */
export function reconcilePnl(calendarAmount,stock,bridgeDays,period='ALL'){
  const round=v=>Math.round(v*100)/100;
  const eligible=(bridgeDays||[]).filter(d=>d.components&&'mtm' in d.components&&(period==='ALL'||(d.date.startsWith(period)&&(d.start||d.date).startsWith(period))));
  const ranges=[],totals={};
  const labels={fx_translation:'FX translation',net_fx_trading:'FX trading',interest:'Cash interest',interest_accruals:'Interest accruals',fees:'Other fees',advisor_fees:'Advisor fees',
    dividends:'Unallocated dividends',withholding_tax:'Unallocated withholding tax',dividend_accruals:'Dividend accrual change',commissions:'Unallocated commissions',mtm:'Unallocated market P&L',other:'Other unallocated P&L'};
  const independent=new Set(['fx_translation','net_fx_trading','interest','interest_accruals','dividend_accruals','fees','advisor_fees']);
  for(const day of bestReportCoverage(eligible)){
    const start=day.start||day.date;
    ranges.push({start,end:day.date});
    const overlaps=stock.ranges.some(r=>r.start<=day.date&&r.end>=start);
    for(const [k,v] of Object.entries(day.components)){
      // IBKR combines net forex trading into cash MTM when available.
      if(k==='net_fx_trading'&&stock.fxRanges?.some(r=>r.start<=day.date&&r.end>=start))continue;
      if(k in labels&&(independent.has(k)||!overlaps))totals[k]=(totals[k]||0)+finite(v);
    }
  }
  const calendar=calendarAmount==null?null:round(calendarAmount);
  const fxCash=round([...stock.gains,...stock.losses].filter(r=>r.conid.startsWith('fx:')).reduce((n,r)=>n+r.amount,0));
  const stockNet=round(stock.profit+stock.loss-fxCash);
  const rows=Object.entries(totals).map(([key,v])=>({key,label:key==='fees'&&v>0?'Fee credits / adjustments':labels[key],amount:round(v)})).filter(r=>r.amount!==0);
  let ranking=round(stockNet+fxCash+rows.reduce((a,r)=>a+r.amount,0));
  const fxAvailable=Boolean(stock.fxRanges?.length||'fx_translation' in totals||'net_fx_trading' in totals);
  const fx=fxAvailable?round(fxCash+(totals.fx_translation||0)+(totals.net_fx_trading||0)):null;
  let residual=calendar===null?null:round(calendar-ranking);
  // When unrounded broker contributions actually match NAV to the cent,
  // any difference from displaying each component to cents is rounding,
  // not an unidentified gain or loss. Otherwise retain the real residual.
  const rawNet=stock.rawNet??(stock.profit+stock.loss);
  const rawTotal=rawNet+Object.values(totals).reduce((n,v)=>n+v,0);
  if(residual!==null&&residual!==0&&Math.abs(calendarAmount-rawTotal)<0.005){
    rows.push({key:'rounding',label:'Rounding adjustment',amount:residual});
    ranking=calendar;residual=0;
  }
  return {calendar,stockNet,fxCash,fx,ranking,available:ranges.length>0,rows,ranges,residual};
}

/** Rank verified account contributions alongside stocks without treating a
 * residual (unknown attribution) as a security or manufacturing a gain. */
export function rankAccountPnl(stock,reconciliation){
  const extra=reconciliation.rows.map(r=>({conid:'account:'+r.key,symbol:r.label,amount:r.amount}));
  const gains=[...stock.gains,...extra.filter(r=>r.amount>0)].sort((a,b)=>b.amount-a.amount||a.symbol.localeCompare(b.symbol));
  const losses=[...stock.losses,...extra.filter(r=>r.amount<0)].sort((a,b)=>a.amount-b.amount||a.symbol.localeCompare(b.symbol));
  return {...stock,gains,losses,profit:gains.reduce((a,r)=>a+r.amount,0),loss:losses.reduce((a,r)=>a+r.amount,0)};
}

// Linked to one strategy response in one login. Never combine currencies,
// average percentages, or treat an unpriced open position as cash.
export function strategyFigures(rows,now){
  const byId=new Map();
  const currencies=new Set(rows.map(row=>row.currency));
  let capital=0,equity=0,expires=null,unpriced=0;
  for(const row of rows){
    const allocated=finite(row.net_allocated_capital),cash=finite(row.cash_balance);
    const quantity=finite(row.position.quantity);
    let value=quantity===0?cash:null;
    const mark=row.valuation;
    if(quantity>0&&mark&&mark.as_of!=null&&mark.mark_price!=null){
      const stamp=finite(mark.as_of),bid=finite(mark.mark_price);
      if(stamp<=now&&now<stamp+15&&bid>0){
        value=cash+quantity*bid;
        expires=Math.min(expires??Infinity,stamp+15);
      }
    }
    if(value===null)unpriced++;
    else equity+=value;
    capital+=allocated;
    byId.set(row.id,value===null||allocated<=0?null:(value-allocated)/allocated*100);
  }
  const currency=currencies.size===1?rows[0].currency:null;
  const pnl=currency&&!unpriced?equity-capital:null;
  return {byId,currency,unpriced,expires,capital:currency?capital:null,
    equity:pnl===null?null:equity,pnl,percent:pnl===null||capital<=0?null:pnl/capital*100};
}

// Execution dates follow the US market calendar used by the broker reports.
// Blank inputs stay blank; resolve defaults at render time, not on page load.
export function tradeHistoryDateRange(from='',to='',now=new Date()){
  const parts=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(now);
  const value=type=>parts.find(part=>part.type===type).value;
  const present=value('year')+'-'+value('month')+'-'+value('day');
  const end=to||present;
  const first=new Date(end+'T00:00:00Z');
  first.setUTCDate(first.getUTCDate()-4);
  return {from:from||first.toISOString().slice(0,10),to:end};
}

// Broker statement values remain in their original currency; no mixed-CCY totals.
export function filterTrades(rows,{query='',side='',currency='',from='',to='',sort='date-desc'}={}){
  const q=query.trim().toUpperCase();
  const filtered=rows.filter(r=>(!q||r.symbol.toUpperCase().includes(q))&&(!side||r.side===side)&&(!currency||r.currency===currency)&&(!from||r.date>=from)&&(!to||r.date<=to));
  const dateKey=r=>r.date+' '+(r.time||'');
  return filtered.sort((a,b)=>{
    if(sort==='date-asc')return dateKey(a).localeCompare(dateKey(b));
    if(sort==='symbol')return a.symbol.localeCompare(b.symbol)||dateKey(b).localeCompare(dateKey(a));
    if(sort==='amount-desc'||sort==='amount-asc'){
      // Group by currency first: never compare numerical NZD and USD values.
      const c=a.currency.localeCompare(b.currency);if(c)return c;
      if(a.proceeds==null||b.proceeds==null)return a.proceeds==null?(b.proceeds==null?0:1):-1;
      const diff=Math.abs(Number(a.proceeds))-Math.abs(Number(b.proceeds));return sort==='amount-desc'?-diff:diff;
    }
    return dateKey(b).localeCompare(dateKey(a));
  });
}
export function effectivePositionCost(position,tradeHistory){
  if(!tradeHistory?.complete_since_inception)return null;
  const item=tradeHistory.cost_basis?.[String(position.conid)];
  if(!item||item.currency!==position.currency||Number(item.quantity)!==Number(position.quantity)||Number(position.quantity)<=0||item.effective_cost==null||!Number.isFinite(Number(item.effective_cost)))return null;
  return {amount:Number(item.effective_cost),through:item.confirmed_through};
}
const fmt = new Intl.NumberFormat('en-NZ',{maximumFractionDigits:4});
export function formatTradeAmount(raw,ccy=''){
  return raw!=null&&String(raw).trim()!==''&&Number.isFinite(Number(raw))?(ccy?ccy+' ':'')+fmt.format(Number(raw)):'—';
}

// IBKR iPhone order-status colors + the verified/current session window.
export function manualOrderDisplay(row){
  const session=({REGULAR:'Regular',EXTENDED:'Regular + extended',ALL_DAY:'24-hour'})[row.session]||'Session unverified';
  const window=({open:'Session open',closed:'Outside trading hours',ended:'Order closed',unknown:'Session unverified'})[row.session_eligibility]||'Session unverified';
  const market=row.market_session?window+' · '+row.market_session:window;
  let tone='unknown';
  if(row.observed===true){
    const status=row.status;
    if(status==='Filled')tone='filled';
    else if(['Cancelled','Canceled','ApiCancelled','Rejected'].includes(status))tone='cancelled';
    else if(status==='PendingCancel'||row.cancel_pending===true)tone='cancel-pending';
    else if(['PendingSubmit','ApiPending'].includes(status))tone='pending';
    else if(status==='PreSubmitted')tone='held';
    else if(status==='Inactive')tone='inactive';
    else if(status==='Submitted')tone=row.session_eligibility==='open'?'working':row.session_eligibility==='closed'?'inactive':'unknown';
  }
  return {session,market,tone,status:row.status||'Unverified'};
}


// A cancel request is not a cancellation. Keep all other states, including
// failed, filled and inactive orders, in chronological display order.
function manualOrderStamp(row){
  if(!['broker','rad_request'].includes(row.submitted_time_source)||!['number','string'].includes(typeof row.submitted_at))return null;
  const stamp=Number(row.submitted_at);
  return Number.isFinite(stamp)&&stamp>0&&stamp<253402300799?stamp:null;
}
export function visibleManualOrders(rows){
  return rows.filter(row=>!['cancelled','canceled','apicancelled','apicanceled'].includes(String(row.status??'').replace(/[ _-]/g,'').toLowerCase()))
    .map((row,index)=>({row,index,stamp:manualOrderStamp(row)}))
    .sort((a,b)=>a.stamp===null?(b.stamp===null?a.index-b.index:1):b.stamp===null?-1:b.stamp-a.stamp||a.index-b.index)
    .map(item=>item.row);
}
const orderTimeFormat=new Intl.DateTimeFormat('en-NZ',{timeZone:'Pacific/Auckland',day:'2-digit',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit'});
export function manualOrderTimeLabel(row){
  const stamp=manualOrderStamp(row);
  if(stamp===null)return 'Submission time unavailable';
  return (row.submitted_time_source==='broker'?'Submitted ':'Sent by RadTrader ')+orderTimeFormat.format(new Date(stamp*1000))+' NZ time';
}
