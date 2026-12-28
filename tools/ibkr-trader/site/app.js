import {filterTrades,tradeHistoryDateRange,effectivePositionCost,formatTradeAmount,manualOrderDisplay,visibleManualOrders,manualOrderTimeLabel} from './model.js';
function renderTradeHistory(history,connected){
  const root=document.getElementById('trade-history-results');
  if(!root)return;
  const filter=id=>document.getElementById(id);
  const data=connected?history?.trade_history:null;
  const fresh=connected?recentTradeReport:null;
  const lastArchive=[...(data?.rows||[]).map(r=>r.date),data?.confirmed_through].filter(Boolean).sort().at(-1);
  const rows=[...(data?.rows||[]).map(r=>({...r,source:'Confirmed Flex'})),...(fresh?.rows||[]).filter(r=>!lastArchive||r.date>lastArchive).map(r=>({...r,source:'Recent TWS'}))],currency=filter('trade-history-currency'),selected=currency.value;
  const currencies=[...new Set(rows.map(r=>r.currency))].sort();
  // Keep native option nodes stable while a mobile picker is open.
  // Account changes or changed currency sets still rebuild and reset safely.
  const options=['',...currencies];
  if(currency.options.length!==options.length||options.some((value,i)=>currency.options[i].value!==value)){
    currency.replaceChildren(new Option('All currencies',''),...currencies.map(c=>new Option(c,c)));
    if(currencies.includes(selected))currency.value=selected;
  }
  const from=filter('trade-history-from'),to=filter('trade-history-to');
  for(const input of [from,to])input.dataset.empty=String(!input.value);
  const dates=tradeHistoryDateRange(from.value,to.value);
  // Display the effective rolling date without turning it into a fixed filter.
  const fromDefault=filter('trade-history-from-default');
  if(fromDefault.textContent!==dates.from)fromDefault.textContent=dates.from;
  from.setAttribute('aria-label',from.value?'From':'From (default '+dates.from+')');
  const filtered=filterTrades(rows,{query:filter('trade-history-symbol').value,side:filter('trade-history-side').value,
    currency:currency.value,...dates,sort:filter('trade-history-sort').value});
  const advancedCount=Number(Boolean(filter('trade-history-side').value))+Number(Boolean(currency.value))+Number(filter('trade-history-sort').value!=='date-desc');
  const filterLabel='More filters'+(advancedCount?' · '+advancedCount+' active':'');
  if(filter('trade-history-filters-summary').textContent!==filterLabel)filter('trade-history-filters-summary').textContent=filterLabel;
  const status=!connected?'Connect IBKR to view trades.':!data||data.status==='not_available'?
    'No execution-level Flex reports available. Enable Trades → Executions in your account’s Activity Flex query.':
    (data.complete_since_inception?'Execution coverage from inception':'Partial execution coverage')+' · through '+(data.confirmed_through||'unknown')+' · Statement data, excludes trades not yet reported.';
  filter('trade-history-status').textContent=status;
  const archiveLabel=!connected?'IBKR disconnected':!data||data.status==='not_available'?'No Flex executions':(data.complete_since_inception?'Confirmed':'Partial')+' · '+(data.confirmed_through||'Unknown date');
  const recentLabel=!connected?'':recentTradeLoading?'Checking recent…':recentTradeError?'Recent query failed':fresh?(fresh.status==='partial'?'Recent partial':'Recent')+' · '+fresh.rows.length:'Recent not checked';
  const availability=[archiveLabel,recentLabel].filter(Boolean).join(' · ');
  if(filter('trade-history-availability').textContent!==availability)filter('trade-history-availability').textContent=availability;
  filter('trade-history-recent-status').textContent=!connected?'':recentTradeLoading?'Checking recent broker executions…':recentTradeError||(!fresh?'Recent executions not yet queried.':(fresh.status==='partial'?'Partial recent TWS download':'Recent TWS download')+' · '+fresh.rows.length+' execution(s) after '+(fresh.archive_cutoff||'available archive')+' · '+(Number.isFinite(Number(fresh.queried_at))?new Date(Number(fresh.queried_at)*1000).toLocaleString():'Query time unavailable')+' · SDK history is limited; fees may be pending.');
  filter('trade-history-recent-refresh').disabled=!account||recentTradeLoading;
  filter('trade-history-count').textContent=rows.length?filtered.length+' / '+rows.length+' executions':'';
  const pager=filter('trade-history-more');
  if(!filtered.length){
    pager.hidden=true;
    const message=rows.length?'No matching executions.':'No confirmed executions available.';
    if(root.children.length===1&&root.children[0].className==='empty'&&root.children[0].textContent===message)return;
    const p=document.createElement('p');p.className='empty';p.textContent=message;root.replaceChildren(p);return;
  }
  // Display a bounded page while retaining the complete filter result.
  const pageSize=100;
  const page=Math.max(1,Number(pager.dataset.page)||1);
  const list=filtered.slice(0,page*pageSize);
  pager.hidden=list.length>=filtered.length;
  const occurrences=new Map();
  const keys=list.map(row=>{
    const key=JSON.stringify([row.symbol,row.side,row.date,row.time,row.quantity,row.price,row.currency,row.commission,row.commission_currency,row.proceeds,row.net_cash,row.source]);
    const occurrence=(occurrences.get(key)||0)+1;occurrences.set(key,occurrence);
    return key+'#'+occurrence;
  });
  // Identical reports and status-only refreshes must not replace the rows:
  // a focused summary would otherwise lose focus even if expansion survived.
  if(root.children.length===keys.length&&keys.every((key,i)=>root.children[i].tradeRowKey===key))return;
  // Preserve expanded executions on changed history, without persisting
  // private financial figures or execution identifiers in browser storage.
  const expanded=new Set([...root.querySelectorAll('details.trade-history-row[open]')].map(el=>el.tradeRowKey));
  root.replaceChildren();
  for(const [i,row] of list.entries()){
    const article=document.createElement('details');article.className='trade-history-row';
    article.tradeRowKey=keys[i];article.open=expanded.has(article.tradeRowKey);
    const make=(tag,value,css='')=>{const el=document.createElement(tag);el.textContent=value;if(css)el.className=css;return el;};
    const summary=make('summary','','trade-history-summary');
    const main=make('span','','trade-history-main');
    const identity=make('span','','trade-history-identity');
    identity.append(make('strong',row.symbol),make('span',row.side,'trade-side '+(row.side==='BUY'?'buy':'sell')));
    main.append(identity,make('small',formatTradeAmount(row.quantity)+' shares × '+formatTradeAmount(row.price,row.currency),'trade-history-price'));
    const value=make('span','','trade-history-value');
    value.append(make('strong','Net '+formatTradeAmount(row.net_cash,row.currency),'private-amount'),make('small',row.date));
    summary.append(main,value);article.append(summary);
    const details=make('dl','','trade-history-details');
    for(const [label,amount] of [['Date / time',row.date+(row.time?' '+row.time:'' )],['Commission',formatTradeAmount(row.commission,row.commission_currency||'')],['Proceeds',formatTradeAmount(row.proceeds,row.currency)],['Net cash',formatTradeAmount(row.net_cash,row.currency)],['Source',row.source]]){
      const concealed=['Commission','Proceeds','Net cash'].includes(label)?'private-amount':'';
      details.append(make('dt',label,concealed),make('dd',amount,concealed));
    }
    article.append(details);root.append(article);
  }
}

import {strategyFigures,releaseChange,accountValuation,displayQuoteSessions,benchmarkNames,finite,range,gain,twr,twrCurve,comparison,benchmarkNzd,indexCurve,benchmarkSummary,benchmarkHeadline,liveHistory,nearest,path,displayPositions,netLiqPercent,positionValue,dailyPnlFigure,shouldApplySnapshot,positionCostReturn,calendarPeriods,calendarMonth,calendarSelection,topMover,rankLatestPnl,rankOpenPositions,reconcilePnl,rankAccountPnl} from './model.js';
const $=id=>document.getElementById(id);
// Preserve painted text nodes and SVG layers when a poll reports unchanged output.
function patchText(el,value){const text=String(value??'');if(el.textContent===text)return;if(el.childNodes.length===1&&el.firstChild.nodeType===Node.TEXT_NODE)el.firstChild.nodeValue=text;else el.textContent=text;}
function patchAttr(el,name,value){const text=String(value);if(el.getAttribute(name)!==text)el.setAttribute(name,text);}
function patchHidden(el,hidden){if(el.hasAttribute('hidden')!==Boolean(hidden))el.toggleAttribute('hidden',Boolean(hidden));}
// Persist only explicitly chosen UI preferences, never credentials, account data,
// broker identity, session tokens, or automatically inferred account history.
const preferenceKey='rad-trader-ui-v1';
const choices={range:['30','90','YTD','365','ALL'],benchmark:['',...Object.keys(benchmarkNames)],page:['overview','calendar','ranking','trade','trade-history','strategies'],calendarView:['month','year','all'],calendarMetric:['both','amount','return'],rankingPeriod:['OPEN','ALL','YTD','MTD'],rankingMode:['gains','losses'],theme:['fallout','wuxia'],privacy:['show','hide']};
function validPreference(key,value){
  if(typeof value!=='string')return false;
  if(Object.hasOwn(choices,key))return choices[key].includes(value);
  return (key==='calendarDate'&&/^20\d{2}-(0[1-9]|1[0-2])$/.test(value))||(key==='calendarSelected'&&(value===''||/^20\d{2}$/.test(value)||/^20\d{2}-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01]))?$/.test(value)));
}
let preferences={};
try{const saved=JSON.parse(localStorage.getItem(preferenceKey)||'{}');preferences=Object.fromEntries(Object.entries(saved||{}).filter(([k,v])=>validPreference(k,v)));}catch{}
function remember(key,value){
  if(!validPreference(key,value))return;
  preferences[key]=value;
  try{localStorage.setItem(preferenceKey,JSON.stringify(preferences));}catch{}
}
// Theme is exclusively a UI preference. Applying it changes only the root
// palette and button state; the current data, chart path, tab and dialog
// lifecycle remain untouched. No broker request is needed for a theme switch.
function applyTheme(theme){
  const wuxia=theme==='wuxia',button=$('theme-toggle');
  document.documentElement.dataset.theme=wuxia?'wuxia':'fallout';
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content',wuxia?'#11151d':'#0c1510');
  button.setAttribute('aria-pressed',String(wuxia));
  button.title=wuxia?'切换至辐射风格':'切换至燕云风格';
  button.querySelector('.theme-glyph').hidden=wuxia;
  button.querySelector('.theme-radiation').toggleAttribute('hidden',!wuxia);
  $('theme-label').textContent=wuxia?'辐射':'燕云';
}
applyTheme(preferences.theme||'fallout');
$('theme-toggle').addEventListener('click',()=>{
  const theme=preferences.theme==='wuxia'?'fallout':'wuxia';
  remember('theme',theme);applyTheme(theme);
});
let privacyMode=preferences.privacy==='hide';
function applyPrivacy(hidden){
  privacyMode=hidden;
  document.documentElement.dataset.privacy=hidden?'hide':'show';
  const button=$('privacy-toggle');
  button.setAttribute('aria-pressed',String(hidden));
  button.title=hidden?'Show portfolio amounts':'Hide portfolio amounts';
}
applyPrivacy(privacyMode);
$('privacy-toggle').addEventListener('click',()=>{
  if($('trade-dialog').open)return;
  applyPrivacy(!privacyMode);remember('privacy',privacyMode?'hide':'show');
  renderChart(true);
});
function debugEvent(route,status,code,id){console.info('[Rad Trader]',{route,status,code,requestId:id});}
const fmt=new Intl.NumberFormat('en-NZ',{minimumFractionDigits:2,maximumFractionDigits:2});
const quoteFmt=new Intl.NumberFormat('en-NZ',{maximumFractionDigits:3});
const money=v=>v===null||v===undefined?'—':'NZ$ '+fmt.format(finite(v));
let captchaSitekey=null,captchaWidget=null,captchaToken='',captchaLoading=false,captchaGeneration=0,entrySubmitting=false,entryReady=false,captchaScript=null,captchaTimer=null;
function entryControls(){
  $('entry-button').disabled=!entryReady||entrySubmitting||Boolean(captchaSitekey&&(ownerUnlock||ownerReauth)&&!captchaToken);
}
function captchaStatus(message,retry=false){
  $('captcha-status').textContent=message;$('captcha-retry').hidden=!retry;entryControls();
}
function hideCaptcha(){
  ++captchaGeneration;clearTimeout(captchaTimer);captchaLoading=false;captchaToken='';
  if(captchaWidget!==null&&window.turnstile){try{window.turnstile.remove(captchaWidget);}catch{}}
  captchaWidget=null;$('captcha-widget').replaceChildren();$('captcha-box').hidden=true;entryControls();
}
function ensureCaptcha(){
  if(!captchaSitekey)return;
  $('captcha-box').hidden=false;
  if(captchaLoading||captchaWidget!==null){entryControls();return;}
  const generation=++captchaGeneration;
  captchaLoading=true;captchaToken='';captchaStatus('正在加载 Cloudflare 人机验证…');
  const active=()=>generation===captchaGeneration&&!$('captcha-box').hidden;
  const fail=message=>{
    if(!active())return;
    clearTimeout(captchaTimer);captchaLoading=false;captchaToken='';
    captchaStatus(message,true);
  };
  const render=()=>{
    if(!active()||!captchaLoading)return;
    try{
      captchaWidget=window.turnstile.render('#captcha-widget',{
        sitekey:captchaSitekey,action:'owner_login',theme:'dark',size:'flexible',appearance:'always',execution:'render',retry:'never',
        callback:token=>{if(active()){clearTimeout(captchaTimer);captchaLoading=false;captchaToken=token;captchaStatus('Cloudflare 人机验证通过');}},
        'expired-callback':()=>fail('人机验证已过期，请重新验证。'),
        'timeout-callback':()=>fail('人机验证超时，请重试。'),
        'error-callback':()=>{fail('Cloudflare 人机验证未完成，请重试。');return true;}
      });
      captchaLoading=false;
      if(active()&&!captchaToken){clearTimeout(captchaTimer);captchaTimer=setTimeout(()=>fail('人机验证尚未完成，可以重试；若在应用内打开，请改用 Safari 或 Chrome 直接打开此网址。'),45000);captchaStatus('请完成 Cloudflare 人机验证');}
    }catch{fail('Cloudflare 组件无法启动，请重试。');}
  };
  captchaTimer=setTimeout(()=>fail('Cloudflare 加载超时，请检查网络或内容拦截设置后重试。'),12000);
  if(window.turnstile&&typeof window.turnstile.render==='function'){render();return;}
  // The documented onload callback avoids a ready() callback that can stay
  // pending when an embedded browser loads the script after document ready.
  window.radTurnstileLoaded=render;
  if(captchaScript)captchaScript.remove();
  captchaScript=document.createElement('script');
  captchaScript.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit&onload=radTurnstileLoaded';
  captchaScript.async=true;
  captchaScript.onload=()=>{if(window.turnstile&&typeof window.turnstile.render==='function')render();};
  captchaScript.onerror=()=>fail('Cloudflare 脚本加载失败，请重试。');
  document.head.append(captchaScript);
}
function retryCaptcha(){
  hideCaptcha();ensureCaptcha();
}
$('captcha-retry').addEventListener('click',retryCaptcha);
function ownerProof(){
  const data={password:$('password').value};
  if(captchaSitekey){if(!captchaToken)throw new Error('请先完成人机验证');data.captcha=captchaToken;captchaToken='';entryControls();}
  return data;
}
function resetCaptcha(){if(captchaSitekey&&!$('captcha-box').hidden)retryCaptcha();}
function showOwnerProof(recover=false){
  ownerUnlock=true;ownerReauth=recover;
  $('password-label').hidden=false;$('password').disabled=false;$('password').required=true;
  $('entry-button').textContent=recover?'解锁 Rad Trader':'授权此设备';
  // Do not await a network script from within the submit handler.
  ensureCaptcha();entryControls();
}
let brokerOnly=false,ownerUnlock=false,ownerReauth=false,residentMode=false,strategiesAvailable=false,manualTradingAvailable=false;
function setTradeNavHidden(hidden){
  const link=document.querySelector('[data-page="trade"]');if(link)link.hidden=hidden;
}
function setStrategyNavHidden(hidden){
  const link=document.querySelector('[data-page="strategies"]');
  if(link)link.hidden=hidden;
}
let recentTradeReport=null,recentTradeLoading=false,recentTradeError='',recentTradeEpoch=0;
let csrf='',account=null,displayAccount=null,displayReadAt=null,accountPaper=null,historyEpoch=0,history={portfolio:[],benchmarks:[]},currentRange=preferences.range||'ALL',plotted=[],poll=null,busy=false,selectedPoint=0,selectedChartDate=null;
let strategyRows=[],strategyControl={global_halt:true},strategyExecutionEnabled=false,strategyMode=null,strategyRequest=false,strategyReloadPending=false,strategyEpoch=0;
let strategyExpiry=null,strategyReconciliation=false,strategyReconciliationEpoch=0,strategyRecovering=false;
let strategyLoading=false,strategyLoaded=false,strategyLoadError='',strategyUpdatedAt=null,strategyOffline=false;
let valuation=accountValuation(null);
let loadedRelease=null,releaseUpdatePending=false;
let refreshRunning=false,lastHistoryRead=0,holdingsSignature='',indexOnly=false,lastChartNav='',historyRunning=false,manualHistoryPending=false;
// These are memory-only continuations of a single explicit owner login.
// They cannot survive navigation or be armed by a passive session refresh.
let initialAccountSession='',initialAccountStarted=0,initialPermissionSession='';
function beginInitialAccountLoad(session,message){
  if(!session||session!==csrf||account)return;
  initialAccountSession=session;initialAccountStarted=Date.now();
  $('account-mode').textContent=message;$('connection').textContent='正在加载';
  $('workspace').dataset.loading='true';
  $('holdings').replaceChildren(node('p','正在读取 IBKR 资产','empty'));
}
function clearInitialAccountLoad(){initialAccountSession='';initialAccountStarted=0;initialPermissionSession='';}
let dashboardSeq=0,appliedDashboardSeq=0,viewGeneration=0;const lastIbkrPositionValues=new Map(),lastPositionQuotes=new Map();
const activeReads=new Set();let pageLeaving=false;
function cancelReads(){for(const controller of activeReads)controller.abort();activeReads.clear();}
addEventListener('pagehide',()=>{pageLeaving=true;++viewGeneration;if(displayAccount)retainAccount('正在检查连接 · 旧数据',true);clearTimeout(poll);resetRecovery();stopBrokerTimers();clearBrokerFields();cancelReads();});
addEventListener('pageshow',event=>{if(event.persisted){pageLeaving=false;resetRecovery();if(csrf&&!document.hidden){if($('gateway-dialog').open)resumeBrokerDialog();else refresh(false);}}});
const previousValues=new Map();
const motionPreference=matchMedia('(prefers-reduced-motion: reduce)');
const narrowViewport=matchMedia('(max-width:650px)');
const activeMotion=new Set();
const motionAllowed=()=>!document.hidden&&!motionPreference.matches;
function cancelMotion(){for(const animation of activeMotion)animation.cancel();activeMotion.clear();}
motionPreference.addEventListener('change',()=>{if(motionPreference.matches)cancelMotion();});
document.addEventListener('visibilitychange',()=>{if(document.hidden)cancelMotion();});
function motion(el,frames,options){
  if(!el||!motionAllowed()||!el.getClientRects().length||typeof el.animate!=='function')return;
  // Replace only our transient feedback, not CSS animations on the element.
  const prior=el.radMotion;if(prior)prior.cancel();
  const animation=el.animate(frames,{duration:240,easing:'cubic-bezier(.2,.8,.2,1)',...options});
  el.radMotion=animation;activeMotion.add(animation);
  const cleanup=()=>{activeMotion.delete(animation);if(el.radMotion===animation)delete el.radMotion;};
  animation.finished.then(cleanup,cleanup);
}
function reveal(el,delay=0){
  // A mobile full-card or chart reveal can allocate large composited tiles.
  // Keep it immediately visible; small live quote-change feedback remains.
  if(narrowViewport.matches)return;
  motion(el,[{opacity:.25,transform:'translateY(12px)'},{opacity:1,transform:'none'}],{delay,duration:520});
}
let rankingSignature='',calendarSignature='',calendarPoints=null;
function paintValue(el,key,value,formatted){
  const next=value==null?null:finite(value),prev=previousValues.get(key);
  patchText(el,formatted);
  previousValues.set(key,{number:next,text:formatted});
  if(next==null||prev?.text===formatted||prev?.number===next)return;
  if(prev==null||prev.number==null){if(!narrowViewport.matches)motion(el,[{opacity:.65},{opacity:1}]);return;}
  const up=next>prev.number;
  const resting=getComputedStyle(el);
  const flash=up?'rgba(80,220,130,.34)':'rgba(255,100,100,.32)';
  motion(el,[{color:up?'#d4ffe0':'#ffb0b0',backgroundColor:flash,opacity:.9},{offset:.32,color:up?'#a1ffc0':'#ff9292',backgroundColor:flash,opacity:1},{color:resting.color,backgroundColor:resting.backgroundColor,opacity:1}],{duration:800,easing:'ease-out'});
}
function updateValue(id,value,formatted){paintValue($(id),id,value,formatted);}
// One dialog phase at a time. Every owner action fences responses from prior
// reads. No password, session or attempt is put in browser storage.
let brokerPoll,brokerIdentityPoll,brokerTimer,brokerGeneration=0;
let brokerPollRunning=null,brokerSnapshotRunning=null;
let brokerPhase='checking',brokerDeadline=0,brokerRetryAt=0,brokerUncertain=false;
let recoverySince=null,recoveryStopped=false;
const brokerBusy=()=>brokerPhase==='submitting'||brokerPhase==='preparing';
const brokerHeaders={
  approval:'等待手机验证',manual:'重新连接 IBKR',preparing:'准备重新登录',submitting:'正在提交登录',
  restoring:'检查已有连接',stopped:'连接检查已暂停',mismatch:'账户不一致'
};
const brokerInstructions={
  approval:'批准后，Rad Trader 会自动检查连接。',
  submitting:'正在连接 IBKR，请等待状态更新，无需再次输入。',
  manual:'在其他设备登录 IBKR 后，这里的连接可能会失效。请先结束冲突的会话，再重新登录。',
  preparing:'正在准备新的登录窗口，不会自动重发上次的请求。'
};
const brokerCurrent=(generation,session)=>generation===brokerGeneration&&session===csrf&&Boolean(csrf)&&$('gateway-dialog').open;
const brokerCanPoll=()=>!pageLeaving&&!document.hidden&&!brokerBusy()&&!['manual','stopped','mismatch'].includes(brokerPhase);
function stopBrokerTimers(){
  clearTimeout(brokerPoll);clearTimeout(brokerIdentityPoll);clearTimeout(brokerTimer);
}
function nextBrokerGeneration(){
  stopBrokerTimers();return ++brokerGeneration;
}
function clearBrokerFields(){ $('ibkr-username').value='';$('ibkr-password').value=''; }
function loginStatus(message,waiting=false){
  const status=$('ibkr-login-status');
  if(status.textContent!==message)status.textContent=message;
  $('ibkr-login-spinner').hidden=!waiting;
  $('ibkr-login-progress').hidden=!waiting;
}
function brokerControls(){
  const approval=brokerPhase==='approval',manual=brokerPhase==='manual',preparing=brokerPhase==='preparing';
  const stopped=brokerPhase==='stopped',checking=brokerPhase==='restoring';
  const locked=brokerBusy()||approval||checking||brokerPhase==='mismatch';
  $('gateway-auth').dataset.step=brokerPhase;
  $('ibkr-step').textContent=approval&&$('ibkr-paper').checked?'等待 Paper 连接':brokerHeaders[brokerPhase]||'连接 IBKR';
  $('ibkr-intro').textContent=approval&&$('ibkr-paper').checked?'模拟盘可能无需手机验证；Rad Trader 会自动核实账户连接。':brokerInstructions[brokerPhase]||'连接 IBKR 查看资产并管理订单，Rad Trader 不保存券商密码。';
  $('ibkr-login-form').hidden=approval||checking||preparing||stopped||brokerPhase==='mismatch';
  for(const id of ['ibkr-username','ibkr-password','ibkr-paper'])$(id).disabled=locked;
  $('ibkr-connect').disabled=brokerPhase!=='form';
  $('ibkr-connect').textContent=brokerPhase==='submitting'?'正在提交登录…':'连接 IBKR';
  $('ibkr-connect').hidden=manual;
  $('ibkr-reset').hidden=!manual;
  $('ibkr-reset').disabled=!manual;
  $('ibkr-wait').hidden=!approval;
  $('ibkr-switch-account').hidden=brokerPhase!=='mismatch'||!residentMode;
  $('ibkr-retry').hidden=!stopped&&!(approval&&residentMode&&Date.now()>=brokerRetryAt);
  $('ibkr-retry').textContent=stopped?'重新检查连接':'没收到验证？重新准备登录';
}
function brokerStep(phase,message,waiting=false){
  brokerPhase=phase;
  brokerControls();loginStatus(message,waiting);
}
function pauseBrokerRecovery(message='IBKR 连接已中断，请重新登录。'){
  nextBrokerGeneration();
  brokerStep('manual',message);
}
function stopBrokerCheck(message){
  nextBrokerGeneration();brokerStep('stopped',message);
}
function brokerTick(){
  clearTimeout(brokerTimer);
  if(!brokerCanPoll()||!$('gateway-dialog').open||!['checking','restoring','approval'].includes(brokerPhase))return;
  const remaining=Math.ceil((brokerDeadline-Date.now())/1000);
  if(remaining<=0){
    if(brokerPhase==='approval'&&residentMode){
      pauseBrokerRecovery('等待验证超时，已停止检查。请重新登录，系统不会自动重发。');
      $('ibkr-retry').textContent='已在手机批准？检查连接';
      $('ibkr-retry').hidden=false;
    }
    else stopBrokerCheck('检查已超时，请检查网络后重试。不会自动提交账号密码。');
    return;
  }
  if(brokerPhase==='approval'){
    const retry=Math.ceil((brokerRetryAt-Date.now())/1000);
    $('ibkr-time').textContent='剩余 '+remaining+' 秒'+(residentMode&&retry>0?' · '+retry+' 秒后可重试':'');
    $('ibkr-retry').hidden=!residentMode||retry>0;
  }
  brokerTimer=setTimeout(brokerTick,1000);
}
function beginBrokerCheck(){
  brokerDeadline=Date.now()+60000;
  brokerStep('checking','正在连接 IBKR…',true);
  brokerTick();
}
function waitForApproval(result){
  const now=Date.now(),continuing=brokerPhase==='approval';
  const until=now+1000*(result.expires_in??90),retry=now+1000*(result.retry_in??15);
  // A reload uses the server's monotonic attempt age. A slow poll may only
  // shorten this wait. Timer expiry is independent of both network requests.
  brokerDeadline=continuing?Math.min(brokerDeadline,until):until;
  brokerRetryAt=continuing?Math.min(brokerRetryAt,retry):retry;
  brokerUncertain=result.uncertain??(result.state==='uncertain'||(continuing&&brokerUncertain));
  if(!continuing){
    clearBrokerFields();$('gateway-auth').scrollTop=0;
    $('gateway-advanced').open=false;
  }
  if(typeof result.broker_paper==='boolean')$('ibkr-paper').checked=result.broker_paper;
  const paper=$('ibkr-paper').checked;
  brokerStep('approval',brokerUncertain?'提交结果尚未确认，请检查 IBKR Mobile。不会自动重发。':paper?'正在等待 IBKR 确认模拟盘连接。如收到 IBKR Mobile 验证，请批准本次登录。':'请在 IBKR Mobile 查看并批准本次登录。',true);
  if(!continuing)$('ibkr-step').focus({preventScroll:true});
  brokerTick();
}
function clearBrokerLogin(){
  nextBrokerGeneration();clearBrokerFields();brokerUncertain=false;
  $('gateway-advanced').open=false;$('gateway-frame').hidden=true;$('gateway-frame').src='about:blank';
  beginBrokerCheck();
}
function node(tag,text,className=''){const e=document.createElement(tag);e.textContent=text;if(className)e.className=className;return e;}
let actionNotice=null;
function notify(message){
  actionNotice=null;
  const open=document.querySelector('dialog[open]');
  if(open){let status=open.querySelector('[data-dialog-status]');if(message){if(!status){status=node('p','','footnote');status.dataset.dialogStatus='';status.setAttribute('role','alert');open.append(status);}status.textContent=message;}else if(status)status.remove();}
  const el=$('notice');if(el.textContent===message&&el.hidden===!message)return;el.textContent=message;el.hidden=!message;if(message)reveal(el);}
// Dashboard polls must not erase the outcome of an explicit user action.
function notifyActionError(error){notify(error.message);actionNotice=error.message;}
function notifyConnection(message){
  const previous=actionNotice;
  notify(previous?previous+' · '+message:message);
  actionNotice=previous;
}
function clearActionNotice(){if(actionNotice!==null)notify('');}
function gatewayButtons(connected,checking=false){
  if(!brokerOnly)return;
  document.querySelectorAll('[data-gateway-open]').forEach(button=>button.hidden=connected||checking||!csrf||button.id!=='gateway-open');
}
function clearAccount(message='账户未连接',checking=false){
  displayAccount=null;displayReadAt=null;lastPositionQuotes.clear();valuation=accountValuation(null);$('valuation-stamp').textContent='';$('valuation-stamp').removeAttribute('title');$('account-mode').removeAttribute('title');
  account=null;recentTradeEpoch++;recentTradeReport=null;recentTradeLoading=false;recentTradeError='';renderTradeHistory(null,false);lastIbkrPositionValues.clear();$('holding-count').hidden=true;if(!document.querySelector('[data-view="ranking"]').hidden)renderRanking();previousValues.clear();holdingsSignature='';lastChartNav='';for(const id of ['nav','cash','leverage'])$(id).textContent='—';
  $('auto-refresh-status').hidden=true;$('account-mode').textContent=message;$('connection').textContent=checking?'正在加载':'未连接';$('connection').classList.remove('connected');$('connection').removeAttribute('title');
  $('holdings').replaceChildren(node('p',message,'empty'));renderDailyPnl();
  $('gateway-help').hidden=brokerOnly;
  gatewayButtons(false,checking);updateManualPermission();
  // Do not retain a provisional estimate after its live source is cleared.
  if(history.portfolio.length)renderChart();
  if(strategyLoaded)renderStrategyStatus();
}
// A previously verified snapshot is display-only when refresh is interrupted.
// Trading and credentials still require a new authenticated account read.
function retainAccount(message,checking=false){
  if(!displayAccount){clearAccount(message,checking);return;}
  ++viewGeneration;account=null;closeManualTicket();manualListEpoch++;recentTradeEpoch++;recentTradeLoading=false;
  $('trade-history-recent-refresh').disabled=true;
  $('trade-monitor').textContent='Order status not verified';
  $('trade-orders-list').textContent='Order status not verified';
  $('connection').textContent=checking?'正在检查':'未连接';
  $('connection').classList.remove('connected');
  $('connection').title='Showing the last verified snapshot; trading disabled until a fresh account read.';
  $('valuation-stamp').title='Last verified account read '+new Date(displayReadAt).toLocaleString();
  $('account-mode').textContent=(displayAccount.paper?'IBKR Paper':'IBKR Live')+' · '+message+' · 上次读取 '+new Date(displayReadAt).toLocaleTimeString();
  $('auto-refresh-status').hidden=true;
  gatewayButtons(false,checking);updateManualPermission();
  if(strategyLoaded)renderStrategyStatus();
}
function clearPrivate(){
  clearManualTrade();setTradeNavHidden(true);
  for(const id of ['symbol','side','currency','from','to'])$('trade-history-'+id).value='';$('trade-history-more').dataset.page='1';
  selectPage('overview');$('pnl-detail').hidden=true;document.querySelector('[data-page="calendar"]').hidden=true;document.querySelector('[data-page="ranking"]').hidden=true;document.querySelector('[data-page="trade-history"]').hidden=true;rankingMode=preferences.rankingMode||'gains';$('ranking-period').value=preferences.rankingPeriod||'ALL';calendarDate=preferences.calendarDate||'';calendarSelected=preferences.calendarSelected||'';
  setStrategyNavHidden(true);strategyEpoch++;strategyRequest=false;strategyReloadPending=false;strategyRows=[];strategyControl={global_halt:true};strategyExecutionEnabled=false;strategyRecovering=false;strategyMode=null;strategyLoading=false;strategyLoaded=false;strategyLoadError='';strategyUpdatedAt=null;strategyOffline=false;renderStrategies();
  resetRecovery();clearInitialAccountLoad();csrf='';clearTimeout(poll);cancelReads();manualHistoryPending=false;clearAccount();lastHistoryRead=0;history={portfolio:[],benchmarks:[]};renderChart();renderRanking();
  $('flex-token').value='';$('flex-query').value='';$('flex-status').textContent='';$('history-source').textContent='';$('diagnostics-output').textContent='尚未检查';
  for(const dialog of document.querySelectorAll('dialog[open]'))dialog.close();
  for(const form of document.querySelectorAll('#strategy-form,#strategy-capital-form'))form.reset();
  accountPaper=null;historyEpoch++;
  $('workspace').hidden=true;$('login-card').hidden=false;
  $('gateway-open').hidden=true;
  clearBrokerLogin();$('gateway-dialog').close();
}
async function api(url,body,timeout=30000){
  const strategyWrite=typeof url==='string'&&(/^\/api\/strategy-control$/.test(url)||/^\/api\/strategies(?:\/[A-Za-z0-9_-]+(?:\/(?:archive|capital-events|lifecycle|orders|fills|audit))?)?$/.test(url));
  const manualWrite=manualTradingAvailable&&['/api/manual-order/enable','/api/manual-order/contract','/api/manual-order/preview','/api/manual-order/submit','/api/manual-order/amend-preview','/api/manual-order/amend','/api/manual-order/cancel'].includes(url);
  if(body!==undefined&&!strategyWrite&&!manualWrite&&!['/api/start','/api/login','/api/owner/unlock','/api/logout','/api/disconnect','/api/gateway-login','/api/gateway-login/reset','/api/history/sync'].includes(url))throw new Error('此版本仅供查看');
  const session=csrf,read=body===undefined;
  if(read&&pageLeaving)throw new Error('页面已离开');
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);
  if(read)activeReads.add(controller);
  try{
    let response;
    try{
      response=await fetch(url,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',
        headers:body===undefined?{}:{'Content-Type':'application/json','X-CSRF-Token':csrf},
        body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});
    }catch(error){
      if(error.name==='TypeError'&&url==='/api/dashboard'&&read){
        const err=new Error('暂时无法读取 IBKR 数据');err.code='dashboard_transport_unavailable';throw err;
      }
      throw error;
    }
    const release=releaseChange(loadedRelease,response.headers.get('X-Rad-Release'));
    loadedRelease=release.loaded;releaseUpdatePending||=release.changed;
    if(response.status===401){if(url==='/api/owner/unlock'||(url==='/api/start'&&body?.password!==undefined))throw new Error('设备授权密码错误');if(!pageLeaving&&csrf===session)clearPrivate();const err=new Error('请登录 Rad Trader');err.status=401;throw err;}
    const id=response.headers.get('X-Request-ID')||'—';
    let data;try{data=await response.json();}catch{const err=new Error('服务器响应格式错误');err.code='invalid_response';err.requestId=id;throw err;}
    debugEvent(url,response.status,data.code||data.state||'ok',id);
    if(!response.ok){const err=new Error(data.error||'读取失败');err.code=data.code||'request_failed';err.requestId=id;err.status=response.status;throw err;}return data;
  }catch(error){if(error.name==='AbortError'){const err=new Error('读取超时，请稍后刷新');err.code='request_timeout';debugEvent(url,0,err.code,'—');throw err;}throw error;}
  finally{clearTimeout(timer);activeReads.delete(controller);}
}
function renderDailyPnl(){
  const daily=dailyPnlFigure(displayAccount,history.portfolio,history.confirmed_through,history.inception===true);
  const amount=$('daily-pnl-amount'),percent=$('daily-pnl-return'),detail=$('daily-pnl-detail');
  const dailyLabel=daily?.multiDay?'Period P&L':'Daily P&L';
  const heading=document.querySelector('.daily-pnl-label');
  if(heading.textContent!==dailyLabel)heading.textContent=dailyLabel;
  const tone=v=>v==null?'pnl-neutral':pnlTone(v);
  amount.className=tone(daily?.amount);percent.className=tone(daily?.percent);
  const a=daily?'NZ$ '+pnlMoney(daily.amount):'—',p=pnlPercent(daily?.percent);
  if(amount.textContent!==a)amount.textContent=a;if(percent.textContent!==p)percent.textContent=p;
  const label=!daily?(displayAccount?'Daily P&L unavailable':'Waiting for account data')
    :(daily.cashFlowsPending?'Intraday estimate · cash flows pending':'Confirmed '+daily.end)+' · From '+daily.start+' ET close';
  const basis=daily?(daily.percent==null?' · Lifetime net deposits unavailable':' · On confirmed net deposits'):'';
  if(detail.textContent!==label+basis)detail.textContent=label+basis;
}
function renderAccount(data){
  const wasConnected=Boolean(account),hadDisplay=Boolean(displayAccount);
  if(accountPaper!==null&&Boolean(data.paper)!==accountPaper){
    // Paper<->Live switch in the same website session: never render the
    // previous account's history/strategy/Flex state against this one.
    historyEpoch++;recentTradeEpoch++;recentTradeReport=null;recentTradeLoading=false;recentTradeError='';history={portfolio:[],benchmarks:[]};lastHistoryRead=0;
    manualHistoryPending=true;calendarSignature='';calendarPoints=null;
    lastIbkrPositionValues.clear();lastPositionQuotes.clear();previousValues.clear();holdingsSignature='';lastChartNav='';
    rankingSignature='';strategyEpoch++;strategyRequest=false;strategyReloadPending=false;
    strategyRows=[];strategyControl={global_halt:true};strategyExecutionEnabled=false;strategyRecovering=false;
    strategyLoaded=false;strategyUpdatedAt=null;strategyLoadError='';strategyLoading=false;
    strategyMode=null;$('flex-query').value='';$('flex-token').value='';
    $('history-source').textContent='';
    for(const dialog of document.querySelectorAll('dialog[id^="strategy-"][open]'))dialog.close();
    clearManualTrade();account=null;displayAccount=null;valuation=accountValuation(null);renderChart();renderRanking();renderStrategies();
    if(!document.querySelector('[data-view="strategies"]').hidden)void loadStrategies();
  }
  accountPaper=Boolean(data.paper);
  account=data;displayAccount=data;displayReadAt=Date.now();
  if(!wasConnected&&!document.querySelector('[data-view="trade-history"]').hidden)renderTradeHistory(history,true);
  valuation=accountValuation(data);
  const {nav:displayedNav,date,time,estimated}=valuation;
  if(!hadDisplay)reveal($('connection'));
  $('gateway-open').textContent='IBKR 登录 / 验证';
  updateValue('nav',displayedNav,fmt.format(finite(displayedNav)));
  const received=date?'IBKR NAV · '+date+' '+time+' ET':'Update time unavailable';
  const stamp=estimated?'Estimate only · IBKR NAV unavailable':received;
  if($('valuation-stamp').textContent!==stamp)$('valuation-stamp').textContent=stamp;
  $('valuation-stamp').removeAttribute('title');
  const balances=Object.values(data.cash);
  const complete=balances.length>0&&balances.every(c=>c.balance!==null&&c.fx_nzd!==null);
  const cashValue=data.cash_total_nzd!=null?finite(data.cash_total_nzd):complete?balances.reduce((a,c)=>a+finite(c.balance)*finite(c.fx_nzd),0):null;
  updateValue('cash',cashValue,cashValue==null?(balances.length?'Unavailable':'Cash unavailable'):money(cashValue));
  $('leverage').textContent=data.leverage===null?'Unavailable':fmt.format(finite(data.leverage))+'×';
  const feed=data.delayed_mark_count?'Delayed':data.pnl_mark_count===data.holdings.length?'IBKR P&L':data.live_mark_count===data.holdings.length?'Streaming':'Mixed marks';
  $('auto-refresh-status').hidden=recentTradeLoading;
  $('account-mode').textContent=(data.paper?'IBKR Paper':'IBKR Live')+' · '+(estimated?'Est. Net Liq (fallback)':'IBKR Net Liq')+(data.market_session?' · '+data.market_session:'');
  $('account-mode').title=estimated?'IBKR NetLiquidation unavailable; showing a local estimate':'IBKR NetLiquidation, as reported by IBKR · '+feed;
  const tradePermission=data.manual_api_state;
  updateManualPermission();
  $('connection').textContent=tradePermission==='enabled'?'交易 API 已核实':data.default_live_recovery_pending===true?'已连接 · 正在恢复交易权限':tradePermission==='unverified'?'已连接 · 权限待核实':manualTradingAvailable?'已连接 · 交易权限待重新验证':'只读已连接';
  $('connection').classList.add('connected');
  $('connection').title=tradePermission==='enabled'?'Broker API permission verified; order preview and confirmation are still required.':tradePermission==='read_only'?'IBKR Gateway API is read-only. Orders are blocked.':'Broker order permission has not been verified.';
  if(!wasConnected&&strategyLoaded)renderStrategyStatus();
  $('gateway-help').hidden=true;gatewayButtons(true);
  const performanceKey=String(displayedNav)+'|'+date;
  if(history.portfolio.length&&lastChartNav!==performanceKey){
    lastChartNav=performanceKey;
    renderChart(true);
  }else{
    renderDailyPnl();
    if(!document.querySelector('[data-view="ranking"]').hidden)renderRanking();
  }
  const positions=displayPositions(data.holdings,lastIbkrPositionValues,performance.now());
  $('holding-count').textContent=String(positions.length);$('holding-count').hidden=false;
  const quotes=displayQuoteSessions(positions,lastPositionQuotes);
  const signature=JSON.stringify([displayedNav,positions,[...quotes.values()],history.trade_history?.cost_basis,history.trade_history?.complete_since_inception]);if(signature===holdingsSignature)return;holdingsSignature=signature;
  const table=$('holdings');
  table.classList.remove('empty');
  const keys=new Set(positions.map(p=>'position-market-value-'+String(p.conid)));
  for(const key of previousValues.keys())if(key.startsWith('position-market-value-')&&!keys.has(key))previousValues.delete(key);
  if(!positions.length){
    table.removeAttribute('role');table.removeAttribute('aria-label');
    if(table.firstElementChild?.textContent!=='No positions')table.replaceChildren(node('p','No positions','empty'));
    return;
  }
  if(!table.querySelector('.positions-head')){
    table.replaceChildren();
    const header=node('div','','positions-head');header.setAttribute('role','row');
    for(const label of ['Symbol','Value ↓','Change','Net Liq %']){const cell=node('span',label);cell.setAttribute('role','columnheader');header.append(cell);}
    table.append(header);
  }
  table.setAttribute('role','table');table.setAttribute('aria-label','Positions sorted by market value');
  // Preserve DOM identity and the browser's scroll anchor on every quote tick.
  const rows=new Map(Array.from(table.querySelectorAll('.position'),row=>[row.dataset.conid,row]));
  const wanted=new Set(positions.map(p=>String(p.conid)));
  for(const [key,row] of rows)if(!wanted.has(key)){row.remove();rows.delete(key);}
  let cursor=table.firstElementChild.nextElementSibling;
  const setText=patchText;
  for(const p of positions){
    const key=String(p.conid);
    const {value:raw,estimated:estimatedPosition}=positionValue(p);
    let row=rows.get(key);
    if(!row){
      row=node('div','','position');row.dataset.conid=key;row.setAttribute('role','row');
      const name=node('div','','position-name'),valuation=node('div','','position-valuation'),value=node('strong','','position-market-value'),change=node('strong','—','position-change'),weight=node('strong','','position-weight');
      value.id='position-market-value-'+key;
      name.append(node('strong',''),node('small','','position-quantity'),node('small','','position-quote'),node('small','','position-average-cost'),node('small','','position-effective-cost'));
      valuation.append(value,node('small','','position-last'),node('small','','position-extended-price'));
      const changes=node('div','','position-changes');changes.append(change,node('small','','position-session'),node('strong','','position-extended-change'));
      const allocation=node('div','','position-weight-group');allocation.append(weight,node('span','Return','position-return-label'),node('strong','—','position-return'));
      for(const cell of [name,valuation,changes,allocation])cell.setAttribute('role','cell');
      row.append(name,valuation,changes,allocation);
    }
    if(row!==cursor)table.insertBefore(row,cursor);
    cursor=row.nextElementSibling;
    const [name,valuation,changes,allocation]=row.children;
    const [weight,returnLabel,positionReturn]=allocation.children;
    const [change,sessionLabel,extendedChange]=changes.children;
    const [symbol,amount,quote,avgCost,effectiveCost]=name.children;
    const [value,last,extendedPrice]=valuation.children;
    const session=quotes.get(key);
    const paintChange=(el,raw)=>{
      const pct=raw==null?null:Number(raw),valid=pct!==null&&Number.isFinite(pct);
      el.dataset.direction=valid?(pct>0?'up':pct<0?'down':'flat'):'none';
      setText(el,valid?(pct>0?'+':'')+pct.toFixed(2)+'%':'—');
    };
    const priceText=price=>price!=null&&Number.isFinite(Number(price))&&Number(price)>0?p.currency+' '+quoteFmt.format(Number(price)):'—';
    paintChange(change,session.pct);
    const retainedLabel=field=>session.retained[field]?' · Last available observation '+new Date(session.retained[field]*1000).toLocaleString():'';
    change.title='Regular-session change vs previous regular close'+retainedLabel('pct');
    setText(symbol,p.symbol);
    const retainedTimes=Object.values(session.retained);
    const cacheTime=retainedTimes.length?new Date(Math.min(...retainedTimes)*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}):'';
    setText(quote,session.source+(cacheTime?' · '+cacheTime:''));
    quote.dataset.delayed=String(['Delayed','Last mark','Last quote','No quote'].includes(session.source));
    const observation=accountValuation({timestamp:p.change_timestamp??p.return_timestamp});
    quote.title=session.source+(session.quoteSource?' · '+session.quoteSource:'')+
      (retainedTimes.length?' · Cached quote; oldest retained observation '+new Date(Math.min(...retainedTimes)*1000).toLocaleString():observation.time?' · '+observation.date+' '+observation.time+' ET':'');
    setText(last,priceText(session.price));last.title='Regular session · '+last.textContent+retainedLabel('price');
    extendedPrice.hidden=sessionLabel.hidden=extendedChange.hidden=!session.extended;
    if(session.extended){
      setText(extendedPrice,priceText(session.extendedPrice));
      setText(sessionLabel,session.label);
      paintChange(extendedChange,session.extendedPct);
      extendedChange.setAttribute('aria-label',session.label+' change '+extendedChange.textContent);
      extendedChange.title=session.label+' · vs last regular close · '+(session.quoteSource||'No verified quote')+retainedLabel('extendedPct');
      extendedPrice.title=session.label+' · '+extendedPrice.textContent+retainedLabel('extendedPrice');
    }else{
      for(const el of [extendedPrice,sessionLabel,extendedChange])setText(el,'');
      extendedChange.removeAttribute('aria-label');
    }
    value.title=p.lastReported?'Last IBKR position value (NZD)':estimatedPosition?'Estimated position value (NZD)':raw===null?'Position value unavailable':'IBKR position value (NZD), as reported by IBKR';
    setText(amount,'Qty '+fmt.format(finite(p.quantity)));
    setText(avgCost,'IBKR avg '+formatTradeAmount(p.broker_avg_cost,p.currency));
    const effective=effectivePositionCost(p,history.trade_history);
    setText(effectiveCost,'Effective '+formatTradeAmount(effective?.amount,p.currency)+(effective?' · '+effective.through:''));
    effectiveCost.title=effective?'As of '+effective.through+' · (buys + fees − net sale proceeds) / remaining shares, current open cycle.':'Effective cost unavailable: complete matching execution history is required.';
    const percent=netLiqPercent(p,displayedNav);setText(weight,percent===null?'—':fmt.format(percent)+'%');
    const costReturn=positionCostReturn(p);setText(returnLabel,p.currency+' return');setText(positionReturn,pnlPercent(costReturn));positionReturn.className='position-return '+(costReturn==null?'pnl-neutral':pnlTone(costReturn));positionReturn.title='Unrealized price return vs average cost in '+p.currency+'; excludes FX, dividends and realized P&L · '+(p.return_source||'Source unavailable');
    paintValue(value,value.id,raw,(p.lastReported?'Last ':estimatedPosition?'Est. ':'')+money(raw));
  }
}
const transientBrokerErrors=new Set(['broker_upstream_unavailable','broker_disconnected','sdk_connect_failed','request_timeout','handshake_timeout','account_auth_timeout','account_download_timeout','summary_timeout','broker_identity_unverified']);
function resetRecovery(){
  recoverySince=null;recoveryStopped=false;
}
function showInterrupted(upstream){
  if(!csrf||account||$('gateway-dialog').open||document.hidden||!navigator.onLine)return;
  recoveryStopped=true;clearTimeout(poll);clearInitialAccountLoad();
  retainAccount(displayAccount?'暂时无法确认 IBKR 连接 · 旧数据':'暂时无法确认 IBKR 连接');$('connection').textContent='待确认';
  $('gateway-open').textContent='重新登录 IBKR';
  notifyConnection(upstream?'IBKR 服务器连接仍中断。本页自动检查已暂停，请稍后刷新。':'暂时无法确认 IBKR 连接，自动检查已暂停。请刷新检查，或重新登录 IBKR。');
}
function dashboardUnavailable(error){
  // A generic rejection of the read-only resident snapshot is not proof of
  // authentication loss. Explicit identity/mode/authentication failures
  // still take the distinct fail-closed path below.
  const recovering=transientBrokerErrors.has(error.code)||['dashboard_transport_unavailable','invalid_response'].includes(error.code)||[502,503,504].includes(error.status)||(residentMode&&error.code==='broker_rejected');
  if(brokerOnly)$('gateway-open').textContent='重新登录 IBKR';
  if(recovering&&residentMode){
    const initial=initialAccountSession===csrf&&!displayAccount;
    // Only completed failed reads consume a foreground recovery attempt.
    // An old server outage or an in-flight request is not evidence of logout.
    recoverySince??=Date.now();
    const upstream=error.code==='broker_upstream_unavailable';
    if(Date.now()-recoverySince>=60000){showInterrupted(upstream);return;}
    retainAccount(initial?'正在读取 IBKR 资产':'正在检查连接 · 旧数据',true);
    $('connection').textContent=initial?'正在加载':'正在检查';
    gatewayButtons(false);
    if(upstream)notifyConnection('IBKR 服务器连接中断，正在自动检查（约 60 秒）。尚未确认需要重新登录。');
    else notifyConnection(initial?'正在核实 IBKR 连接并读取资产，自动检查约 60 秒。':'暂时无法读取 IBKR 数据，正在自动检查（60 秒）。如刚在其他设备登录，可选择「重新登录 IBKR」。');
    return;
  }
  resetRecovery();clearInitialAccountLoad();
  clearAccount(recovering?'正在恢复 IBKR 连接':'IBKR 已断开连接');
  if(['reauth_required','broker_login_required'].includes(error.code)){
    notifyConnection('IBKR 会话已失效，请重新登录。');
    recoveryStopped=residentMode;
  }else notifyConnection(recovering?'IBKR 连接暂不可用，正在自动恢复。':brokerOnly?'IBKR 已断开连接，请重新登录。':error.message);
}
function loadVisibleAccountExtras(){
  if(!account?.authenticated||manualPermissionBusy||document.hidden)return;
  if(!document.querySelector('[data-view="trade"]').hidden)void loadManualOrders();
  if(!document.querySelector('[data-view="trade-history"]').hidden&&!recentTradeReport&&!recentTradeLoading)void refreshRecentTrades();
}
async function defaultLivePermission(session){
  if(!residentMode||!manualTradingAvailable||!session||session!==csrf||pageLeaving||document.hidden||manualPermissionBusy||manualTradeBusy||$('trade-dialog').open||!account?.authenticated||account.paper!==false)return;
  // Gateway settings verification is serialized with all broker account reads.
  // Keep the first complete authenticated dashboard visible, but indicate that
  // its live refresh is paused and order access is not yet verified.
  manualPermissionBusy=true;clearTimeout(poll);updateManualPermission();
  $('connection').textContent='已连接 · 正在核实交易权限';
  $('connection').title='Account values from the last verified read; trade permission and live refresh are being checked.';
  $('auto-refresh-status').hidden=true;
  $('trade-order-notice').textContent='Verifying Live API permission…';
  try{
    const result=await api('/api/manual-order/enable',{confirmation:'ENABLE LIVE MANUAL API',default:true},90000);
    if(session===csrf&&account?.paper===false&&result.manual_api_state==='enabled'){
      account.manual_api_state='enabled';$('trade-order-notice').textContent='Live API verified. No order placed.';
    }
  }catch(error){
    if(session===csrf)$('trade-order-notice').textContent=error.message;
  }finally{
    manualPermissionBusy=false;
    if(session===csrf){
      updateManualPermission();
      void refresh().then(()=>{if(session===csrf)loadVisibleAccountExtras();});
    }
  }
}
function resumeWorkspace(session,opening=false){
  if(!brokerOnly)return refresh();
  // A new visible session deserves fresh verification, regardless of old server recovery age.
  resetRecovery();
  if((residentMode&&(session.broker_submitted===false||session.broker_pending))||(!residentMode&&opening)){
    gatewayButtons(false);$('gateway-open').click();return;
  }
  gatewayButtons(false,true);
  const ownerSession=csrf;
  if(residentMode&&!account)beginInitialAccountLoad(ownerSession,'正在恢复 IBKR 连接并读取资产');
  return refresh(true,opening&&session.default_live_permission_pending===true?ownerSession:null).then(()=>{
    if(ownerSession!==csrf)return;
    if(opening&&!account&&csrf&&!document.hidden&&initialAccountSession!==csrf)$('gateway-open').click();
  });
}
async function refresh(withHistory=true,defaultPermissionSession=null){
  if(pageLeaving||!csrf||$('gateway-dialog').open||strategyReconciliation||manualPermissionBusy)return;
  if(defaultPermissionSession===csrf&&initialAccountSession===csrf)initialPermissionSession=csrf;
  if(withHistory)manualHistoryPending=true;
  // WhatIf, execution downloads and the dashboard share the broker read lane.
  // Let already-started reads report real failures, but don't enqueue new
  // background reads while either attended download owns that lane.
  if(manualPreviewSession===csrf||recentTradeLoading||refreshRunning)return;
  clearTimeout(poll);const session=csrf,generation=brokerGeneration,reconciliation=strategyReconciliationEpoch,view=viewGeneration;
  refreshRunning=true;const hadAccount=Boolean(account);
  $('workspace').dataset.loading=String(!displayAccount);
  const started=performance.now();
  try{
    const current=()=>csrf===session&&generation===brokerGeneration&&view===viewGeneration&&reconciliation===strategyReconciliationEpoch&&!strategyReconciliation&&!document.hidden&&!$('gateway-dialog').open&&navigator.onLine;
    const seq=++dashboardSeq;
    try{
      const data=await api('/api/dashboard',undefined,account?4000:30000);
      if(current()&&shouldApplySnapshot(appliedDashboardSeq,seq)){
        appliedDashboardSeq=seq;
        if(releaseUpdatePending&&!busy&&!entrySubmitting&&!brokerBusy()&&!$('flex-token').value&&!$('flex-query').matches(':focus')){
          // Reload at a safe read-only boundary, never replay a login or a write.
          pageLeaving=true;cancelReads();location.reload();return;
        }
        resetRecovery();renderAccount(data);if(actionNotice===null)notify('');else{const previous=actionNotice;notify(previous);actionNotice=previous;}
      }
    }catch(error){if(current())dashboardUnavailable(error);}
    if(!current()||recoveryStopped)return;
    if(account?.authenticated&&initialAccountSession===session){
      // Only the still-open explicit owner flow can carry this one-shot
      // grant through a transient first-download failure; never a passive
      // reload, stale session or hidden-tab polling. Subsequent recovery
      // uses the separate server-verified generation hint below.
      const restore=initialPermissionSession===session&&Date.now()-initialAccountStarted<=60000&&account.paper===false;
      clearInitialAccountLoad();
      if(restore){void defaultLivePermission(session);if(manualPermissionBusy)return;}
    }
    // The server remembers a successful explicit owner grant only in this
    // resident runtime. A fresh same-account SDK generation can advertise
    // re-verification, but the protected POST validates it again.
    if(account?.authenticated&&account.paper===false&&account.default_live_recovery_pending===true){
      void defaultLivePermission(session);if(manualPermissionBusy)return;
    }
    if(!hadAccount&&account?.authenticated)loadVisibleAccountExtras();
    const interval=history.benchmark_status==='loading'||['configured','syncing'].includes(history.flex_sync?.status)?10000:60000;
    if(csrf&&csrf===session&&manualPreviewSession!==session&&!recentTradeLoading&&(!displayAccount||account?.authenticated)&&(!initialAccountSession||account?.authenticated)&&!historyRunning&&(manualHistoryPending||Date.now()-lastHistoryRead>interval)){
      manualHistoryPending=false;historyRunning=true;renderRanking();
      // History network requests must not delay the one-second quote loop.
      void (async()=>{
        try{const epoch=historyEpoch;const data=await api('/api/history');if(csrf&&csrf===session&&epoch===historyEpoch){if(!history.portfolio.length&&data.portfolio.length&&!preferences.calendarDate){calendarDate=liveHistory(data.portfolio,valuation.nav,valuation.date,data.confirmed_through).at(-1).date.slice(0,7);calendarSelected='';}history=data;if(!document.querySelector('[data-view="trade-history"]').hidden)renderTradeHistory(history,Boolean(displayAccount));lastHistoryRead=Date.now();$('history-source').textContent='来源：'+history.source;renderChart(true);}}
        catch(error){if(current()&&account)notify(error.message);}
        finally{historyRunning=false;if(csrf===session)renderRanking();}
      })();
    }
  }finally{
    refreshRunning=false;$('workspace').dataset.loading='false';
    if(!recoveryStopped&&!pageLeaving&&csrf&&!document.hidden&&!$('gateway-dialog').open&&!strategyReconciliation&&!manualPermissionBusy&&manualPreviewSession!==csrf&&!recentTradeLoading)poll=setTimeout(()=>refresh(false),account?Math.max(0,1000-(performance.now()-started)):3000);
  }
}
async function action(fn){
  if(busy)return;busy=true;clearActionNotice();
  try{await fn();}catch(error){notifyActionError(error);}finally{busy=false;}
}
$('login-form').addEventListener('submit',event=>{event.preventDefault();action(async()=>{
  if(!entryReady||entrySubmitting||(captchaSitekey&&(ownerUnlock||ownerReauth)&&!captchaToken))return;
  entrySubmitting=true;entryControls();
  if(brokerOnly)notify(ownerUnlock||ownerReauth?'正在验证网站访问权限…':'正在连接常驻 Gateway…');
  let data;
  try{
    if(brokerOnly){
      if(ownerUnlock&&!ownerReauth){
        try{await api('/api/owner/unlock',ownerProof());}
        finally{$('password').value='';}
        ownerUnlock=false;hideCaptcha();$('password-label').hidden=true;$('password').required=false;$('password').disabled=true;$('entry-button').textContent='登录 IBKR';
      }
      const deadline=Date.now()+15000;
      for(;;){
        try{
          data=await api('/api/start',ownerReauth?ownerProof():{},15000);
          ownerReauth=false;ownerUnlock=false;hideCaptcha();$('password-label').hidden=true;$('password').required=false;$('password').disabled=true;$('entry-button').textContent='登录 IBKR';
          break;
        }
        catch(error){
          if(error.code==='owner_reauth_required'||(error.code==='tenant_capacity'&&residentMode)){
            showOwnerProof(true);$('password').focus();
            throw new Error('请验证 Rad Trader 网站访问密码以在此浏览器恢复连接；旧浏览器会话将退出，Gateway 保持运行。');
          }
          if(error.code==='owner_required'){
            showOwnerProof(Boolean(captchaSitekey&&residentMode));$('password').focus();
            throw new Error('此设备尚未授权。请使用原 Rad Trader 网站访问密码授权一次；这不是 IBKR 密码。');
          }
          if(ownerReauth)throw error;
          if(error.code!=='tenant_starting'||Date.now()>=deadline)throw error;
          notify('Gateway 尚未就绪，正在检查；无需重置');
          // Poll cheap, read-only readiness rather than burning allocation quota.
          let ready=false;
          while(Date.now()<deadline&&!ready){
            await new Promise(resolve=>setTimeout(resolve,1000));
            try{ready=(await api('/health',undefined,3000)).gateway_ready===true;}catch{}
          }
          if(!ready)throw new Error('Gateway 仍在后台启动，请稍后再试');
        }
      }
    }else data=await api('/api/login',{password:$('password').value});
  }
  catch(error){
    if(error.code==='captcha_required'){
      // A green widget only proves the client challenge, not Siteverify.
      // Retire the rejected token and show the server failure on the widget.
      hideCaptcha();$('captcha-box').hidden=false;captchaStatus(error.message,true);
    }
    throw error;
  }
  finally{entrySubmitting=false;$('password').value='';if((ownerUnlock||ownerReauth)&&captchaSitekey&&!captchaToken&&!captchaLoading&&captchaWidget!==null&&$('captcha-retry').hidden)resetCaptcha();entryControls();}
  csrf=data.csrf;$('password').value='';
  $('login-card').hidden=true;$('workspace').hidden=false;document.querySelector('[data-page="calendar"]').hidden=false;document.querySelector('[data-page="ranking"]').hidden=false;document.querySelector('[data-page="trade-history"]').hidden=false;setStrategyNavHidden(!strategiesAvailable);setTradeNavHidden(!manualTradingAvailable);$('gateway-open').hidden=false;notify('');selectPage(preferences.page||'overview');
  await resumeWorkspace(data,true);
});});
document.querySelectorAll('[data-gateway-open]').forEach(button=>button.addEventListener('click',()=>{
  if(!csrf){notify('请先登录 Rad Trader');return;}
  if($('gateway-dialog').open||(brokerOnly&&account?.authenticated===true))return;
  clearTimeout(poll);resetRecovery();clearInitialAccountLoad();clearBrokerLogin();
  if(!account&&displayAccount)clearAccount('正在重新验证 IBKR 账户',true);
  $('gateway-dialog').showModal();brokerTick();pollBrokerLogin();
}));
function rejectMismatchedAccount(){
  nextBrokerGeneration();clearBrokerFields();
  clearAccount('检测到不同的 IBKR 账户');
  brokerStep('mismatch','已阻止不同账户的数据混用。断开旧连接后，可重新选择 Paper 或实盘登录。');
}
async function checkBrokerSnapshot(generation,session){
  const active=()=>brokerCurrent(generation,session)&&brokerCanPoll();
  if(!active()||brokerSnapshotRunning===generation)return;
  clearTimeout(brokerIdentityPoll);brokerSnapshotRunning=generation;
  const fast=residentMode&&brokerPhase==='approval';
  let restoreDefaultLive=false;
  try{
    const data=await api(fast?'/api/gateway-login/ready':'/api/dashboard',undefined,30000);
    if(!active())return;
    if(fast&&data.identity_verified===true){
      beginInitialAccountLoad(session,'IBKR 已验证 · 正在读取资产');
      gatewayButtons(false,true);
      // Identity is verified already. Send a separate CSRF-protected request;
      // server accepts it only for a recent explicitly selected Live login.
      restoreDefaultLive=data.default_live_permission_pending===true;
    }else if(!fast&&data.authenticated===true){
      renderAccount(data);
    }else return;
    // The dialog-close handler clears its broker generation before starting
    // the first dashboard. Keep the explicit owner's grant only in memory
    // for that initial asset load, instead of racing the native SDK settings.
    if(restoreDefaultLive&&initialAccountSession===session)initialPermissionSession=session;
    nextBrokerGeneration();resetRecovery();$('gateway-dialog').close();notify('');
  }catch(error){
    if(!active())return;
    if(error.code==='reauth_required')pauseBrokerRecovery();
    else if(error.code==='broker_identity_changed')rejectMismatchedAccount();
    else if(brokerPhase==='restoring'&&residentMode)pauseBrokerRecovery('已有连接未能恢复，请重新登录。');
    // A missing handshake while awaiting the phone is expected. A transport
    // error cannot advance the login step or imply a push was delivered.
  }finally{
    if(brokerSnapshotRunning===generation)brokerSnapshotRunning=null;
    if(active()&&residentMode&&brokerPhase==='approval')brokerIdentityPoll=setTimeout(()=>checkBrokerSnapshot(generation,session),450);
  }
}
function verifyRestoredSession(){
  const generation=nextBrokerGeneration();
  brokerDeadline=Date.now()+30000;
  brokerStep('restoring','正在确认账户连接，尚未提交新的登录。',true);brokerTick();
  void checkBrokerSnapshot(generation,csrf);
}
async function pollBrokerLogin(){
  const session=csrf,generation=brokerGeneration;
  const active=()=>brokerCurrent(generation,session)&&brokerCanPoll();
  if(!active()||brokerPollRunning===generation)return;
  clearTimeout(brokerPoll);brokerPollRunning=generation;
  try{
    const status=await api('/api/gateway-login/status',undefined,8000);
    if(!active())return;
    if(status.state==='reauth_required'||status.can_relogin){
      pauseBrokerRecovery(status.returned_to_form?status.message:undefined);return;
    }
    if(status.check_session&&residentMode){
      verifyRestoredSession();return;
    }
    if(status.state==='login_rejected'){
      if(brokerPhase==='approval')nextBrokerGeneration();
      brokerStep('form','IBKR 未完成本次登录。请重新输入账号密码后重试；若仍失败，请稍后再试。');return;
    }
    if(status.broker_pending){
      waitForApproval(status);
    }else if(brokerPhase==='approval'&&!(residentMode&&status.can_submit)){
      // Keep waiting after an ambiguous reply. Never replay the request.
    }else if(status.can_submit){
      const message=brokerPhase==='approval'?'本次登录未确认，请重新输入账号密码。':brokerPhase==='form'?$('ibkr-login-status').textContent:status.relogin_ready?'请输入 IBKR 账号密码。':$('ibkr-username').value&&$('ibkr-password').value?'登录窗口已就绪，点击连接 IBKR。':'登录窗口已就绪，请输入账号密码。';
      brokerStep('form',message);return;
    }else{
      if(brokerPhase!=='checking')beginBrokerCheck();
      if(status.state==='unsupported_layout')loginStatus('官方登录窗口暂不兼容，未提交账号密码。');
      else if(status.state==='unavailable')loginStatus('Gateway 登录服务暂不可用，正在检查。');
      else loginStatus('正在连接 IBKR，等待登录窗口就绪…',true);
    }
    if(brokerPhase==='approval'||!residentMode)void checkBrokerSnapshot(generation,session);
  }catch(error){
    if(!active())return;
    if(error.code==='reauth_required'){pauseBrokerRecovery();return;}
    if(brokerPhase!=='approval'){
      if(brokerPhase!=='checking')beginBrokerCheck();
      loginStatus('正在连接 IBKR，暂时无法读取登录状态…',true);
    }
    if(brokerPhase==='approval'||!residentMode)void checkBrokerSnapshot(generation,session);
  }finally{
    if(brokerPollRunning===generation)brokerPollRunning=null;
    if(active())brokerPoll=setTimeout(pollBrokerLogin,brokerPhase==='approval'?(residentMode?1500:450):brokerPhase==='form'?3000:1000);
  }
}
async function resetBrokerLogin(){
  const retry=brokerPhase==='approval'&&residentMode&&Date.now()>=brokerRetryAt;
  if(!retry&&brokerPhase!=='manual')return;
  if(retry)clearBrokerFields();
  const form=$('ibkr-login-form');
  const submit=!retry&&Boolean($('ibkr-username').value&&$('ibkr-password').value);
  if(!retry&&!submit&&($('ibkr-username').value||$('ibkr-password').value)){form.reportValidity();return;}
  if(submit){void submitBrokerLogin(true);return;}
  const session=csrf,generation=nextBrokerGeneration();
  brokerStep('preparing','正在准备 IBKR 登录窗口，请勿重复点击。',true);
  try{
    const result=await api('/api/gateway-login/reset',{},180000);
    if(!brokerCurrent(generation,session))return;
    if(result.can_submit){
      brokerStep('form','请输入 IBKR 账号密码。');
    }else{
      clearBrokerFields();verifyRestoredSession();
    }
  }catch(error){
    if(!brokerCurrent(generation,session))return;
    clearBrokerFields();
    if(error.code==='broker_identity_changed'){rejectMismatchedAccount();return;}
    if(error.code==='reauth_reset_failed'){pauseBrokerRecovery('登录窗口未能启动，请稍后再试。');return;}
    // A proxy can drop a successful preparation reply. Only read status.
    beginBrokerCheck();void pollBrokerLogin();
  }
}
$('ibkr-paper').addEventListener('change',()=>{
  $('ibkr-intro').textContent=$('ibkr-paper').checked?
    'Paper Trading 模拟账户：看板与策略均显示模拟账户，Rad Trader 不保存券商密码。':
    '连接 IBKR 查看资产并管理订单，Rad Trader 不保存券商密码。';
});
$('ibkr-reset').addEventListener('click',resetBrokerLogin);
$('ibkr-retry').addEventListener('click',()=>{
  if(brokerPhase==='manual'){
    clearBrokerFields();verifyRestoredSession();
  }else if(brokerPhase==='stopped'){
    nextBrokerGeneration();beginBrokerCheck();void pollBrokerLogin();
  }else void resetBrokerLogin();
});
$('ibkr-connect').addEventListener('click',event=>{event.preventDefault();if(brokerPhase==='form')$('ibkr-login-form').requestSubmit();});
$('ibkr-login-form').addEventListener('submit',event=>{
  event.preventDefault();
  if(brokerPhase==='manual'){void resetBrokerLogin();return;}
  if(brokerPhase==='form')void submitBrokerLogin(false);
});
async function submitBrokerLogin(recover){
  if(brokerPhase!==(recover?'manual':'form')||!csrf||!$('gateway-dialog').open||document.hidden||pageLeaving)return;
  const form=$('ibkr-login-form');
  if(!form.reportValidity())return;
  const session=csrf,generation=nextBrokerGeneration();
  const body={attempt_id:crypto.randomUUID(),username:$('ibkr-username').value,password:$('ibkr-password').value,paper:$('ibkr-paper').checked};
  clearBrokerFields();brokerStep('submitting',recover?'正在准备新的 IBKR 登录窗口并提交本次登录，请勿重复输入…':'正在向 IBKR 提交本次登录…',true);
  $('gateway-auth').scrollTop=0;$('ibkr-step').focus({preventScroll:true});
  const send=async recovery=>{
    if(recovery)body.recover=true;
    return api('/api/gateway-login',body,recovery?180000:30000);
  };
  try{
    let result;
    try{result=await send(recover);}catch(error){
      // This exact server rejection occurs before any native credential
      // transfer. A stale form can safely recover within the original click.
      // Network timeouts, unknown errors and ambiguous submissions never replay.
      if(!recover&&error.code==='reauth_required'&&brokerCurrent(generation,session)&&!document.hidden&&!pageLeaving){
        recover=true;loginStatus('旧会话已失效，正在准备新的 IBKR 登录窗口…',true);
        result=await send(true);
      }else throw error;
    }
    if(!brokerCurrent(generation,session))return;
    if(result.check_session&&residentMode){verifyRestoredSession();}
    else if(result.submitted!==false&&['awaiting_confirmation','uncertain'].includes(result.state)){
      waitForApproval(result);
    }else if(result.state==='login_rejected'||result.state==='rate_limited'){
      brokerStep('form',result.state==='login_rejected'?'IBKR 未完成本次登录。请重新输入账号密码后重试。':'登录过于频繁，请稍后重试。');
    }else{
      // The backend explicitly confirms no credentials were sent. Preserve
      // the draft only in this visible form so it need not be typed again.
      if(result.submitted===false&&!document.hidden&&!pageLeaving){
        $('ibkr-username').value=body.username;$('ibkr-password').value=body.password;
      }
      beginBrokerCheck();loginStatus('窗口尚未就绪，未提交登录。正在检查。',true);
    }
  }catch(error){
    if(!brokerCurrent(generation,session))return;
    if(error.code==='reauth_required'||error.code==='reauth_reset_failed')pauseBrokerRecovery('IBKR 登录窗口准备失败，请稍后重试。');
    else if(error.code==='broker_identity_changed')rejectMismatchedAccount();
    else if(error.code==='already_connected'||error.code==='reauth_not_required')verifyRestoredSession();
    else if(error.status>=400&&error.status<500)brokerStep('form',error.message);
    else waitForApproval({uncertain:true});
  }finally{
    delete body.username;delete body.password;
    if(brokerCurrent(generation,session)&&brokerCanPoll()&&brokerPhase!=='form'){
      if(brokerPhase==='approval')void checkBrokerSnapshot(generation,session);
      brokerPoll=setTimeout(pollBrokerLogin,residentMode&&brokerPhase==='approval'?1500:0);
    }
  }
}
function resumeBrokerDialog(){
  if(!brokerCanPoll())return;
  brokerTick();
  if(brokerPhase==='approval'||brokerPhase==='restoring')void checkBrokerSnapshot(brokerGeneration,csrf);
  if(brokerPhase!=='restoring')void pollBrokerLogin();
}
$('gateway-advanced').addEventListener('toggle',()=>{
  const active=!brokerOnly&&$('gateway-advanced').open&&$('gateway-dialog').open&&Boolean(csrf);
  $('gateway-frame').hidden=!active;$('gateway-frame').src=active?$('gateway-login').getAttribute('href'):'about:blank';
});
$('gateway-close').addEventListener('click',()=>$('gateway-dialog').close());
$('gateway-finish').addEventListener('click',()=>$('gateway-dialog').close());
$('gateway-dialog').addEventListener('cancel',event=>{if(brokerBusy())event.preventDefault();});
$('gateway-dialog').addEventListener('close',()=>{
  clearBrokerLogin();
  if(csrf&&!document.hidden&&navigator.onLine)refresh();
});
$('refresh').addEventListener('click',()=>action(async()=>{
  const btn=$('refresh');btn.setAttribute('aria-busy','true');
  motion(btn,[{opacity:.55},{opacity:1}],{duration:260});
  try{resetRecovery();await refresh();}finally{btn.removeAttribute('aria-busy');}
}));
$('diagnose').addEventListener('click',()=>action(async()=>{
  const result=await api('/api/diagnostics');
  const messages={
    broker_not_configured:'数据源尚未配置，没有使用示例账户或余额。',
    broker_authentication_required:'请先登录或重新验证 IBKR 网关。',
    gateway_unavailable:'网关尚未登录或连接暂不可用。请打开网关验证入口。',
    broker_session_ready:'账户读取连接已就绪；行情权限及数据新鲜度单独显示。',
    account_base_currency_mismatch:'目标账户的基币不是 NZD，暂不能展示统一估值。',
    selected_account_mismatch:'当前账户无法唯一识别，请核对网关登录。',
    broker_transport_failed:'连接暂不可用，请稍后重新验证网关。'
  };
  $('diagnostics-output').textContent=messages[result.code]||'数据读取检查未通过。';
}));
$('flex-form').addEventListener('submit',event=>{event.preventDefault();action(async()=>{
  const token=$('flex-token'),query=$('flex-query');
  try{const body=token.value?{token:token.value,query:query.value}:{retry:true};const result=await api('/api/history/sync',body);history.flex_sync=result;lastHistoryRead=0;renderChart();}
  catch(error){$('flex-status').textContent=error.message;}finally{token.value='';}
});});
$('flex-disable').addEventListener('click',()=>action(async()=>{try{history.flex_sync=await api('/api/history/sync',{disable:true});$('flex-status').textContent='已关闭自动同步，保留已核实历史。';lastHistoryRead=0;}catch(error){$('flex-status').textContent=error.message;}}));
$('logout').addEventListener('click',()=>action(async()=>{
  const result=await api('/api/logout',{},15000);clearPrivate();
  if(result.broker_retained){showOwnerProof(true);notify('网页已锁定；IBKR 后台连接保持运行。');}
  else notify('已安全退出');
}));
function disconnectBroker(){return action(async()=>{
  if(!confirm('断开 IBKR 将结束券商连接，后台策略也无法执行，直到重新验证 IBKR。继续？'))return;
  await api('/api/disconnect',{},120000);clearPrivate();ownerReauth=false;ownerUnlock=false;hideCaptcha();$('password-label').hidden=true;$('password').disabled=true;$('password').required=false;$('entry-button').textContent='登录 IBKR';notify('已断开 IBKR；后台预热登录窗口。');
});}
$('disconnect-ibkr').addEventListener('click',disconnectBroker);
$('ibkr-switch-account').addEventListener('click',disconnectBroker);
function performancePoints(){
  const {date,nav}=valuation;
  return {date,all:liveHistory(history.portfolio,nav,date,history.confirmed_through)};
}
function renderChart(keepSelection=false) {
  const selectedDate=keepSelection?(selectedChartDate||(!$('crosshair').hasAttribute('hidden')?plotted[selectedPoint]?.date:null)):null;
  renderDailyPnl();if(!keepSelection||!document.querySelector('[data-view="calendar"]').hidden)renderCalendar();
  if(!document.querySelector('[data-view="ranking"]').hidden)renderRanking();
  const selector=$('benchmark');
  // Preserve option nodes and selection while polling; replacing the select's
  // options during an interaction can race with native/mobile selection.
  if(!selector.options.length){
    selector.add(new Option('No Benchmark',''));
    for(const [id,label]of Object.entries(benchmarkNames))selector.add(new Option(label,id));
  }
  for(const option of selector.options){
    const missing=Boolean(option.value&&!history.benchmarks.some(b=>b.id===option.value));
    option.disabled=missing;
    if(option.value){
      const label=benchmarkNames[option.value];
      const status=history.benchmark_status==='loading'?'loading':'data unavailable';
      const text=missing?label+' · '+status:label;
      if(option.textContent!==text)option.textContent=text;
    }
  }
  const desired=preferences.benchmark??selector.value;
  selector.value=Array.from(selector.options).some(o=>o.value===desired&&!o.disabled)?desired:'';
  const selected=selector.value;
  patchHidden($('flex-form'),!history.sync_enabled||!history.flex_sync);
  const sync=history.flex_sync||{},labels={not_configured:'尚未配置自动同步',configured:'等待同步',syncing:'正在同步',ready:'自动同步正常',failed:'同步失败'};
  const saved=Boolean(sync.query_id),token=$('flex-token'),query=$('flex-query');
  token.required=!saved;token.placeholder=saved?'已保存，无需重填':'Flex Token';
  if(saved&&!query.value)query.value=sync.query_id;
  $('flex-form').querySelector('button[type=submit]').textContent=saved?'立即同步 / 更新授权':'启用自动同步';
  const failures={flex_1012:'Token 已过期',flex_1015:'Token 或 Query ID 无效',report_validation:'IBKR 报表缺少所需数据或校验失败',network_or_storage:'连接或存储错误'};
  patchText($('flex-status'),(labels[sync.status]||'')+(saved?' · 设置已保存':'')+(sync.last_success?' · 最近成功 '+new Date(sync.last_success*1000).toLocaleString('en-NZ'):'')+(sync.error_code?' · '+(failures[sync.error_code]||'IBKR 返回错误')+' ('+sync.error_code+')':''));
  patchText($('flex-guide'),history.mode==='PAPER'?
    'Paper 账户需要自己的 Flex Token 与 Query ID：在 Paper Client Portal 的 Performance & Reports → Flex Queries 创建 Activity Flex Query（包含 Change in NAV 全部字段及其余历史 section），再生成 Token 填在这里。实盘的 Token 不能用于 Paper。P&L Calendar 与 Ranking 按全部历史计算并每日自动更新。':
    '设置只需填写一次。Activity Flex Query 需包含 Change in NAV 全部字段，P&L Calendar 与 Ranking 才能按全部历史对账。历史每日自动更新，失败时可立即重试；关闭同步会删除授权。');
  const {all}=performancePoints(),points=range(all,currentRange),inception=currentRange==='ALL'&&history.inception===true,profit=gain(points,inception),officialTwr=history.twr_intervals||[],twrResult=twr(points,inception,officialTwr);
  const provisional=points.at(-1)?.provisional===true;
  const statementOnly=Boolean(history.portfolio.length&&!provisional);
  const partialAll=currentRange==='ALL'&&!inception&&points.length>0;
  patchText($('performance-title'),inception?'Investment P&L — Since Inception':partialAll?'Investment P&L — Available History':'Investment P&L');
  updateValue('profit',profit?.amount,profit?money(profit.amount):'—');patchAttr($('profit'),'class','profit'+(profit?profit.amount>=0?' positive':' negative':''));
  const percent=profit?.percent??null;
  updateValue('profit-return',percent,pnlPercent(percent));
  patchAttr($('profit-return'),'class','profit-return'+(percent==null?'':percent>=0?' positive':' negative'));
  const twrSourceLabel=source=>source==='official'?'IBKR confirmed TWR':source==='mixed'?'TWR (IBKR + estimated links)':'TWR (estimated)';
  patchText($('profit-summary'),'Capital return · Details');
  patchText($('profit-flow-label'),inception?'Net deposits':partialAll?'Partial net flows':'Net flows');
  patchText($('profit-flow'),profit?money(profit.deposits):'—');
  const profitFreshness=!profit?'Unavailable':partialAll?(provisional?'Partial · Estimate':'Partial history'):provisional?'Intraday estimate':'Confirmed';
  if($('profit-freshness').textContent!==profitFreshness)patchText($('profit-freshness'),profitFreshness);
  patchText($('profit-detail'),profit?`${partialAll?'Observed net cash flows (not lifetime net deposits)':'Net Deposits & Withdrawals'} ${privacyMode?'(hidden)':money(profit.deposits)} · ${profit.start} — ${profit.end}${provisional?' · Intraday (cash flows pending)':''}${partialAll?' · Lifetime net deposits unverified':''}${statementOnly?' · Last confirmed statement':''} · Capital return = Investment P&L / (opening NAV + net cash flows)${twrResult?' · '+twrSourceLabel(twrResult.source)+' '+pnlPercent(twrResult.percent)+' through '+twrResult.end+(twrResult.provisional?' (intraday estimate)':''):''}${twrResult?.confirmedPercent!=null&&twrResult.provisional?' · '+twrSourceLabel(twrResult.confirmedSource)+' through '+twrResult.confirmedEnd+': '+pnlPercent(twrResult.confirmedPercent):''}${twrResult?.approximate?' · Estimated multi-day cash flow timing':''}${twrResult?.restarted?' · TWR restarted after invalid capital':''}`:'No performance data');
  const benchmark=history.benchmarks.find(b=>b.id===selected),levels=benchmark?benchmarkNzd(benchmark):[],shared=benchmark?comparison(points,levels,officialTwr):[];
  indexOnly=Boolean(benchmark&&points.length<2);
  plotted=indexOnly?indexCurve(range(levels,currentRange)):shared.length?shared:twrCurve(points,inception,officialTwr);selectedPoint=0;
  const comparisonReturn=benchmark?benchmarkSummary(indexOnly?plotted:shared,indexOnly,provisional?points.at(-1).date:null):null;
  const signedPercent=n=>pnlPercent(n);
  patchHidden($('benchmark-summary'),!benchmark);
  patchText($('benchmark-summary-name'),benchmark?benchmarkNames[selected]:'Benchmark');
  patchText($('benchmark-return'),signedPercent(comparisonReturn?.benchmark));
  const headline=!indexOnly?benchmarkHeadline(shared,comparisonReturn):null;
  patchText($('matched-portfolio-return'),signedPercent(headline?.portfolio));
  patchText($('benchmark-portfolio-name'),headline?.provisional?'Portfolio · live TWR (est.)':'Portfolio · TWR');
  patchHidden($('matched-portfolio-metric'),indexOnly);
  patchText($('benchmark-summary-period'),headline?.extendsMatched
    ?`Portfolio through ${headline.date}${headline.provisional?' · Intraday estimate (cash flows pending)':''} · NZD TWR. ${comparisonReturn?`Matched ${comparisonReturn.start} — ${comparisonReturn.end}: Portfolio ${signedPercent(comparisonReturn.portfolio)} · ${twrSourceLabel(comparisonReturn.portfolioSource)}; benchmark ${signedPercent(comparisonReturn.benchmark)}.`:'No matched benchmark data.'}`
    :comparisonReturn
    ?`${comparisonReturn.start} — ${comparisonReturn.end} · ${indexOnly?'Index only · no portfolio history':'Matched dates · NZD time-weighted return (TWR) · '+twrSourceLabel(comparisonReturn.portfolioSource)}${comparisonReturn.restarted?' · Restarted after invalid capital':''}`
    :(levels.length?'Insufficient matched data':'NZD benchmark data unavailable'));
  patchText($('benchmark-freshness'),!benchmark?'':headline?.extendsMatched
    ?(headline.provisional?'Portfolio estimate':'Portfolio newer')+' · Benchmark '+(comparisonReturn?.end||'unavailable')
    :comparisonReturn?(indexOnly?'Index only':'Matched · NZD TWR'):'No matched data');
  patchHidden($('benchmark-summary-period'),!benchmark);
  patchText($('portfolio-label'),'Portfolio · TWR');
  patchText($('benchmark-label'),benchmark?'Benchmark · NZD TWR':'Benchmark');
  patchHidden($('benchmark-label').parentElement,!benchmark);
  const values=plotted.flatMap(p=>[p.value,p.benchmark]).filter(Number.isFinite),bounds=[Math.min(0,...values),Math.max(0,...values)];
  patchAttr($('portfolio-path'),'d',indexOnly?'':path(plotted,'value',900,300,bounds));
  patchAttr($('benchmark-path'),'d',indexOnly?path(plotted,'value',900,300,bounds):shared.length?path(plotted,'benchmark',900,300,bounds):'');
  patchHidden($('chart-empty'),plotted.filter(p=>p.value!==undefined||p.benchmark!==undefined).length>1);
  const cursor=selectedDate?plotted.findIndex(p=>p.date===selectedDate):-1;
  if(cursor>=0)showPoint(cursor/Math.max(1,plotted.length-1));
  else{patchHidden($('crosshair'),true);patchText($('chart-tooltip'),'Touch chart to view returns');}
  patchText($('chart-dates'),plotted.length?`${plotted[0].date} — ${plotted.at(-1).date}${benchmark&&!shared.length&&!indexOnly?' · Benchmark unavailable':shared.at(-1)?.provisional?' · Portfolio estimate (cash flows pending)':''}${benchmark?' · '+benchmark.source+' · '+(benchmark.method==='TOTAL_RETURN_NZD'||['dax','nzx50'].includes(benchmark.id)?'Published return index (includes dividends)':'Price index (excludes dividends)')+(benchmark.fx_source?' · FX: '+benchmark.fx_source:''):''}`:'');
  patchText($('chart-period'),plotted.length?`${plotted[0].date} – ${plotted.at(-1).date}${benchmark&&!shared.length&&!indexOnly?' · Benchmark unavailable':shared.at(-1)?.provisional?' · Estimate':''}`:'');
  patchAttr($('chart'),'tabindex','0');
}
function showPoint(fraction){const p=nearest(plotted,fraction);if(!p)return;selectedPoint=plotted.indexOf(p);selectedChartDate=p.date;patchText($('chart-tooltip'),`${p.date} · ${indexOnly?'Benchmark':'Portfolio'} ${p.value===undefined?'—':fmt.format(p.value)+'%'}${p.benchmark===undefined?'':` · Benchmark ${fmt.format(p.benchmark)}%`}`);const x=20+selectedPoint*860/Math.max(1,plotted.length-1);patchAttr($('crosshair'),'x1',x);patchAttr($('crosshair'),'x2',x);patchHidden($('crosshair'),false);}
$('chart').addEventListener('pointerdown',event=>{keyboardChartNav=false;$('chart').setPointerCapture(event.pointerId);const r=$('chart').getBoundingClientRect();showPoint(((event.clientX-r.left)/r.width*900-20)/860);});
let lastPointer=null,keyboardChartNav=false;
$('chart').addEventListener('pointermove',event=>{if(keyboardChartNav){if(!lastPointer){lastPointer=[event.clientX,event.clientY];return;}if(Math.abs(lastPointer[0]-event.clientX)<=10&&Math.abs(lastPointer[1]-event.clientY)<=10)return;keyboardChartNav=false;}lastPointer=[event.clientX,event.clientY];if(event.pointerType==='mouse'||event.buttons){const r=$('chart').getBoundingClientRect();showPoint(((event.clientX-r.left)/r.width*900-20)/860);}});
$('chart').addEventListener('keydown',event=>{if(['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();keyboardChartNav=true;lastPointer=null;const current=plotted.findIndex(p=>p.date===selectedChartDate);const base=current>=0?current:selectedPoint;showPoint((base+(event.key==='ArrowRight'?1:-1))/Math.max(1,plotted.length-1));}});
$('benchmark').addEventListener('change',()=>{remember('benchmark',$('benchmark').value);renderChart();reveal($('chart'));});
document.querySelectorAll('[data-range]').forEach(button=>button.addEventListener('click',()=>{currentRange=button.dataset.range;remember('range',currentRange);document.querySelectorAll('[data-range]').forEach(b=>{b.classList.toggle('selected',b===button);b.setAttribute('aria-pressed',String(b===button));});renderChart();reveal($('chart'));}));

addEventListener('offline',()=>{clearTimeout(poll);resetRecovery();retainAccount('网络离线 · 旧数据');strategyOffline=true;renderStrategyStatus();notify(displayAccount?'离线状态，保留上次读取的数据':'离线状态，暂无账户数据');});
addEventListener('online',()=>{resetRecovery();strategyOffline=false;renderStrategyStatus();if(csrf){if($('gateway-dialog').open)resumeBrokerDialog();else{refresh(false);if(!document.querySelector('[data-view="strategies"]').hidden)void loadStrategies();}}});
document.addEventListener('visibilitychange',()=>{
  clearTimeout(poll);stopBrokerTimers();
  if(document.hidden){
    ++viewGeneration;resetRecovery();clearBrokerFields();if(displayAccount)retainAccount('正在检查连接 · 旧数据',true);
  }else if(csrf){
    if($('gateway-dialog').open)resumeBrokerDialog();
    else{
      resetRecovery();
      if(residentMode&&!displayAccount&&initialAccountSession!==csrf)beginInitialAccountLoad(csrf,'正在恢复 IBKR 连接并读取资产');
      refresh(false);if(!document.querySelector('[data-view="strategies"]').hidden)void loadStrategies();
    }
  }
});

let calendarView=preferences.calendarView||'month',calendarMetric=preferences.calendarMetric||'both',calendarDate=preferences.calendarDate||'',calendarSelected=preferences.calendarSelected||'';
const monthLabel=(key)=>new Intl.DateTimeFormat('en-NZ',{month:'short',year:'numeric',timeZone:'UTC'}).format(new Date(key+'-01T00:00:00Z'));
const sign=(n)=>n>0?'+':n<0?'−':'';
const pnlTone=n=>n>0?'pnl-positive':n<0?'pnl-negative':'pnl-neutral';
const pnlMoney=(n,compact=false)=>n==null?'—':sign(n)+(compact?new Intl.NumberFormat('en-NZ',{notation:'compact',maximumFractionDigits:2}).format(Math.abs(n)):new Intl.NumberFormat('en-NZ',{minimumFractionDigits:2,maximumFractionDigits:2}).format(Math.abs(n)));
const percentFormat=new Intl.NumberFormat('en-NZ',{minimumFractionDigits:2,maximumFractionDigits:2,useGrouping:false});
const pnlPercent=n=>n==null?'—':sign(n)+percentFormat.format(Math.abs(n))+'%';
function strategyMoney(value,currency){
  if(value==null||!Number.isFinite(Number(value)))return'—';
  return currency+' '+new Intl.NumberFormat('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}).format(Number(value));
}
const strategyStatusNames={DISABLED:'Disabled',ENABLED:'Enabled',PAUSED:'Paused',HALTED:'Halted',ARCHIVED:'Archived'};
function strategyHistoryRow(label,value,extra=''){
  const row=node('div','','strategy-history-row');row.append(node('span',label),node('strong',value));
  if(extra)row.append(node('small',extra));return row;
}
async function showStrategyHistory(item,kind,card,actions){
  const data=await api('/api/strategies/'+item.id+'/'+kind),panel=node('div','','strategy-history');
  if(!data.history.length)panel.append(node('p','No '+kind+' recorded.','footnote'));
  for(const entry of data.history){
    if(kind==='orders')panel.append(strategyHistoryRow(
      entry.trading_date+' · '+entry.action,
      entry.status+' · '+entry.filled_quantity+'/'+entry.quantity
    ));
    else if(kind==='fills')panel.append(strategyHistoryRow(
      entry.action+' '+entry.quantity+' '+entry.symbol,
      strategyMoney(Number(entry.price)*Number(entry.quantity),entry.currency),
      'Fee '+strategyMoney(entry.commission,entry.currency)+' · '+new Date(Number(entry.executed_at)*1000).toLocaleString()
    ));
    else panel.append(strategyHistoryRow(
      entry.event.replaceAll('_',' '),
      entry.details.action||entry.details.global_halt?'Updated':'Recorded',
      JSON.stringify(entry.details)
    ));
  }
  const previous=card.querySelector('.strategy-history');if(previous)previous.replaceWith(panel);else card.insertBefore(panel,actions);
}
async function showStrategyPerformance(item,card,actions){
  const data=await api('/api/strategies/'+item.id+'/performance'),panel=node('div','','strategy-history');
  if(!card.isConnected||!strategyRows.includes(item))return;
  const current=data.current;
  if(Number(item.position.quantity)!==Number(data.position.quantity)||
      Number(item.cash_balance)!==Number(current.cash_balance)||
      Number(item.net_allocated_capital)!==Number(current.net_allocated_capital)||
      item.position.conid!==data.position.conid){
    await loadStrategies();
    throw new Error('Strategy changed. Review the refreshed position before requesting a new valuation.');
  }
  item.valuation=data.verified_mark?current:null;
  renderStrategyFigures();
  for(const [label,value] of [
    ['Strategy Equity',strategyMoney(current.equity,item.currency)],
    ['Net P&L',strategyMoney(current.net_pnl,item.currency)],
    ['Capital Return',current.capital_return===null?'N/A':pnlPercent(current.capital_return)],
    ['Position Value',strategyMoney(current.position_market_value,item.currency)],
    ['Valuation Source',data.verified_mark?'Verified bid · '+new Date(Number(current.as_of)*1000).toLocaleString():'Cash ledger · flat position']
  ])panel.append(strategyHistoryRow(label,value));
  if(data.history.length){
    const values=data.history.map(point=>Number(point.equity));
    const low=Math.min(...values),high=Math.max(...values),span=high-low||1;
    const points=values.map((value,index)=>`${20+560*index/Math.max(1,values.length-1)},${95-75*(value-low)/span}`);
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 600 110');svg.setAttribute('role','img');
    svg.setAttribute('aria-label','Strategy equity snapshots over time');
    const path=document.createElementNS(svg.namespaceURI,'polyline');
    path.setAttribute('points',points.join(' '));path.setAttribute('fill','none');
    path.setAttribute('stroke','currentColor');path.setAttribute('stroke-width','3');
    svg.append(path);panel.append(svg);
    panel.append(node('p',data.history[0].snapshot_date+' — '+data.history[data.history.length-1].snapshot_date+
      ' · '+data.history.length+' daily snapshot(s)','footnote'));
  }
  const previous=card.querySelector('.strategy-history');if(previous)previous.replaceWith(panel);else card.insertBefore(panel,actions);
}
async function downloadStrategyCSV(item){
  const response=await fetch('/api/strategies/'+item.id+'/export.csv',{
    credentials:'same-origin',headers:{'X-CSRF-Token':csrf}
  });
  if(!response.ok){
    let message='CSV export failed';
    try{message=(await response.json()).error||message;}catch{}
    throw new Error(message);
  }
  const url=URL.createObjectURL(await response.blob()),link=node('a','');
  link.href=url;link.download=item.symbol.toLowerCase()+'-strategy.csv';
  document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
// A slow report download or refresh must never swallow a stop request.
async function stopAction(fn){
  clearActionNotice();
  try{await fn();}catch(error){notifyActionError(error);}
}
function strategyLifecycle(item,actionName){
  const labels={START:'Enable',ENABLE:'Enable',PAUSE:'Pause',RESUME:'Resume',HALT:'Stop',DISABLE:'Disable'};
  const run=actionName==='HALT'?stopAction:action;
  return run(async()=>{
    if(actionName!=='HALT'&&!canChangeStrategy())return;
    if(actionName==='START'){
      if(!account||Boolean(account.paper)!==(strategyMode==='PAPER'))return;
      if(!confirm('Enable '+item.name+' in '+strategyMode+'? Only this strategy will be started after IBKR checks pass.'))return;
      await reconcileStrategyStart(item);
      return;
    }
    if(!confirm(labels[actionName]+' '+item.name+'?'))return;
    await api('/api/strategies/'+item.id+'/lifecycle',{action:actionName});
    await loadStrategies();
  });
}
function canChangeStrategy(){
  return strategyLoaded&&!strategyLoading&&!strategyOffline&&!strategyLoadError&&!strategyReconciliation;
}
function protectStrategyControls(){
  const disabled=!canChangeStrategy();
  for(const button of document.querySelectorAll('#strategy-list button:not(.danger), #strategy-safety button:not(.danger), #strategy-form [type="submit"], #strategy-capital-form [type="submit"]')){
    if(button.dataset.blocked===undefined)button.dataset.blocked=String(button.disabled);
    button.disabled=disabled||button.dataset.blocked==='true'||(button.dataset.requiresAccount==='true'&&(!account||Boolean(account.paper)!==(strategyMode==='PAPER')));
  }
}
function renderStrategyStatus(){
  protectStrategyControls();
  const el=$('strategy-status');if(!el)return;
  $('strategy-list').setAttribute('aria-busy',strategyLoading?'true':'false');
  const saved=strategyRows.filter(item=>item.status!=='ARCHIVED').length;
  $('strategy-add').disabled=!canChangeStrategy()||saved>=10;
  const loadedAt=strategyUpdatedAt?strategyUpdatedAt.toLocaleTimeString('en-NZ'):'';
  let message='';
  if(strategyReconciliation)message='Reconciling IBKR orders and positions. Please wait; no new changes can be made.';
  else if(strategyLoading)message=strategyLoaded?'Refreshing strategies…':'Loading strategies…';
  else if(strategyOffline)message=strategyLoaded?
    'Offline — showing strategies last loaded at '+loadedAt+'. They may be stale; changes are unavailable until you reconnect.':
    'Offline — strategies cannot be loaded until you reconnect.';
  else if(strategyLoadError)message=strategyLoaded?
    "Couldn't refresh strategies ("+strategyLoadError+'). Showing data last loaded at '+loadedAt+'; it may be stale.':
    "Couldn't load strategies: "+strategyLoadError;
  else if(strategyLoaded)message='Last updated '+loadedAt+'.';
  el.replaceChildren();el.hidden=!message;
  el.classList.toggle('strategy-status-error',!strategyLoading&&Boolean(strategyOffline||strategyLoadError));
  if(!message)return;
  el.append(node('span',message));
  if(!strategyLoading&&(strategyLoadError||strategyOffline)){
    const retry=node('button','Retry','secondary');retry.type='button';retry.disabled=strategyOffline;
    retry.addEventListener('click',()=>void loadStrategies());el.append(retry);
  }
}
function renderStrategyFigures(){
  clearTimeout(strategyExpiry);
  const rows=strategyRows.filter(r=>r.status!=='ARCHIVED');
  const now=Date.now()/1000;
  const {byId,currency,capital,equity,pnl,percent,expires,unpriced}=strategyFigures(rows,now);
  $('strategy-total-capital').textContent=rows.length&&!currency?'Multiple currencies':strategyMoney(capital,currency);
  $('strategy-total-equity').textContent=strategyMoney(equity,currency);
  $('strategy-total-pnl').textContent=strategyMoney(pnl,currency);
  $('strategy-combined-return').textContent=percent===null?'N/A':pnlPercent(percent);
  const note=$('strategy-valuation-note');
  note.hidden=!unpriced;
  note.textContent=unpriced?'Open positions need a current bid. Open Details → Performance for each unpriced strategy.':'';
  for(const el of document.querySelectorAll('[data-capital-return]')){
    const value=byId.get(el.dataset.capitalReturn);
    el.textContent=value==null?'N/A':pnlPercent(value);
  }
  if(expires!==null)strategyExpiry=setTimeout(renderStrategyFigures,Math.ceil((expires-now)*1000)+1);
}
function globalHaltNote(control){
  const reasons={not_armed:"Not yet armed",manual_stop:"Emergency Stop requested by owner",reconciliation_error:"IBKR reconciliation failed",broker_disconnected:"IBKR connection was lost",gateway_api_read_only:"IB Gateway API is read-only; order reconciliation unavailable",broker_connection_failed:"IBKR connection could not be established",reconciliation_mismatch:"Broker orders / executions could not be reconciled",open_orders_mismatch:"Unrecognized broker open orders",position_mismatch:"Broker position does not match strategy ledger",contract_mismatch:"Broker contract does not match strategy position",submission_unknown:"Order acknowledgement was uncertain",leverage_limit:"Cash / capital limit exceeded"};
  const reason=Object.hasOwn(reasons,control.halt_reason)?reasons[control.halt_reason]:"Unknown (reason not recorded)";
  const time=Number.isFinite(control.halted_at)?new Date(control.halted_at*1000).toLocaleString("en-NZ"):"";
  return "Stop reason: "+reason+(time?" · First stopped "+time:"");
}
function renderStrategies(){
  renderStrategyStatus();
  $('strategy-eyebrow').textContent=!strategyLoaded?'EXECUTION STATUS UNVERIFIED':strategyMode+' · INDEPENDENT CAPITAL · '+(strategyExecutionEnabled?'EXECUTION CONFIGURED':'EXECUTION DEFAULT OFF');
  const rows=strategyRows.filter(item=>item.status!=='ARCHIVED');
  $('strategy-count').textContent=rows.length+' / 10 Strategies';
  $('strategy-active-count').textContent=String(rows.filter(item=>['ENABLED','PAUSED','HALTED'].includes(item.status)).length);
  const safety=$('strategy-safety');safety.replaceChildren();
  if(!strategyLoaded){
    // Execution state is unknown until the first successful load; never
    // present the default as a verified "not configured" fact.
    safety.hidden=!strategyLoadError&&!strategyOffline;
    if(!safety.hidden){
      safety.append(node('strong','Strategy status unavailable.'));
      safety.append(node('p','Execution state could not be verified. No strategy changes can be made until strategies load successfully.','footnote'));
    }
  }else if(!strategyExecutionEnabled){
    safety.hidden=false;safety.append(node('strong',(strategyMode==='LIVE'?'LIVE':'PAPER')+' execution is not configured.'));
    if(strategyControl.global_halt)safety.append(node("p",globalHaltNote(strategyControl),"footnote"));
    if(strategyControl.alert)safety.append(node('p','⚠ '+strategyControl.alert+' Strategies are halted; enable a strategy after resolving the issue.','footnote'));
    safety.append(node('p','No orders can be submitted.','footnote'));
  }else if(strategyControl.global_halt){
    safety.hidden=false;safety.append(node('strong','Global emergency stop is active.'));
    if(strategyControl.global_halt)safety.append(node("p",globalHaltNote(strategyControl),"footnote"));
    if(strategyControl.alert)safety.append(node('p','⚠ '+strategyControl.alert+' Strategies are halted (exits remain eligible); enable a strategy after resolving the issue.','footnote'));
    safety.append(node('p','New entries blocked; exits remain eligible.','footnote'));
    safety.append(node('p','Enable an individual strategy after resolving the reason above.','footnote'));
  }else{
    safety.hidden=false;safety.append(node('strong',(strategyMode==='LIVE'?'LIVE':'PAPER')+' strategy execution is armed.'));
  }
  if(strategyLoaded&&strategyRecovering&&!strategyControl.global_halt)safety.append(node('p','IBKR connection recovering. No new orders until reconciliation succeeds.','footnote'));
  if(strategyLoaded){
    const stop=node('button','Stop All Strategies','danger');stop.type='button';
    stop.addEventListener('click',()=>stopAction(async()=>{
      if(!confirm('Stop all '+strategyMode+' strategies? Configurations and existing positions will be retained.'))return;
      await api('/api/strategy-control',{halted:true},60000);
      await loadStrategies();
    }));
    safety.append(stop);
  }
  const list=$('strategy-list');
  const expanded=new Set([...list.querySelectorAll('details[open]')].map(el=>el.dataset.strategyId));
  list.replaceChildren();
  if(!rows.length){
    const text=!strategyLoaded&&strategyLoading?'Loading strategies…':
      !strategyLoaded&&(strategyLoadError||strategyOffline)?'Strategies are unavailable right now. Use Retry above once the connection is restored.':
      'No strategies saved yet. Add one to configure a disabled '+(strategyMode==='LIVE'?'LIVE':'PAPER')+' strategy.';
    list.append(node('p',text,'empty'));renderStrategyFigures();protectStrategyControls();return;
  }
  for(const item of rows){
    const card=node('article','','card strategy-card');
    const heading=node('div','','strategy-heading');
    const title=node('div');title.append(node('h2',item.name),node('p',item.type+' Strategy · '+item.exchange,'strategy-symbol'));
    heading.append(title,node('span',strategyStatusNames[item.status]||item.status,'strategy-state'));
    card.append(heading);
    const ticker=node('p',item.symbol+' · '+item.currency,'strategy-symbol');card.append(ticker);
    const returnLine=node('div','','strategy-return');
    const returnValue=node('strong','N/A');
    returnValue.dataset.capitalReturn=item.id;
    returnLine.append(node('span','Capital Return'),returnValue);
    card.append(returnLine);
    const details=node('dl');
    for(const [label,value] of [
      ['Net Allocated Capital',strategyMoney(item.net_allocated_capital??item.allocated_capital,item.currency)],
      ['Strategy Cash',strategyMoney(item.cash_balance,item.currency)],
      ['Current Position',Number(item.position?.quantity||0)>0?Number(item.position.quantity)+' shares · avg '+strategyMoney(item.position.average_cost,item.currency):'Flat'],
      ['Realized P&L',strategyMoney(item.position?.realized_pnl,item.currency)],
      ['Total Fees',strategyMoney(item.position?.total_fees,item.currency)]
    ]){const row=node('div');row.append(node('dt',label),node('dd',value));details.append(row);}
    const more=node('details','','strategy-more');
    more.dataset.strategyId=item.id;
    more.open=expanded.has(String(item.id));
    more.append(node('summary','详情 · More'),details,node('p',strategyExecutionEnabled?'Fills are reconciled from IBKR; unrealized position value is unavailable until a verified mark is recorded.':'No broker orders are enabled. Strategy cash is an internal ledger only.','footnote'));
    card.append(more);
    const actions=node('div','','strategy-actions');
    const capitalButton=node('button','Capital','secondary');capitalButton.type='button';capitalButton.addEventListener('click',()=>openStrategyCapital(item));
    capitalButton.disabled=item.status!=='DISABLED';
    const historyButton=node('button','Capital History','secondary');historyButton.type='button';historyButton.addEventListener('click',()=>action(async()=>{
      const data=await api('/api/strategies/'+item.id+'/capital-events');
      const panel=node('div','','strategy-history');
      if(!data.events.length)panel.append(node('p','No capital events recorded.','footnote'));
      for(const entry of data.events){
        const row=node('div','','strategy-history-row');
        row.append(node('span',entry.type.replaceAll('_',' ')),node('strong',strategyMoney(entry.amount,item.currency)));
        if(entry.transfer_id)row.append(node('small','Transfer '+entry.transfer_id));
        panel.append(row);
      }
      const previous=card.querySelector('.strategy-history');if(previous)previous.replaceWith(panel);else card.insertBefore(panel,actions);
    }));
    const edit=node('button','Edit','secondary');edit.type='button';edit.addEventListener('click',()=>openStrategyEditor(item));
    edit.disabled=item.status!=='DISABLED';
    const archive=node('button','Archive','secondary');archive.type='button';archive.addEventListener('click',()=>action(async()=>{
      if(!confirm('Archive '+item.name+'? Historical strategy records will be retained.'))return;
      await api('/api/strategies/'+item.id+'/archive',{});
      await loadStrategies();
    }));
    archive.disabled=item.status!=='DISABLED';
    const orderHistory=node('button','Orders','secondary');orderHistory.type='button';orderHistory.addEventListener('click',()=>action(()=>showStrategyHistory(item,'orders',card,actions)));
    const fills=node('button','Fills','secondary');fills.type='button';fills.addEventListener('click',()=>action(()=>showStrategyHistory(item,'fills',card,actions)));
    const audit=node('button','Audit','secondary');audit.type='button';audit.addEventListener('click',()=>action(()=>showStrategyHistory(item,'audit',card,actions)));
    const performance=node('button','Performance','secondary');performance.type='button';performance.addEventListener('click',()=>action(()=>showStrategyPerformance(item,card,actions)));
    const exportButton=node('button','CSV Export','secondary');exportButton.type='button';exportButton.addEventListener('click',()=>action(()=>downloadStrategyCSV(item)));
    const secondary=node('div','','strategy-actions');
    secondary.append(capitalButton,historyButton,orderHistory,fills,audit,performance,exportButton,edit,archive);
    more.append(secondary);
    const armed=strategyExecutionEnabled;
    if(armed&&['DISABLED','PAUSED','HALTED'].includes(item.status)){const enable=node('button','Enable','secondary');enable.type='button';enable.dataset.requiresAccount='true';enable.addEventListener('click',()=>strategyLifecycle(item,'START'));actions.append(enable);}
    if(item.status==='ENABLED'){const pause=node('button','Pause','secondary');pause.type='button';pause.addEventListener('click',()=>strategyLifecycle(item,'PAUSE'));const halt=node('button','Stop','danger');halt.type='button';halt.addEventListener('click',()=>strategyLifecycle(item,'HALT'));actions.append(pause,halt);}
    if(item.status==='PAUSED'||item.status==='HALTED'){
      const disable=node('button','Disable','secondary');disable.type='button';disable.addEventListener('click',()=>strategyLifecycle(item,'DISABLE'));actions.append(disable);
    }
    card.append(actions);list.append(card);
  }
  renderStrategyFigures();
  protectStrategyControls();
}
async function loadStrategies(){
  if(!csrf||!strategiesAvailable)return;
  if(strategyRequest){strategyReloadPending=true;return;}
  strategyRequest=true;const epoch=strategyEpoch;
  do{
    strategyReloadPending=false;
    strategyLoading=true;strategyLoadError='';
    if(strategyLoaded)renderStrategyStatus();else renderStrategies();
    try{
      const data=await api('/api/strategies');
      if(epoch!==strategyEpoch||!csrf)return;
      if(!Array.isArray(data.strategies)||!['LIVE','PAPER'].includes(data.mode)||
          typeof data.control?.global_halt!=='boolean'||typeof data.execution_enabled!=='boolean'||
          data.strategies.some(row=>row.trading_mode!==data.mode)||
          (accountPaper!==null&&(data.mode==='PAPER')!==accountPaper))throw new Error('策略与登录账户不匹配');
      strategyFigures(data.strategies,Date.now()/1000);
      strategyRows=data.strategies;
      strategyControl=data.control||{global_halt:true};
      strategyExecutionEnabled=data.execution_enabled===true;strategyRecovering=data.execution_recovering===true;strategyMode=data.mode==='LIVE'?'LIVE':'PAPER';
      strategyLoaded=true;strategyUpdatedAt=new Date();strategyOffline=!navigator.onLine;
      strategyLoading=false;renderStrategies();
    }catch(error){
      if(epoch!==strategyEpoch||!csrf)return;
      // Keep previously loaded rows visible, marked stale by the status
      // line, instead of replacing them with a bare error.
      strategyLoading=false;strategyLoadError=error.message;
      renderStrategies();notify(error.message);
    }
  }while(strategyReloadPending&&csrf&&epoch===strategyEpoch);
  if(epoch===strategyEpoch){strategyRequest=false;strategyLoading=false;renderStrategyStatus();}
}
async function reconcileStrategyStart(item){
  // An intentional broker round trip may hold the SDK lock longer than the
  // dashboard's four-second polling timeout. A pending reconciliation is
  // neither proof of connectivity nor evidence of a disconnected account.
  const session=csrf,epoch=strategyEpoch;
  strategyReconciliation=true;strategyReconciliationEpoch++;clearTimeout(poll);
  $('connection').textContent='正在核对';$('connection').classList.remove('connected');
  renderStrategyStatus();
  let failure=null;
  try{
    await api('/api/strategies/'+item.id+'/lifecycle',{action:'START'},60000);
  }catch(error){
    failure=error.code==='request_timeout'?new Error('Strategy enable result not confirmed. Check the current status; do not submit again.'):error;
  }finally{
    try{if(csrf===session&&epoch===strategyEpoch)await loadStrategies();}
    finally{
      strategyReconciliation=false;
      if(csrf===session&&epoch===strategyEpoch){
        renderStrategyStatus();
        $('connection').textContent='正在检查';
      }
      if(csrf&&!document.hidden)void refresh(false);
    }
  }
  if(failure)throw failure;
}

function openStrategyEditor(item=null){
  $('strategy-id').value=item?.id||'';
  $('strategy-name').value=item?.name||'';
  $('strategy-symbol').value=item?.symbol||'MU';
  $('strategy-currency').value=item?.currency||'USD';
  $('strategy-exchange').value=item?.exchange||'AUTO';
  $('strategy-capital').value=item?.allocated_capital||'1000';
  $('strategy-capital').disabled=Boolean(item);
  const options=$('strategy-options');
  options.open=false;
  options.hidden=strategyMode!=='PAPER';
  options.dataset.mode=strategyMode;
  for(const input of $('strategy-weekdays').querySelectorAll('input')){
    input.checked=item?.trading_days?.includes(input.value)??true;
  }
  $('strategy-weekend').checked=item?.hold_over_weekend??true;
  $('strategy-reinvest').checked=item?.reinvest_profits??false;
  $('strategy-day-error').hidden=true;
  $('strategy-dialog-title').textContent=item?'Edit Strategy':'Add Strategy';
  $('strategy-dialog-eyebrow').textContent=(strategyMode==='LIVE'?'LIVE TRADING':'PAPER TRADING')+' · DISABLED BY DEFAULT';
  $('strategy-save').textContent=item?'Save Changes':'Save Strategy';
  $('strategy-dialog').showModal();
  $('strategy-name').focus();
}
function openStrategyCapital(item){
  $('strategy-capital-id').value=item.id;
  $('strategy-capital-amount').value='';
  const target=$('strategy-capital-target');
  const peers=strategyRows.filter(row=>row.id!==item.id&&row.currency===item.currency&&row.status==='DISABLED');
  target.replaceChildren(...peers
    .map(row=>{const option=node('option',row.name+' · '+row.symbol);option.value=row.id;return option;}));
  $('strategy-capital-type').querySelector('option[value="TRANSFER"]').disabled=!peers.length;
  $('strategy-capital-type').value='ALLOCATION';
  $('strategy-capital-target-row').hidden=true;
  $('strategy-capital-dialog').showModal();
  $('strategy-capital-amount').focus();
}
$('strategy-options').addEventListener('change',()=>{$('strategy-day-error').hidden=true;});
function strategyConfigFromForm(){
  const options=$('strategy-options');
  if(!strategyMode||options.dataset.mode!==strategyMode)throw new Error('Account mode changed. Reopen the strategy.');
  const days=Array.from($('strategy-weekdays').querySelectorAll('input:checked'),input=>input.value);
  const weekend=$('strategy-weekend').checked;
  if(strategyMode==='PAPER'&&!days.some(day=>weekend||day!=='FRIDAY')){
    options.open=true;
    const error=$('strategy-day-error');
    error.textContent=days.length?'Choose another entry day or allow weekend holding.':'Select at least one entry day.';
    error.hidden=false;
    $('strategy-weekdays').querySelector('input').focus();
    return null;
  }
  return {
    name:$('strategy-name').value.trim(),
    symbol:$('strategy-symbol').value.trim().toUpperCase(),
    currency:$('strategy-currency').value.trim().toUpperCase(),
    exchange:$('strategy-exchange').value.trim().toUpperCase(),
    allocated_capital:$('strategy-capital').value,
    type:'OVERNIGHT',entry_order:'MOC',exit_order:'MOO',
    trading_days:days,reinvest_profits:$('strategy-reinvest').checked,
    hold_over_weekend:weekend,allow_margin:false,
    trading_mode:strategyMode,enabled:false
  };
}
function selectPage(page){
  if((page==='strategies'&&!strategiesAvailable)||(page==='trade'&&!manualTradingAvailable))page='overview';
  const previous=document.querySelector('[data-page][aria-current="page"]')?.dataset.page;
  document.querySelectorAll('[data-view]').forEach(el=>el.hidden=el.dataset.view!==page);
  document.querySelectorAll('[data-page]').forEach(el=>{el.classList.remove('pnl-positive','pnl-negative');if(el.dataset.page===page)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');});
  $('page-label').textContent=page==='trade'?'TRADING':page==='strategies'?'TRADING STRATEGIES':page==='overview'?'OVERVIEW':'ANALYSIS';
  if($('wuxia-page-title'))$('wuxia-page-title').textContent=({overview:'江湖账',calendar:'盈亏历',ranking:'风云榜',trade:'交易', 'trade-history':'交易录',strategies:'策略'})[page]||'江湖账';
  $('page-title').textContent=page==='calendar'?'P&L Calendar':page==='ranking'?'P&L Ranking':page==='trade'?'Trade':page==='trade-history'?'Trade History':page==='strategies'?'Trading Strategies':'Portfolio';
  if(page==='calendar')renderCalendar();
  if(page==='ranking')renderRanking();
  if(page==='trade-history'){renderTradeHistory(history,Boolean(displayAccount));if(account&&!recentTradeReport&&!recentTradeLoading)void refreshRecentTrades();}
  if(page==='strategies')void loadStrategies();
  if(page==='trade')void loadManualOrders();
  if(previous!==page){
    if(previous==='trade'&&$('trade-dialog').open)closeManualTicket();
    const view=document.querySelector('[data-view="'+page+'"]');
    reveal($('page-title'));
    if(view)Array.from(view.querySelectorAll('.card')).slice(0,5).forEach((card,i)=>reveal(card,Math.min(i*55,220)));
  }
}
// Manual order interaction is user-initiated only. No timer submits orders.
let manualPermissionBusy=false;
function updateManualPermission(){
  $('trade-new').disabled=manualPermissionBusy||!account?.authenticated||(residentMode&&account.paper===false&&account.manual_api_state!=='enabled');
  $('trade-refresh').disabled=manualPermissionBusy;
  // Use the latest authenticated dashboard evidence, not the last order-list
  // poll. Paper's existing attended Preview is a no-order permission check.
  if(account?.authenticated&&account.paper===true){
    const label='PAPER · simulated · '+(account.manual_api_state==='enabled'?'Manual API verified':'Verify API with Preview (no order)');
    const mode=$('trade-mode');if(mode.textContent!==label)mode.textContent=label;
  }
}
let manualPreview=null,manualTradeBusy=false,manualPreviewSession=null,manualEpoch=0,manualListEpoch=0,manualOrdersLoading=false,manualSelectedOrder=null,manualEditOrder=null,manualReplacement=null;
let declinedEdit=null;
function invalidateManualPreview(){
  declinedEdit=null;
  manualEpoch++;manualPreview=null;$('trade-submit').disabled=true;$('trade-preview-panel').hidden=true;
}
function clearManualTrade(){
  manualListEpoch++;manualSelectedOrder=manualEditOrder=null;closeManualTicket();$('trade-message').textContent='';$('trade-order-notice').textContent='';$('trade-detail-values').replaceChildren();$('trade-order-detail').hidden=true;$('trade-form').hidden=false;$('trade-dialog-mode').textContent='';
  $('trade-orders-list').textContent='No orders loaded';$('trade-monitor').textContent='Order status not verified';
  $('trade-form').reset();updateTradeInputs();
}
function closeManualTicket(){
  manualReplacement=null;invalidateManualPreview();
  if($('trade-dialog').open)$('trade-dialog').close();
}
function openManualTicket(row=null){
  if(privacyMode||manualTradeBusy||manualPermissionBusy||!manualTradingAvailable||!csrf||!account?.authenticated)return;
  if(!row&&residentMode&&account.paper===false&&account.manual_api_state!=='enabled')return;
  invalidateManualPreview();
  manualSelectedOrder=row;manualEditOrder=null;
  for(const id of ['trade-symbol','trade-side','trade-type','trade-session','trade-tif'])$(id).disabled=false;
  $('trade-preview').textContent='Preview (no order)';$('trade-preview').disabled=false;
  $('trade-dialog-title').textContent=row?'Order details':'New order';
  $('trade-dialog-mode').textContent=account?.authenticated?(account.paper?'PAPER · simulated':'LIVE · real money'):'Verify IBKR account';
  $('trade-message').textContent='';
  $('trade-form').hidden=Boolean(row);
  $('trade-order-detail').hidden=!row;
  if(row){
    const display=manualOrderDisplay(row),details=$('trade-detail-values');details.replaceChildren();
    const price=row.type==='MKT'?'Market':row.price?[row.currency,row.price].filter(Boolean).join(' '):'—';
    for(const [key,value] of [['Ticker',row.symbol],['Side',row.side],['Shares',row.quantity],['Filled',row.filled_verified!==true?'Unverified':row.filled],['Order type',row.type],['Price',price],['Session',display.session],['Duration',row.tif==='GTC'?'Good Till Cancelled':row.tif==='DAY'?'Day':row.tif],['Market window',display.market],['Submission time',manualOrderTimeLabel(row)],['Broker status',display.status]])
      details.append(node('dt',key),node('dd',String(value??'—')));
    $('trade-edit').hidden=row.editable!==true&&row.replaceable!==true;
    $('trade-replace-check').hidden=true;
    $('trade-detail-cancel').hidden=row.cancellable!==true;
    $('trade-detail-note').textContent=row.replaceable?'Edit price, shares, order type, session or duration. If replacement is needed, cancellation is confirmed before a new preview.':row.editable?'Edit shares or limit price; changes require a fresh preview and confirmation.':
      row.cancellable?'This order can be cancelled but is not currently editable.':
      row.session_eligibility==='ended'?'This order is closed.':'Edit/cancel unavailable for this order. Manage it in the originating IBKR client.';
  }else{
    $('trade-form').reset();updateTradeInputs();
  }
  if(!$('trade-dialog').open)$('trade-dialog').showModal();
}
$('trade-new').addEventListener('click',()=>openManualTicket());
$('trade-edit').addEventListener('click',event=>{
  const row=manualSelectedOrder;if(!event.isTrusted||!row||!(row.editable===true||row.replaceable===true)||manualTradeBusy||manualPermissionBusy||manualReplacement)return;
  manualEditOrder=row;invalidateManualPreview();
  $('trade-dialog-title').textContent='Edit order';$('trade-order-detail').hidden=true;$('trade-form').hidden=false;
  $('trade-symbol').value=row.symbol;$('trade-side').value=row.side;$('trade-quantity').value=row.quantity;
  $('trade-type').value=row.type;$('trade-price').value=row.price;$('trade-session').value=row.session;$('trade-tif').value=row.tif;
  for(const id of ['trade-symbol','trade-side'])$(id).disabled=true;
  for(const id of ['trade-type','trade-session','trade-tif'])$(id).disabled=row.replaceable!==true;
  updateTradeInputs();$('trade-dialog-title').setAttribute('tabindex','-1');$('trade-dialog-title').focus({preventScroll:true});
});
// A single editor chooses the existing, safe broker path. A field change itself
// never sends a cancellation, amendment or replacement.
function manualEditRoute(original,draft){
  if(!original)return 'new';
  const changedRouting=['type','session','tif'].some(key=>original[key]!==draft[key]);
  const changedSize=Number(original.quantity)!==Number(draft.quantity);
  const changedPrice=draft.type==='LMT'&&Number(original.price)!==Number(draft.price);
  if(!changedRouting&&!changedSize&&!changedPrice)return 'unchanged';
  if(original.session!==draft.session)return original.replaceable===true?'replace':'blocked';
  if(declinedEdit?.row===original&&declinedEdit.draft===JSON.stringify(draft))return 'replace';
  return original.editable===true?'amend':'blocked';
}
function updateManualEditAction(){
  const button=$('trade-preview'),route=manualEditRoute(manualEditOrder,manualTicket());
  button.textContent=route==='replace'?'Cancel original & review replacement':route==='new'?'Preview (no order)':'Preview changes';
  button.disabled=manualTradeBusy||route==='unchanged'||route==='blocked';
  if(route==='amend')$('trade-session-note').textContent+=' Preview a change to the original order. IBKR may decline. No automatic cancellation.';
  if(route==='replace')$('trade-session-note').textContent+=(declinedEdit?' IBKR declined this edit.':' A different trading session requires a new order.')+' Cancel only if you want to replace it. Preview and confirm the new order separately.';
}
// A replacement is only a prefilled *new* ticket, not an order. Never open it
// until a fresh broker/journal receipt confirms cancellation with zero fills.
function checkReplacement(data){
  const pending=manualReplacement;
  if(!pending?.requested||pending.session!==csrf||pending.epoch!==manualListEpoch||pending.paper!==data.paper||
     String(manualSelectedOrder?.id)!==String(pending.row.id)||!$('trade-dialog').open||$('trade-order-detail').hidden||!account?.authenticated||document.hidden)return;
  const original=pending.row;
  const matches=(data.orders||[]).filter(row=>String(row.replacement_for)===String(original.id)&&
    row.symbol===original.symbol&&row.side===original.side&&row.currency===original.currency&&Number(row.quantity)===Number(original.quantity));
  if(matches.length!==1){$('trade-message').textContent='Waiting for verified cancellation. No replacement has been sent.';return;}
  if(matches[0].replacement_status!=='ready'){
    manualReplacement=null;$('trade-replace-check').hidden=true;$('trade-message').textContent='Original order closed, but zero fills could not be verified. Check IBKR before placing a new order.';return;
  }
  if(manualTradeBusy||manualPermissionBusy||(residentMode&&account.paper===false&&account.manual_api_state!=='enabled'))return;
  const draft=pending.draft;
  manualReplacement=null;openManualTicket();
  $('trade-dialog-title').textContent='Replacement order';
  $('trade-symbol').value=draft.symbol;$('trade-side').value=draft.side;$('trade-quantity').value=draft.quantity;
  $('trade-type').value=draft.type;$('trade-price').value=draft.price??'';$('trade-session').value=draft.session;$('trade-tif').value=draft.tif;
  updateTradeInputs();$('trade-message').textContent='Original cancelled with zero fills. Review, preview and confirm the replacement. No new order has been submitted.';
  $('trade-order-notice').textContent='Original cancelled. Replacement is a draft only.';
}
$('trade-replace-check').addEventListener('click',event=>{if(event.isTrusted&&manualReplacement)void loadManualOrders();});
$('trade-detail-cancel').addEventListener('click',event=>{
  if(event.isTrusted&&manualSelectedOrder?.cancellable)void cancelManualOrder(manualSelectedOrder,Boolean(account?.paper));
});
async function cancelManualOrder(row,paper,replacement=null){
  if(replacement&&(!row.replaceable||manualReplacement||manualTradeBusy||!csrf||!account?.authenticated||Boolean(account.paper)!==paper||
      replacement.symbol!==row.symbol||replacement.side!==row.side||manualEditRoute(row,replacement)!=='replace'))return;
  if(!confirm(replacement?'Cancel the original '+(paper?'Paper':'LIVE — REAL MONEY')+' order '+row.side+' '+row.quantity+' '+row.symbol+'?\nReplacement draft: '+replacement.side+' '+replacement.quantity+' '+replacement.symbol+' '+(replacement.type==='LMT'?'Limit '+replacement.price:'Market')+' · '+replacement.session+' · '+replacement.tif+'.\nCancellation may lose queue priority. The replacement opens only after IBKR confirms zero fills. No new order is submitted automatically.':'Cancel '+(paper?'Paper':'Live')+' order '+row.symbol+'?'))return;
  const requestSession=csrf,requestEpoch=manualListEpoch;
  await action(async()=>{
    const guard=!replacement?{}:declinedEdit?{replacement_token:declinedEdit.token}:{session_change:replacement.session};
    if(replacement){
      manualReplacement={row,paper,session:requestSession,epoch:requestEpoch,draft:replacement};
      invalidateManualPreview();$('trade-form').hidden=true;$('trade-order-detail').hidden=false;
      $('trade-dialog-title').textContent='Awaiting cancellation';
      for(const id of ['trade-edit','trade-detail-cancel'])$(id).hidden=true;
      $('trade-replace-check').hidden=false;
      $('trade-message').textContent='Requesting cancellation of the original order…';
    }
    try{
    const result=await api('/api/manual-order/cancel',{order_id:row.id,confirmation:paper?'CANCEL PAPER ORDER':'CANCEL LIVE ORDER',...guard},60000);
    if(requestSession===csrf&&requestEpoch===manualListEpoch){
      $('trade-order-notice').textContent=result.status;
      if(replacement&&manualReplacement?.row===row)manualReplacement.requested=true;
      if(!replacement&&$('trade-dialog').open)closeManualTicket();
      await loadManualOrders();
    }
  }catch(error){
    if(requestSession!==csrf||requestEpoch!==manualListEpoch)return;
    $('trade-order-notice').textContent=error.message;
    $('trade-message').textContent=error.message;
    if(replacement&&manualReplacement?.row===row){
      manualReplacement=null;$('trade-replace-check').hidden=true;
      $('trade-dialog-title').textContent='Check original order';
      $('trade-message').textContent+=' No replacement opened. Check IBKR before taking further action.';
      await loadManualOrders();
    }
  }});
}

$('trade-close').addEventListener('click',()=>closeManualTicket());
$('trade-dialog').addEventListener('cancel',()=>invalidateManualPreview());
$('trade-dialog').addEventListener('close',()=>{manualReplacement=null;invalidateManualPreview();});

function updateTradeInputs(){
  const market=$('trade-type').value==='MKT';
  $('trade-price-field').hidden=market;$('trade-price').required=!market;$('trade-price').disabled=market;
  for(const opt of $('trade-session').options)opt.disabled=market&&opt.value!=='REGULAR';
  if(market)$('trade-session').value='REGULAR';
  const all=$('trade-session').value==='ALL_DAY';
  $('trade-tif').querySelector('option[value="GTC"]').disabled=all;if(all)$('trade-tif').value='DAY';
  $('trade-session-note').textContent=market?'Market fills may differ. Margin buys require a verified live quote and credit.':'Limit caps price. Margin requires verified credit. No short selling.';
  updateManualEditAction();
}
function manualTicket(){
  return {symbol:$('trade-symbol').value.trim().toUpperCase(),side:$('trade-side').value,
          quantity:$('trade-quantity').value,type:$('trade-type').value,
          price:$('trade-type').value==='LMT'?$('trade-price').value:null,
          session:$('trade-session').value,tif:$('trade-tif').value};
}
// The broker supplies all risk values. Missing evidence is never displayed as zero.
function manualMoney(value,currency){
  if(value===null||value===undefined||value===''||!Number.isFinite(Number(value)))return 'Not verified';
  return (currency?currency+' ':'')+fmt.format(Number(value));
}
function manualDebtRows(data){
  const rows=data.borrowing_evidence==='verified'&&data.borrowing?.currencies;
  return Array.isArray(rows)?rows.filter(row=>row.currency===data.currency||[row.current_loan,row.pending_loan,row.after_loan,row.additional_loan].some(value=>Number(value)>0)).sort((a,b)=>Number(b.currency===data.currency)-Number(a.currency===data.currency)):[];
}
function manualDebtText(data){
  const rows=manualDebtRows(data);
  if(!rows.length)return 'Estimated borrowing: not verified';
  return rows.map(row=>row.currency+' loan estimate: '+manualMoney(row.current_loan,row.currency)+' current · '+manualMoney(row.pending_loan,row.currency)+' pending · '+manualMoney(row.after_loan,row.currency)+' after · '+manualMoney(row.additional_loan,row.currency)+' additional').join('\n');
}
function renderManualBorrowing(data){
  const target=$('trade-borrowing');target.replaceChildren();
  target.dataset.financing=data.financing||'unverified';
  const rows=manualDebtRows(data);
  const title=node('div','','trade-finance-heading');
  title.append(node('h4','Estimated loan after trade'),node('span',data.borrowing_evidence==='verified'&&rows.length?'Verified balances':'Not verified','trade-finance-evidence'));target.append(title);
  if(!rows.length){
    target.append(node('strong','Not verified','trade-debt-amount'),node('p','IBKR loan estimate is unavailable.','footnote'));
    return;
  }
  for(const row of rows){
    const box=node('div','','trade-debt-currency');
    box.append(node('strong',manualMoney(row.after_loan,row.currency),'trade-debt-amount'));
    const details=node('dl','','trade-debt-details');
    for(const [key,value] of [['Current loan',row.current_loan],['With pending orders',row.pending_loan],['Additional loan',row.additional_loan]]){
      const cell=node('div','');cell.append(node('dt',key),node('dd',manualMoney(value,row.currency)));details.append(cell);
    }
    box.append(details);target.append(box);
  }
  if(rows.some(row=>row.currency!=='NZD'))target.append(node('p','Estimated total NZD equivalent: '+manualMoney(data.borrowing.after_nzd,'NZD'),'trade-debt-total'));
  target.append(node('p','Conservative estimate from native cash balances, pending buys and fee reserve; not a guaranteed settled balance. Interest not included.','footnote'));
}
function renderManualMargin(data){
  const target=$('trade-margin-impact');target.replaceChildren();
  const rows=[['initial_margin','Initial margin'],['maintenance_margin','Maintenance margin'],['equity_with_loan','Equity with loan'],['available_funds','Est. available funds'],['excess_liquidity','Est. maintenance cushion']];
  target.append(node('h4','IBKR margin impact'));
  if(!data.margin){
    target.append(node('p','Broker margin data not returned or unverified. IBKR makes the final trading decision.','footnote'));return;
  }
  if(data.margin_evidence!=='verified')target.append(node('p',data.margin_credit==='insufficient'?'Estimated broker margin credit is insufficient. Cash-funded orders do not rely on credit.':'Margin credit is not verified. IBKR makes the final decision; this is not approval.','footnote'));
  const makeMatrix=(value,caption)=>{
    const table=node('table','','trade-margin-matrix');
    table.append(node('caption',caption+' · '+data.margin.currency));
    const header=node('thead',''),line=node('tr','');
    for(const label of ['Metric','Current','Change','Post-trade']){const th=node('th',label);th.scope='col';line.append(th);}
    header.append(line);table.append(header);
    const body=node('tbody','');
    for(const [key,label] of rows){
      const tr=node('tr',''),head=node('th',label);head.scope='row';tr.append(head);
      for(const period of ['current','change','after']){
        const number=value[key]?.[period],cell=node('td',manualMoney(number,''));
        if(period==='after')cell.className='trade-margin-after';
        if(period==='after'&&['available_funds','excess_liquidity'].includes(key)&&Number(number)<0)cell.classList.add('trade-negative');
        tr.append(cell);
      }
      body.append(tr);
    }
    table.append(body);return table;
  };
  target.append(makeMatrix(data.margin,'Broker preview'));
  target.append(node('p','Estimated available funds = equity with loan less initial margin. Maintenance cushion is estimated using '+(data.margin.maintenance_cushion_basis==='conservative_nav_or_equity'?'the lower of NAV and equity with loan':'equity with loan (NAV not verified)')+' less maintenance margin; not a guaranteed IBKR excess-liquidity value.','footnote'));
  if(data.margin.outside_rth){
    const outside=node('details','','trade-margin-outside');
    outside.open=data.order.session!=='REGULAR';
    outside.append(node('summary','Outside regular hours'),makeMatrix(data.margin.outside_rth,'Outside-hours margin'));target.append(outside);
  }else if(data.order.session!=='REGULAR')target.append(node('p','Outside-hours margin matrix not returned.','footnote'));
}
function renderManualPreview(data){
  const list=$('trade-preview-values');list.replaceChildren();
  const fmtVal=(value,currency=data.currency)=>manualMoney(value,currency);
  const summary=$('trade-preview-summary');summary.replaceChildren();
  const identity=node('div','','trade-review-identity'),side=node('span',data.order.side,'trade-side '+data.order.side.toLowerCase());
  identity.append(side,node('strong',data.order.quantity+' '+data.order.symbol),node('small',(data.order.type==='LMT'?'Limit '+data.currency+' '+data.order.price:'Market')+' · '+data.order.session.replaceAll('_',' ')+' · '+data.order.tif));
  const tiles=node('div','','trade-review-tiles');
  for(const [label,value] of [['Estimated order value',fmtVal(data.notional)],['Projected leverage',data.projected_leverage==null?'Not verified':Number(data.projected_leverage).toFixed(3)+'×']]){
    const tile=node('div','');tile.append(node('small',label),node('strong',value));tiles.append(tile);
  }
  if(data.amend&&data.original){
    const old=data.original;
    identity.append(node('small','Original: '+old.quantity+' × '+(old.type==='LMT'?'Limit '+old.price:'Market')+' · '+old.session.replaceAll('_',' ')+' · '+old.tif));
  }
  summary.append(identity,tiles);
  const status=$('trade-preview-status');status.dataset.state=data.allowed&&data.token?'ready':'blocked';
  status.textContent=data.allowed&&data.token?(data.financing==='margin'?'Margin verified':data.financing==='unverified'||data.would_use_leverage?'Broker decision pending':'Ready to confirm'):(data.margin_credit==='insufficient'?'Insufficient margin':'Blocked');
  renderManualBorrowing(data);renderManualMargin(data);
  const risk=$('trade-margin-warning'),leveraged=data.financing==='margin'||data.would_use_leverage===true||manualDebtRows(data).some(row=>Number(row.after_loan)>0);
  risk.hidden=!leveraged&&data.financing!=='unverified';
  risk.textContent=leveraged?'Margin risk: borrowing incurs interest and magnifies losses; IBKR can liquidate positions if requirements change.'+(data.margin_credit==='unverified'?' Margin credit not verified; IBKR makes the final decision.':'')+(data.account_capability==='unknown'?' Account type unverified.':''):'Financing is unverified; IBKR makes the final decision.';
  for(const [label,value] of [
    ['Order value source',data.price_source==='delayed'?'Delayed quote':data.order.type==='LMT'?'Limit price':'Broker quote'],
    [data.fee_source==='broker_upper_bound'?'IBKR estimated commission · upper bound':'IBKR estimated commission',fmtVal(data.estimated_fee,data.fee_currency)],
    ['Cash fee reserve',fmtVal(data.fee_reserve,data.fee_currency)],[(data.paper&&data.settled_cash_source==='paper_cash_balance')?'Available simulated Paper cash':'Available settlement cash',fmtVal(data.cash_available)],
    ['Estimated cash after',fmtVal(data.cash_after_estimate)],
    ['Available long shares',data.available_shares??'Not verified'],
  ])list.append(node('dt',label),node('dd',String(value)));
  $('trade-preview-panel').hidden=false;
  $('trade-preview-blockers').dataset.state=data.allowed?'ready':'blocked';
  $('trade-preview-blockers').textContent=data.allowed?'WhatIf preview only — no order placed. Valid for up to 30 seconds; submission rechecks order and cash evidence; IBKR decides whether to accept.':(data.blockers||[]).join(' · ');
  if(data.paper&&(data.settled_cash_source==='paper_cash_balance'||data.fee_cash_source==='paper_cash_balance'))$('trade-preview-blockers').textContent+=' · Paper simulator: IBKR did not provide settlement fields; uses its verified native cash only. Cash-funded Live orders require verified settlement cash; native trade-date balances estimate borrowing; IBKR decides final credit.';
  if(data.price_source==='delayed')$('trade-preview-blockers').textContent+=' · Delayed broker quote: actual market fill price can differ.';
  $('trade-submit').disabled=!data.allowed||!data.token;
  $('trade-submit').dataset.financing=data.financing||'unverified';
  $('trade-submit').textContent=(data.amend?'Confirm changes · ':'Submit ')+(data.paper?'Paper':'Live')+(data.amend?'':' order');
  $('trade-preview-title').focus({preventScroll:true});$('trade-preview-title').scrollIntoView({block:'start',behavior:'auto'});
}
async function loadManualOrders(){
  if(!manualTradingAvailable||!csrf||!account?.authenticated||manualOrdersLoading||manualPermissionBusy)return;
  manualOrdersLoading=true;
  updateManualPermission();
  if(account.paper!==true){
    const permission=account.manual_api_state;
    $('trade-mode').textContent='LIVE · real money · '+(permission==='enabled'?'Manual API verified':permission==='read_only'?'Trading unavailable':'Permission not verified');
  }
  const session=csrf,epoch=manualListEpoch;
  try{
    const data=await api('/api/manual-order/orders',undefined,30000);
    if(session!==csrf||epoch!==manualListEpoch||(account&&typeof data.paper==='boolean'&&Boolean(account.paper)!==data.paper))return;
    const list=$('trade-orders-list');list.replaceChildren();
    const monitor=data.monitor;
    const labels={not_observed:'Order not yet observed by IBKR; do not resubmit',duplicate_reference:'Duplicate broker references; check IBKR',identity_mismatch:'Order identity mismatch; check IBKR',quantity_mismatch:'Order quantity mismatch; check IBKR',fill_mismatch:'Fill count mismatch; check IBKR',status_unconfirmed:'Order acknowledgement not confirmed',cancel_pending:'Cancellation awaiting broker confirmation',amend_pending:'Edit awaiting broker confirmation',amend_mismatch:'Order edit differs from expected; check IBKR',terminal_fill_unverified:'Order closed; final fill count unavailable',terminal_conflict:'Terminal order status conflict; check IBKR',fill_unverified:'Fill count not verified',monitor_limit:'Too many unresolved orders; check IBKR',broker_unavailable:'IBKR order status unavailable; do not repeat ambiguous actions'};
    const status=monitor?.state==='verified'?'Checked':monitor?.state==='attention'?'Attention required': 'Order status unavailable';
    const stamp=monitor?.checked_at?new Date(Number(monitor.checked_at)*1000).toLocaleTimeString():'';
  labels.amend_pending='Edit not yet confirmed. Check IBKR before taking any action';
  labels.amend_mismatch='Order differs from the requested edit. Check IBKR';
  $('trade-monitor').textContent=[status,stamp,...(monitor?.alerts||[]).map(a=>(labels[a.code]||'Check IBKR order status')+' ('+a.count+')')].filter(Boolean).join(' · ');
    checkReplacement(data);
    const visible=visibleManualOrders(data.orders);
    if(!visible.length){
      list.textContent=monitor?.state==='unavailable'?(account?.paper===false&&account.manual_api_state!=='enabled'?(account?.default_live_recovery_pending===true?'Restoring Live trading automatically…':'IBKR has not verified Live order access. Check the broker connection; do not repeat an uncertain order.'):
        account?.paper===true&&account.manual_api_state!=='enabled'&&monitor.unresolved===0?'Paper order status not verified. An attended Preview can check API access without placing an order.':'No verified order data'):'No recent non-cancelled orders';return;
    }
    for(const row of visible){
      const el=node('div','','manual-order-row');
      const display=manualOrderDisplay(row);
      const info=node('button','','manual-order-info');info.type='button';
      info.setAttribute('aria-label','Order details '+String(row.symbol||'')+' '+String(row.side||''));
      const top=node('span','','manual-order-top'),identity=node('strong',String(row.symbol||'—')+' · '+String(row.side||'—')+' '+String(row.quantity||'—')),status=node('span',display.status,'order-status '+display.tone);
      top.append(identity,status);
      info.append(top,node('span',manualOrderTimeLabel(row),'manual-order-meta manual-order-time'),node('span',[row.type==='MKT'?'Market':row.price?[row.currency,row.price].filter(Boolean).join(' '):'—',display.session,row.tif==='GTC'?'GTC':row.tif].filter(Boolean).join(' · '),'manual-order-meta'),
        node('span',display.market+(row.observed===false?' · Last observed':row.filled_verified!==true?' · Fill unverified':' · Filled '+String(row.filled??'—')+'/'+String(row.quantity??'—')),'manual-order-meta '+(display.tone==='working'?'working':'')));
      info.addEventListener('click',()=>openManualTicket(row));
      el.append(info);
      if(row.cancellable){
        const cancel=node('button','Cancel','secondary');cancel.type='button';
        cancel.addEventListener('click',event=>{
          if(event.isTrusted)void cancelManualOrder(row,data.paper);
        });el.append(cancel);
      }
      list.append(el);
    }
  }catch(error){if(session===csrf&&epoch===manualListEpoch){$('trade-orders-list').textContent='No verified order data';$('trade-monitor').textContent='IBKR order status unavailable; do not repeat ambiguous actions';}}
  finally{manualOrdersLoading=false;}
}
$('trade-form').addEventListener('input',()=>{invalidateManualPreview();updateTradeInputs();});
$('trade-form').addEventListener('submit',event=>{
  event.preventDefault();if(!$('trade-dialog').open||$('trade-form').hidden||!manualTradingAvailable||!csrf||!account?.authenticated||manualTradeBusy||manualReplacement||!event.isTrusted)return;
  const ticket=manualTicket(),edit=manualEditOrder,route=manualEditRoute(edit,ticket);
  if(route==='unchanged'||route==='blocked')return;
  if(route==='replace'){void cancelManualOrder(edit,Boolean(account.paper),ticket);return;}
  action(async()=>{
    manualTradeBusy=true;invalidateManualPreview();const epoch=manualEpoch, session=csrf;
    manualPreviewSession=session;clearTimeout(poll);
    $('trade-preview').disabled=true;$('trade-message').textContent='Requesting IBKR preview…';
    try{
      const result=route==='amend'?await api('/api/manual-order/amend-preview',{order_id:edit.id,quantity:ticket.quantity,price:ticket.price,type:ticket.type,tif:ticket.tif,session:ticket.session},60000):
        await api('/api/manual-order/preview',ticket,60000);
      if(epoch!==manualEpoch||session!==csrf)return;
      manualPreview=result;renderManualPreview(result);$('trade-message').textContent='';
    }catch(error){if(epoch===manualEpoch)$('trade-message').textContent=error.message;}
    finally{
      manualTradeBusy=false;manualPreviewSession=null;updateTradeInputs();
      if(session===csrf&&!document.hidden&&!pageLeaving)void refresh(false);
    }
  });
});
$('trade-submit').addEventListener('click',event=>{
  if(!$('trade-dialog').open||$('trade-form').hidden||!event.isTrusted||!manualTradingAvailable||!manualPreview?.allowed||!manualPreview.token||manualTradeBusy)return;
  const preview=manualPreview;
  const order=preview.order;
  const desc=order.side+' '+order.quantity+' '+order.symbol+' '+(order.type==='LMT'?'limit USD '+order.price:'at market')+' · '+order.session+' · '+order.tif;
  const debt=manualDebtText(preview),marginRisk=preview.financing==='margin'||preview.would_use_leverage===true||manualDebtRows(preview).some(row=>Number(row.after_loan)>0);
  if(!confirm((preview.paper?'PAPER SIMULATION':'LIVE — REAL MONEY')+'\n'+desc+'\n'+(preview.fee_source==='broker_upper_bound'?'Commission upper bound ':'Estimated commission ')+manualMoney(preview.estimated_fee,preview.fee_currency)+'\n'+debt+(marginRisk?'\nMargin estimate may change. Borrowing incurs interest and may trigger liquidation.':'')+(preview.financing==='unverified'?'\nMargin eligibility is unverified. IBKR makes the final decision.':'')+(preview.amend?'\nModify this existing order? Original may fill before the edit is confirmed.':'\nSubmit this order?')))return;
  action(async()=>{
    manualTradeBusy=true;const token=preview.token,requestSession=csrf,requestEpoch=manualListEpoch;
    const edit=manualEditOrder,draft=JSON.stringify(manualTicket());
    invalidateManualPreview();const submitEpoch=manualEpoch;$('trade-message').textContent='Submitting once…';
    try{
      const result=preview.amend?await api('/api/manual-order/amend',{token,confirmation:preview.paper?'AMEND PAPER ORDER':'AMEND LIVE ORDER'},60000):
        await api('/api/manual-order/submit',{token,confirmation:preview.paper?'SUBMIT PAPER ORDER':'SUBMIT LIVE ORDER'},60000);
      if(requestSession!==csrf||requestEpoch!==manualListEpoch)return;
      if(preview.amend&&result.replacement_token){
        if(submitEpoch!==manualEpoch||edit!==manualEditOrder||!$('trade-dialog').open)return;
        declinedEdit={row:edit,draft,token:result.replacement_token};
        $('trade-message').textContent=result.status;
        return;
      }
      $('trade-message').textContent='Broker status: '+result.status;$('trade-order-notice').textContent='Broker status: '+result.status;closeManualTicket();await loadManualOrders();
    }catch(error){
      if(requestSession!==csrf||requestEpoch!==manualListEpoch)return;
      const message=preview.amend?error.message+' Review the current order in IBKR before another edit.':error.message;
      $('trade-message').textContent=message;$('trade-order-notice').textContent=message;
      if(preview.amend&&submitEpoch===manualEpoch){closeManualTicket();await loadManualOrders();}
    }
    finally{manualTradeBusy=false;if($('trade-dialog').open)updateTradeInputs();}
  });
});
$('trade-refresh').addEventListener('click',()=>void loadManualOrders());
setInterval(()=>{if(manualTradingAvailable&&csrf&&account&&!document.hidden&&!manualTradeBusy&&!document.querySelector('[data-view="trade"]').hidden)void loadManualOrders();},15000);

document.querySelector('#strategy-add').addEventListener('click',()=>openStrategyEditor());
document.querySelector('#strategy-close').addEventListener('click',()=>$('strategy-dialog').close());
$('strategy-dialog').addEventListener('click',event=>{if(event.target===$('strategy-dialog'))$('strategy-dialog').close();});
$('strategy-form').addEventListener('submit',event=>{event.preventDefault();action(async()=>{
  if(!canChangeStrategy())return;
  const id=$('strategy-id').value,config=strategyConfigFromForm();
  if(!config)return;
  await api(id?'/api/strategies/'+id:'/api/strategies',config);
  $('strategy-dialog').close();notify('Strategy saved disabled. Execution is not armed.');
  await loadStrategies();
});});
$('strategy-capital-type').addEventListener('change',()=>{
  $('strategy-capital-target-row').hidden=$('strategy-capital-type').value!=='TRANSFER';
});
$('strategy-capital-close').addEventListener('click',()=>$('strategy-capital-dialog').close());
$('strategy-capital-dialog').addEventListener('click',event=>{if(event.target===$('strategy-capital-dialog'))$('strategy-capital-dialog').close();});
$('strategy-capital-form').addEventListener('submit',event=>{event.preventDefault();action(async()=>{
  if(!canChangeStrategy())return;
  const type=$('strategy-capital-type').value,body={type,amount:$('strategy-capital-amount').value};
  if(type==='TRANSFER')body.peer_strategy_id=$('strategy-capital-target').value;
  await api('/api/strategies/'+$('strategy-capital-id').value+'/capital-events',body);
  $('strategy-capital-dialog').close();notify('Capital ledger updated; no IBKR funds were moved.');
  await loadStrategies();
});});
function calendarDefault(){
  const now=new Date(),latest=performancePoints().all.at(-1)?.date;
  return (latest||now.toISOString()).slice(0,7);
}
function calendarDetail(label,data){
  const el=$('pnl-detail');el.replaceChildren();
  if(!data){el.hidden=true;return;}
  el.hidden=false;
  el.append(node('h3',label),node('p',data.days>1?'Statement interval: '+data.start+' → '+data.date+' (not a single-day observation)':'Statement coverage: '+data.start+' → '+(data.end||data.date),'muted'));
  if(!privacyMode&&data.principal!==undefined)el.append(node('p',data.principal==null?'Lifetime net deposits unverified':'Net deposited principal: NZ$ '+fmt.format(data.principal),'muted'));
  if(data.provisional)el.append(node('p','Intraday estimate · cash flows pending confirmation','muted'));
  for(const [name,val,tone] of [['P&L','NZ$ '+pnlMoney(data.amount),pnlTone(data.amount)],['Principal return',pnlPercent(data.percent),pnlTone(data.percent)],['Starting NAV','NZ$ '+fmt.format(data.starting),''],['Ending NAV','NZ$ '+fmt.format(data.ending),''],['Net cash flow',data.provisional?'Pending confirmation':'NZ$ '+pnlMoney(data.flow),'']]){
    if(privacyMode&&name!=='Principal return')continue;
    const row=node('div','','pnl-detail-row');row.append(node('span',name,'muted'),node('strong',val,tone));el.append(row);
  }
}
function statementPeriods(points){
  return calendarPeriods(points,true,history.inception?history.account_opened:null,true);
}
function renderReconciliation(el,key,total=calendarSelection(statementPeriods(performancePoints().all),key).total){
  const summary=el.querySelector('summary'),rows=el.querySelector('.recon-rows');
  if(!total){el.hidden=true;el.open=false;summary.textContent='对账 · 详情';rows.textContent='';return;}
  el.hidden=false;
  const ranking=rankLatestPnl(history.ranking_days||[],displayAccount?.holdings||[],key,Date.now()/1000,history.ranking_estimates||[]);
  const rec=reconcilePnl(total.amount,ranking,history.pnl_bridge||[],key);
  if(!ranking.days.length&&!rec.available){
    summary.textContent='Reconciliation · Calendar NZ$ '+pnlMoney(total.amount)+' · Ranking unavailable';
    rows.textContent='Ranking unavailable for this period (missing report data, not zero).';
    return;
  }
  summary.textContent='Reconciliation · Calendar NZ$ '+pnlMoney(rec.calendar)+' · Ranking NZ$ '+pnlMoney(rec.ranking)+' · Unattributed NZ$ '+pnlMoney(rec.residual);
  const parts=['Calendar NZ$ '+pnlMoney(rec.calendar),'Ranking net NZ$ '+pnlMoney(rec.ranking),'Stock net NZ$ '+pnlMoney(rec.stockNet)+' (broker total includes security dividends and commissions)'];
  if(rec.fxCash)parts.push('FX cash MTM NZ$ '+pnlMoney(rec.fxCash));
  for(const row of rec.rows)parts.push(row.label+' NZ$ '+pnlMoney(row.amount));
  if(rec.residual!==0)parts.push('Unattributed P&L (missing security reports, overlapping dividend/commission attribution or timing) NZ$ '+pnlMoney(rec.residual));
  rows.textContent=parts.join(' · ')+(rec.available?'':' · Account components unavailable until Flex sync captures Change in NAV');
}
function renderCalendar(){
  if(!calendarDate)calendarDate=calendarDefault();
  const [year,month]=calendarDate.split('-').map(Number),annual=calendarView==='year',allYears=calendarView==='all';
  const grouped=annual||allYears,prefix=allYears?'ALL':annual?String(year):calendarDate;
  const {all:points}=performancePoints(),live=points.at(-1)?.provisional?points.at(-1):null;
  const signature=[calendarDate,calendarView,calendarMetric,privacyMode,calendarSelected,history.confirmed_through,history.inception,live?.date,live?.value].join('|');
  if(calendarPoints===history.portfolio&&calendarSignature===signature)return;
  const periodChanged=calendarSignature.split('|').slice(0,2).join('|')!==signature.split('|').slice(0,2).join('|');
  calendarPoints=history.portfolio;calendarSignature=signature;
  const periods=statementPeriods(points),selection=calendarSelection(periods,prefix),selected=selection.included,total=selection.total;
  $('pnl-period').closest('.pnl-period').hidden=allYears;
  $('pnl-period').hidden=annual;$('pnl-year').hidden=!annual;$('pnl-period').value=calendarDate;
  const firstYear=Math.min(year,Number(points[0]?.date.slice(0,4)||year)),lastYear=Math.max(year,new Date().getUTCFullYear(),Number(points.at(-1)?.date.slice(0,4)||year));
  const yearSelect=$('pnl-year'),yearValues=Array.from({length:lastYear-firstYear+1},(_,i)=>String(lastYear-i));
  if(Array.from(yearSelect.options,o=>o.value).join('|')!==yearValues.join('|')){
    yearSelect.replaceChildren(...yearValues.map(y=>{const o=node('option',y);o.value=y;return o;}));
  }
  if(yearSelect.value!==String(year))yearSelect.value=String(year);
  const allLabel=history.inception?'Since inception':'Available history';
  $('pnl-period-label').textContent=(allYears?allLabel:annual?String(year):monthLabel(calendarDate))+(selection.excluded?' Partial P&L':' P&L')+' · NZD'+(total?.provisional?' · Intraday':'');
  for(const [id,value,formatter] of [['pnl-total',total?.amount,pnlMoney],['pnl-return',total?.percent,pnlPercent]]){const e=$(id);if(periodChanged)previousValues.delete(id);e.className=pnlTone(value);updateValue(id,value,formatter(value));}
  const grid=$('pnl-grid');grid.classList.toggle('pnl-year-grid',grouped);$('pnl-weekdays').hidden=grouped;
  const years=[...new Set(periods.map(p=>p.date.slice(0,4)))].reverse();
  const cells=allYears?years:annual?Array.from({length:12},(_,i)=>year+'-'+String(i+1).padStart(2,'0')):calendarMonth(year,month);
  // Keep actual date buttons attached while selection or the broker mark
  // changes; replacing them drops keyboard focus and interrupts touch input.
  if(Array.from(grid.children,e=>e.dataset.date||'').join('|')!==cells.map(k=>k||'').join('|')||grid.children.length!==cells.length){
    grid.replaceChildren(...cells.map(key=>{
      if(!key)return node('div','','pnl-blank');
      const cell=node('button','');cell.type='button';cell.dataset.date=key;
      cell.addEventListener('click',()=>{calendarSelected=key;remember('calendarSelected',key);remember('calendarDate',calendarDate);renderCalendar();});
      return cell;
    }));
  }
  let picked=null,pickedLabel='';
  const dailyByDate=new Map(selected.map(p=>[p.date,p]));
  for(const [index,key] of cells.entries()){
    if(!key)continue;
    const label=allYears?key:annual?monthLabel(key).split(' ')[0]:String(Number(key.slice(-2)));
    const block=grouped?calendarSelection(periods,key):null;
    const data=grouped?block.total:dailyByDate.get(key);
    const multi=!grouped&&data?.days>1;
    const cell=grid.children[index];cell.className='pnl-cell '+(data?pnlTone(data.amount):'pnl-empty');
    cell.disabled=!data;cell.replaceChildren();
    cell.append(node('span',label+(multi||block?.excluded?'*':'')+(data?.provisional?' †':''),'pnl-day'));
    if(data){
      if(!privacyMode&&calendarMetric!=='return')cell.append(node('strong',pnlMoney(data.amount,true),'pnl-cell-amount'));
      if(privacyMode||calendarMetric!=='amount')cell.append(node('span',pnlPercent(data.percent),'pnl-cell-return'));
      const mover=topMover(history.ranking_days||[],key);
      let moverLabel='';
      if(mover){
        const up=mover.amount>0;
        const chip=node('span',(up?'▲ ':'▼ ')+mover.symbol,'pnl-cell-mover '+(up?'pnl-positive':'pnl-negative'));
        chip.title=mover.symbol+(privacyMode?'':' NZ$ '+pnlMoney(mover.amount));
        cell.append(chip);
        moverLabel=', top '+(up?'gainer ':'loser ')+mover.symbol+(privacyMode?'':' NZD '+pnlMoney(mover.amount));
      }
      cell.setAttribute('aria-label',key+(privacyMode?' P&L':' P&L NZD '+pnlMoney(data.amount))+', return '+pnlPercent(data.percent)+moverLabel+(block?.excluded?', partial period':'')+(multi?', multiple days':'')+(data.provisional?', intraday estimate, cash flows pending':''));
      cell.setAttribute('aria-pressed',String(calendarSelected===key));
      if(calendarSelected===key){picked=data;pickedLabel=annual?monthLabel(key):key;}
    }else{cell.removeAttribute('aria-pressed');cell.append(node('span','—','pnl-cell-return'));cell.setAttribute('aria-label',key+' no confirmed P&L');}
  }
  const intervalCount=selected.filter(p=>p.days>1).length;
  const confirmedCount=selected.filter(p=>!p.provisional).length;
  const coverage=total?'Confirmed through '+(history.confirmed_through||points.at(-1)?.date||total.end)+' · '+confirmedCount+' statement intervals'+(intervalCount?' · '+intervalCount+' multi-day intervals*':'')+' · Coverage '+total.start+' → '+total.end+(total.provisional?' · † Intraday estimate (cash flows pending)':''):'No confirmed statement P&L for this period.';
  $('pnl-coverage-summary').textContent=total?('已确认至 '+(history.confirmed_through||total.end)+(total.provisional?' · 盘中估算':'')+(selection.excluded?' · 部分覆盖':'')+' · 详情'):'暂无已确认数据 · 详情';
  $('pnl-coverage').textContent=coverage+(selection.excluded?' · Partial coverage: '+selection.excluded+' cross-period interval(s) excluded; exact period P&L unavailable.':'')+(points.length&&!history.inception?' · Available history only; inception incomplete.':'');
  if(allYears&&years.some(key=>calendarSelection(periods,key).excluded)){
    $('pnl-coverage').textContent+=' · Full total includes cross-year intervals that cannot be attributed to individual years.';
    $('pnl-coverage-summary').textContent+=' · 部分跨年盈亏无法分摊';
  }
  renderReconciliation($('calendar-reconciliation'),prefix,total);
  calendarDetail(pickedLabel,picked);
  if(periodChanged)reveal(grid);
  if(picked&&periodChanged)reveal($('pnl-detail'));
  for(const b of document.querySelectorAll('[data-calendar-view]'))b.setAttribute('aria-pressed',String(b.dataset.calendarView===calendarView));
  for(const b of document.querySelectorAll('[data-calendar-metric]'))b.setAttribute('aria-pressed',String(b.dataset.calendarMetric===calendarMetric));
}
function shiftCalendar(delta){
  const [year,month]=calendarDate.split('-').map(Number),d=new Date(Date.UTC(year+(calendarView==='year'?delta:0),month-1+(calendarView==='month'?delta:0),1));
  calendarDate=d.toISOString().slice(0,7);calendarSelected='';remember('calendarDate',calendarDate);remember('calendarSelected','');renderCalendar();
}
document.querySelectorAll('[data-page]').forEach(b=>b.addEventListener('click',()=>{if(csrf){remember('page',b.dataset.page);selectPage(b.dataset.page);}}));
document.querySelectorAll('[data-calendar-view]').forEach(b=>b.addEventListener('click',()=>{calendarView=b.dataset.calendarView;calendarSelected='';remember('calendarView',calendarView);remember('calendarSelected','');renderCalendar();}));
document.querySelectorAll('[data-calendar-metric]').forEach(b=>b.addEventListener('click',()=>{calendarMetric=b.dataset.calendarMetric;remember('calendarMetric',calendarMetric);renderCalendar();}));
$('pnl-prev').addEventListener('click',()=>shiftCalendar(-1));
$('pnl-next').addEventListener('click',()=>shiftCalendar(1));
$('pnl-period').addEventListener('change',()=>{if(/^\d{4}-\d{2}$/.test($('pnl-period').value)){calendarDate=$('pnl-period').value;calendarSelected='';remember('calendarDate',calendarDate);remember('calendarSelected','');renderCalendar();}});
$('pnl-year').addEventListener('change',()=>{calendarDate=$('pnl-year').value+calendarDate.slice(4);calendarSelected='';remember('calendarDate',calendarDate);remember('calendarSelected','');renderCalendar();});


let rankingMode=preferences.rankingMode||'gains';
function renderRanking(){
  const period=$('ranking-period').value;
  const latest=accountValuation({timestamp:Date.now()/1000}).date;
  const key=period==='ALL'?'ALL':period==='YTD'?latest.slice(0,4):latest.slice(0,7);
  const open=period==='OPEN',holdings=displayAccount?.holdings||[];
  const stock=open?rankOpenPositions(holdings):rankLatestPnl(history.ranking_days||[],holdings,key,Date.now()/1000,history.ranking_estimates||[]);
  const calendar=open?null:calendarSelection(statementPeriods(performancePoints().all),key).total;
  const rec=open?null:reconcilePnl(calendar?.amount,stock,history.pnl_bridge||[],key);
  const result=open?stock:rankAccountPnl(stock,rec);
  const expected=(history.inception?history.portfolio:history.portfolio.slice(1)).filter(p=>key==='ALL'||p.date.startsWith(key));
  const missingCount=expected.filter(p=>!result.ranges.some(r=>r.start<=p.date&&p.date<=r.end)).length;
  const has=result.days.length>0||!!rec?.available;
  const through=result.ranges.at(-1)?.end||rec?.ranges.at(-1)?.end;
  const estimate=result.estimate;
  const estimateTime=estimate?accountValuation({timestamp:estimate.as_of}):null;
  const estimateLabel=estimate?(estimate.live?'Today estimated':'Estimated · '+estimate.date)+' · Open positions'+
    (estimateTime?.time?' · '+estimateTime.time.slice(0,5)+' ET':''):'';
  const status=history.flex_sync?.ranking_status;
  const retry=status==='rate_limited'?' · IBKR rate limited':status==='retry_pending'?' · Retry pending':'';

  // Account net is identical to Calendar, even while attribution is partial.
  const net=open?(has?result.profit+result.loss:null):calendar?.amount;
  $('ranking-net-label').textContent=open?'Open holdings net · NZD':'Net P&L · NZD';
  $('ranking-net').textContent=pnlMoney(net);
  $('ranking-net').className=pnlTone(net);
  $('ranking-return').textContent=open?'—':pnlPercent(calendar?.percent);
  $('ranking-return').className=pnlTone(open?null:calendar?.percent);
  $('ranking-return-label').textContent=open?'Principal return unavailable':'Principal return';
  $('ranking-principal').hidden=open||calendar?.principal==null;
  $('ranking-principal').textContent=calendar?.principal==null?'':'Net deposited principal: NZ$ '+fmt.format(calendar.principal);
  $('ranking-unattributed').hidden=open||rec?.residual==null||rec.residual===0;
  $('ranking-unattributed-value').textContent=pnlMoney(rec?.residual);
  $('ranking-unattributed-value').className=pnlTone(rec?.residual);
  $('ranking-fx').hidden=open;
  $('ranking-fx-value').textContent=rec?.fx==null?'Data unavailable':pnlMoney(rec.fx);
  $('ranking-fx-value').className=pnlTone(rec?.fx);
  $('ranking-profit').textContent=has?pnlMoney(result.profit):'—';
  $('ranking-loss').textContent=has?pnlMoney(result.loss):'—';
  const coverage=open?(displayAccount?(has?(account?'Current holdings':'Last verified holdings')+' · unrealized P&L'+(result.missing?' · '+result.missing+' unavailable':''):'Position P&L unavailable'):'Connect IBKR to load positions'):
    has?'Through '+through+(result.provisional?' · '+estimateLabel:through<latest?' · Latest confirmed':'')+(result.provisional&&result.liveMissing?' · '+result.liveMissing+' positions unavailable':'')+(missingCount?' · '+missingCount+' report days missing':'')+retry+(key==='ALL'&&!history.inception?' · Inception unverified':''):
    historyRunning||!lastHistoryRead?'Loading reports…':'No verified P&L for this period';
  const methodology=open?'':' · Stock net P&L includes broker-reported dividends and commissions. FX cash MTM and account currency translation are reported separately; FX within stock marks is already included. Positive net other fees indicate a broker fee credit or adjustment, not stock profit. Missing attribution is not assigned to a stock.';
  if($('ranking-coverage').textContent!==coverage+methodology)$('ranking-coverage').textContent=coverage+methodology;
  $('ranking-coverage-summary').textContent=(open?coverage:has?'Through '+through+(result.provisional?' · Estimate':'')+(missingCount?' · '+missingCount+' days missing':''):'No verified P&L')+(!open&&rec?.residual!=null&&rec.residual!==0?' · Unattributed'+(privacyMode?'':' '+pnlMoney(rec.residual)):'')+' · Details';
  if(open)$('pnl-reconciliation').hidden=true;else renderReconciliation($('pnl-reconciliation'),key);
  const list=$('ranking-list');
  for(const b of document.querySelectorAll('[data-ranking-mode]'))b.setAttribute('aria-pressed',String(b.dataset.rankingMode===rankingMode));
  const rows=result[rankingMode];
  const signature=JSON.stringify([period,rankingMode,has,rows,calendar?.principal,privacyMode]);
  if(signature===rankingSignature)return;
  const modeChanged=JSON.parse(rankingSignature||'[]').slice(0,2).join('|')!==[period,rankingMode].join('|');
  rankingSignature=signature;list.replaceChildren();
  if(!rows.length){list.append(node('p',has?'No '+(rankingMode==='gains'?'profitable':'loss-making')+' contributions in available reports.':'Ranking unavailable','muted'));return;}
  const max=Math.max(...rows.map(r=>Math.abs(r.amount)));
  rows.forEach((r,i)=>{
    const item=node('div','','ranking-row');item.dataset.conid=r.conid;
    const head=node('div','','ranking-row-head');head.append(node('span',String(i+1),'ranking-number'),node('strong',r.symbol,'ranking-symbol'),node('strong','NZ$ '+pnlMoney(r.amount),pnlTone(r.amount)+' private-amount'));
    const track=node('div','','ranking-track'),bar=node('progress','','ranking-bar '+pnlTone(r.amount));bar.max=privacyMode?100:max;bar.value=privacyMode?(max>0?Math.abs(r.amount)/max*100:0):Math.abs(r.amount);bar.setAttribute('aria-label',r.symbol+' relative P&L magnitude');track.append(bar);
    item.append(head,track);
    if(!open&&calendar?.principal>0){const pct=r.amount/calendar.principal*100;item.append(node('small','Principal contribution '+pnlPercent(pct),'muted ranking-contribution'));}
    list.append(item);
    if(modeChanged&&i<8){reveal(item,i*25);motion(bar,[{transform:'scaleX(.04)',opacity:.5},{transform:'scaleX(1)',opacity:1}],{duration:360,delay:i*25});}
  });
}
document.querySelectorAll('[data-ranking-mode]').forEach(b=>b.addEventListener('click',()=>{rankingMode=b.dataset.rankingMode;remember('rankingMode',rankingMode);renderRanking();}));
$('ranking-period').addEventListener('change',()=>{remember('rankingPeriod',$('ranking-period').value);renderRanking();});
$('ranking-period').value=preferences.rankingPeriod||'ALL';
document.querySelectorAll('[data-range]').forEach(b=>{b.classList.toggle('selected',b.dataset.range===currentRange);b.setAttribute('aria-pressed',String(b.dataset.range===currentRange));});
$('password-site').textContent=location.hostname;
$('copy-password-site').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(location.hostname);$('copy-password-site').textContent='已复制';}catch{$('copy-password-site').textContent='请手动复制上方网站地址';}});
function startupFailure(code,requestId){
  const safeId=typeof requestId==='string'&&/^[a-zA-Z0-9_-]{1,64}$/.test(requestId)?requestId:'—';
  console.error('[Rad Trader startup]',{code,requestId:safeId});
  const status=$('startup-status');
  if(status){status.hidden=false;status.querySelector('span').textContent='服务暂时不可用 · '+code+(safeId==='—'?'':' · '+safeId);}
  else notify('服务暂时不可用 · '+code+'。请刷新重试。');
}
let startupComplete=false;
function finishStartup(){startupComplete=true;const status=$('startup-status');if(status)status.hidden=true;}
addEventListener('error',()=>{if(!startupComplete)startupFailure('client_startup_error');else console.error('[Rad Trader]',{code:'client_runtime_error'});});
addEventListener('unhandledrejection',()=>{if(!startupComplete)startupFailure('client_startup_rejection');else console.error('[Rad Trader]',{code:'client_runtime_rejection'});});
async function boot(){
  renderChart();let h;
  try{
    h=await api('/health',undefined,10000);captchaSitekey=h.captcha_sitekey||null;brokerOnly=h.login_mode==='broker';residentMode=h.resident_gateway&&h.owner_gate;strategiesAvailable=h.strategies_available===true;manualTradingAvailable=h.manual_trading_available===true;if(!manualTradingAvailable)document.querySelector('[data-page="trade"]')?.remove();if(!strategiesAvailable)document.querySelector('[data-page="strategies"]')?.remove();$('disconnect-ibkr').hidden=!residentMode;$('logout').textContent=residentMode?'锁定 RadTrader（保留后台连接）':'退出 Rad Trader';
    if(brokerOnly){
      $('password-label').hidden=true;$('password').required=false;$('password').disabled=true;
      $('entry-description').textContent=h.resident_gateway?'IBKR Gateway 常驻运行。更换浏览器时验证网站密码即可恢复；旧网页会话将退出，其他访客无法读取账户。':'直接登录自己的 IBKR 账户。每个连接使用独立的认证会话。';
      $('entry-button').textContent='登录 IBKR';
      $('gateway-advanced').hidden=true;
      $('gateway-help-copy').textContent='使用 IBKR 账号登录。';
      $('gateway-dialog').classList.add('broker-only');
      $('gateway-finish').hidden=true;
    }
    else{$('password-label').hidden=false;$('password').disabled=false;$('password').required=true;}
    const s=await api('/api/session');csrf=s.csrf;$('login-card').hidden=true;$('workspace').hidden=false;document.querySelector('[data-page="calendar"]').hidden=false;document.querySelector('[data-page="ranking"]').hidden=false;document.querySelector('[data-page="trade-history"]').hidden=false;setStrategyNavHidden(!strategiesAvailable);setTradeNavHidden(!manualTradingAvailable);$('gateway-open').hidden=brokerOnly;selectPage(preferences.page||'overview');
    entryReady=true;entryControls();finishStartup();
    await resumeWorkspace(s);
  }catch(error){
    // Only an explicit authentication denial is a normal unauthenticated boot.
    if(h&&error.status===401){
      if(h.owner_gate&&!h.device_authorized&&!csrf)showOwnerProof(Boolean(residentMode));
      entryReady=true;entryControls();finishStartup();
    }else if(!startupComplete){
      startupFailure(error.code==='request_timeout'?'startup_timeout':error.code==='invalid_response'?'invalid_response':'startup_unavailable',error.requestId);
    }else notify('账户数据暂时不可用，请刷新重试。');
  }
}
boot().catch(()=>startupFailure('client_startup_error'));


for(const id of ['symbol','side','currency','from','to','sort']){
  $('trade-history-'+id).addEventListener(id==='symbol'?'input':'change',()=>{$('trade-history-more').dataset.page='1';renderTradeHistory(history,Boolean(displayAccount));});
}
$('trade-history-more').addEventListener('click',()=>{const button=$('trade-history-more');button.dataset.page=String((Number(button.dataset.page)||1)+1);renderTradeHistory(history,Boolean(displayAccount));});

async function refreshRecentTrades(){
  if(!csrf||!account||recentTradeLoading)return;
  recentTradeLoading=true;recentTradeError='';
  clearTimeout(poll);$('auto-refresh-status').hidden=true;
  const epoch=++recentTradeEpoch,session=csrf,mode=account.paper;
  renderTradeHistory(history,true);
  try{
    const report=await api('/api/trade-history/recent');
    if(epoch!==recentTradeEpoch||session!==csrf||account?.paper!==mode)return;
    if(report.paper!==mode)throw new Error('Trade account changed');
    recentTradeReport=report;
  }catch(error){
    if(epoch===recentTradeEpoch&&session===csrf)recentTradeError='Recent executions unavailable. Refresh to retry.';
  }finally{
    if(epoch===recentTradeEpoch&&session===csrf){
      recentTradeLoading=false;renderTradeHistory(history,Boolean(displayAccount));
      if(!document.hidden&&!pageLeaving&&navigator.onLine)void refresh(false);
    }
  }
}
$('trade-history-recent-refresh').addEventListener('click',()=>void refreshRecentTrades());
