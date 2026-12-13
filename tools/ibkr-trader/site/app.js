import {benchmarkNames,finite,range,gain,portfolioCurve,comparison,indexCurve,benchmarkSummary,liveHistory,nearest,path,sortPositions,netLiqPercent,calendarPeriods,calendarTotal,calendarMonth,calendarSelection,rankPnl,rankOpenPositions,rankDailyPositions} from './model.js';
const $=id=>document.getElementById(id);
// Persist only explicitly chosen UI preferences, never credentials, account data,
// broker identity, session tokens, or automatically inferred account history.
const preferenceKey='rad-trader-ui-v1';
const choices={range:['30','90','YTD','365','ALL'],benchmark:['',...Object.keys(benchmarkNames)],page:['overview','calendar','ranking'],calendarView:['month','year'],calendarMetric:['both','amount','return'],rankingPeriod:['OPEN','LIVE','ALL','YTD','MTD'],rankingMode:['gains','losses']};
function validPreference(key,value){
  if(typeof value!=='string')return false;
  if(Object.hasOwn(choices,key))return choices[key].includes(value);
  return (key==='calendarDate'&&/^20\d{2}-(0[1-9]|1[0-2])$/.test(value))||(key==='calendarSelected'&&(value===''||/^20\d{2}-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01]))?$/.test(value)));
}
let preferences={};
try{const saved=JSON.parse(localStorage.getItem(preferenceKey)||'{}');preferences=Object.fromEntries(Object.entries(saved||{}).filter(([k,v])=>validPreference(k,v)));}catch{}
function remember(key,value){
  if(!validPreference(key,value))return;
  preferences[key]=value;
  try{localStorage.setItem(preferenceKey,JSON.stringify(preferences));}catch{}
}
function debugEvent(route,status,code,id){console.info('[Rad Trader]',{route,status,code,requestId:id});}
const fmt=new Intl.NumberFormat('en-NZ',{maximumFractionDigits:2});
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
let brokerOnly=false,ownerUnlock=false,ownerReauth=false,residentMode=false;
let csrf='',account=null,history={portfolio:[],benchmarks:[]},currentRange=preferences.range||'ALL',plotted=[],poll=null,busy=false,selectedPoint=0;
let refreshRunning=false,lastHistoryRead=0,holdingsSignature='',indexOnly=false,lastChartNav='',historyRunning=false,manualHistoryPending=false;
const activeReads=new Set();let pageLeaving=false;
function cancelReads(){for(const controller of activeReads)controller.abort();activeReads.clear();}
addEventListener('pagehide',()=>{pageLeaving=true;clearTimeout(poll);clearTimeout(brokerPoll);clearTimeout(brokerIdentityPoll);cancelReads();});
addEventListener('pageshow',event=>{if(event.persisted){pageLeaving=false;if(csrf&&!document.hidden){if($('gateway-dialog').open)pollBrokerLogin();else refresh();}}});
const previousValues=new Map();
const motionPreference=matchMedia('(prefers-reduced-motion: reduce)');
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
  motion(el,[{opacity:.25,transform:'translateY(12px)'},{opacity:1,transform:'none'}],{delay,duration:520});
}
let rankingSignature='',calendarSignature='',calendarPoints=null;
function paintValue(el,key,value,formatted){
  const next=value==null?null:finite(value),prev=previousValues.get(key);
  if(el.textContent!==formatted)el.textContent=formatted;
  previousValues.set(key,{number:next,text:formatted});
  if(next==null||prev?.text===formatted||prev?.number===next)return;
  if(prev==null||prev.number==null){motion(el,[{opacity:.65},{opacity:1}]);return;}
  const up=next>prev.number;
  const resting=getComputedStyle(el);
  const flash=up?'rgba(80,220,130,.34)':'rgba(255,100,100,.32)';
  motion(el,[{color:up?'#d4ffe0':'#ffb0b0',backgroundColor:flash,opacity:.9},{offset:.32,color:up?'#a1ffc0':'#ff9292',backgroundColor:flash,opacity:1},{color:resting.color,backgroundColor:resting.backgroundColor,opacity:1}],{duration:800,easing:'ease-out'});
}
function updateValue(id,value,formatted){paintValue($(id),id,value,formatted);}
let brokerPoll=null,brokerIdentityPoll=null,brokerSubmitting=false,brokerPending=false,brokerUncertain=false,brokerReady=false,brokerStarted=0,brokerPollRunning=false,brokerSnapshotRunning=false,brokerGeneration=0,brokerOpened=0,brokerRecoveryMessage='',brokerNeedsReset=false,brokerCanRelogin=false,brokerResetAttempted=false;
function pendingMessage(){
  return brokerUncertain?'登录请求尚未确认，请检查 IBKR Mobile（不会自动重发）':'请在 IBKR Mobile 批准登录；授权后将自动读取账户';
}
function loginStatus(message,waiting=false){
  $('ibkr-login-status').textContent=message;
  $('ibkr-login-spinner').hidden=!waiting;
  $('ibkr-login-progress').hidden=!waiting;
  $('ibkr-login-status').setAttribute('aria-busy',String(waiting));
}
function clearBrokerFields(){ $('ibkr-username').value='';$('ibkr-password').value=''; }
function brokerControls(){
  const locked=brokerSubmitting||brokerPending;
  for(const id of ['ibkr-username','ibkr-password'])$(id).disabled=locked;
  $('ibkr-connect').disabled=locked||!brokerReady||brokerNeedsReset;
  $('ibkr-connect').textContent=brokerSubmitting?'连接中…':brokerPending?(brokerRecoveryMessage?'正在读取账户…':'等待验证 / 连接…'):'连接 IBKR';
  $('ibkr-connect').hidden=brokerNeedsReset||brokerCanRelogin;
  $('ibkr-reset').hidden=!(brokerNeedsReset||brokerCanRelogin);
  $('ibkr-reset').disabled=brokerSubmitting;
  $('ibkr-reset').textContent=brokerSubmitting?'正在准备重新登录…':'重新登录 IBKR';
}
function pauseBrokerRecovery(required=false){
  // Manual sign-in is a terminal polling state until the owner acts.
  // Fence already-running status/identity requests so their late replies
  // cannot restore the spinner or lock the fresh credential fields.
  brokerGeneration++;clearTimeout(brokerPoll);clearTimeout(brokerIdentityPoll);
  brokerPending=false;brokerUncertain=false;brokerNeedsReset=required;brokerCanRelogin=!required;brokerReady=false;
  brokerRecoveryMessage='IBKR 连接已中断，请输入账号密码重新登录。';
  loginStatus(brokerRecoveryMessage);brokerControls();
}
function requireBrokerReset(){pauseBrokerRecovery(true);}
function clearBrokerLogin(){
  brokerGeneration++;clearTimeout(brokerPoll);clearTimeout(brokerIdentityPoll);clearBrokerFields();brokerOpened=Date.now();brokerRecoveryMessage='';brokerNeedsReset=false;brokerCanRelogin=false;brokerResetAttempted=false;loginStatus('正在连接…',true);brokerPending=false;brokerUncertain=false;brokerSubmitting=false;brokerReady=false;brokerControls();
  $('gateway-advanced').open=false;$('gateway-frame').hidden=true;$('gateway-frame').src='about:blank';
}
function node(tag,text,className=''){const e=document.createElement(tag);e.textContent=text;if(className)e.className=className;return e;}
function notify(message){const el=$('notice');if(el.textContent===message&&el.hidden===!message)return;el.textContent=message;el.hidden=!message;if(message)reveal(el);}
function gatewayButtons(connected,checking=false){
  if(!brokerOnly)return;
  document.querySelectorAll('[data-gateway-open]').forEach(button=>button.hidden=connected||checking||!csrf||button.id!=='gateway-open');
}
function clearAccount(message='账户未连接',checking=false){
  account=null;$('holding-count').hidden=true;if(['OPEN','LIVE'].includes($('ranking-period').value))renderRanking();previousValues.clear();holdingsSignature='';lastChartNav='';for(const id of ['nav','cash','leverage'])$(id).textContent='—';
  $('auto-refresh-status').hidden=true;$('account-mode').textContent=message;$('connection').textContent='未连接';$('connection').classList.remove('connected');
  $('holdings').replaceChildren(node('p',message,'empty'));
  $('gateway-help').hidden=brokerOnly;
  gatewayButtons(false,checking);
  // Do not retain a provisional estimate after its live source is cleared.
  if(history.portfolio.length)renderChart();
}
function clearPrivate(){
  selectPage('overview');$('pnl-detail').hidden=true;document.querySelector('[data-page="calendar"]').hidden=true;document.querySelector('[data-page="ranking"]').hidden=true;rankingMode=preferences.rankingMode||'gains';$('ranking-period').value=preferences.rankingPeriod||'OPEN';calendarDate=preferences.calendarDate||'';calendarSelected=preferences.calendarSelected||'';
  csrf='';clearTimeout(poll);cancelReads();manualHistoryPending=false;clearAccount();lastHistoryRead=0;history={portfolio:[],benchmarks:[]};renderChart();
  $('flex-token').value='';$('flex-query').value='';$('flex-status').textContent='';$('history-source').textContent='';$('diagnostics-output').textContent='尚未检查';
  $('workspace').hidden=true;$('login-card').hidden=false;
  $('gateway-open').hidden=true;
  clearBrokerLogin();$('gateway-dialog').close();
}
async function api(url,body,timeout=30000){
  if(body!==undefined&&!['/api/start','/api/login','/api/owner/unlock','/api/logout','/api/disconnect','/api/gateway-login','/api/gateway-login/reset','/api/history/sync'].includes(url))throw new Error('此版本仅供查看');
  const session=csrf,read=body===undefined;
  if(read&&pageLeaving)throw new Error('页面已离开');
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);
  if(read)activeReads.add(controller);
  try{
    const response=await fetch(url,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',
      headers:body===undefined?{}:{'Content-Type':'application/json','X-CSRF-Token':csrf},
      body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});
    if(response.status===401){if(url==='/api/owner/unlock'||(url==='/api/start'&&body?.password!==undefined))throw new Error('设备授权密码错误');if(!pageLeaving&&csrf===session)clearPrivate();const err=new Error('请登录 Rad Trader');err.status=401;throw err;}
    const id=response.headers.get('X-Request-ID')||'—';
    let data;try{data=await response.json();}catch{const err=new Error('服务器响应格式错误');err.code='invalid_response';err.requestId=id;throw err;}
    debugEvent(url,response.status,data.code||data.state||'ok',id);
    if(!response.ok){const err=new Error(data.error||'读取失败');err.code=data.code||'request_failed';err.requestId=id;err.status=response.status;throw err;}return data;
  }catch(error){if(error.name==='AbortError'){const err=new Error('读取超时，请稍后刷新');err.code='request_timeout';debugEvent(url,0,err.code,'—');throw err;}throw error;}
  finally{clearTimeout(timer);activeReads.delete(controller);}
}
function renderAccount(data){
  const wasConnected=Boolean(account);account=data;if(!wasConnected)reveal($('connection'));if(['OPEN','LIVE'].includes($('ranking-period').value))renderRanking();$('gateway-open').textContent='IBKR 登录 / 验证';const displayedNav=data.estimated_nav_nzd??data.nav_nzd;updateValue('nav',displayedNav,fmt.format(finite(displayedNav)));
  const balances=Object.values(data.cash);
  const complete=balances.length>0&&balances.every(c=>c.balance!==null&&c.fx_nzd!==null);
  const cashValue=data.cash_total_nzd!=null?finite(data.cash_total_nzd):complete?balances.reduce((a,c)=>a+finite(c.balance)*finite(c.fx_nzd),0):null;
  updateValue('cash',cashValue,cashValue==null?(balances.length?'Unavailable':'Cash unavailable'):money(cashValue));
  $('leverage').textContent=data.leverage===null?'Unavailable':fmt.format(finite(data.leverage))+'×';
  $('auto-refresh-status').hidden=false;$('account-mode').textContent=(data.paper?'IBKR Paper':'IBKR')+' · '+(data.estimated_nav_nzd!=null?(data.delayed_mark_count?'Est. Net Liq · Delayed':'Est. Net Liq · Streaming'):'Read Only')+(data.market_session?' · '+data.market_session:'');$('account-mode').title=data.estimated_nav_nzd!=null?'Indicative net liquidation using current position marks. Official IBKR NAV: '+money(data.nav_nzd):'Official IBKR net liquidation';
  $('connection').textContent='只读已连接';$('connection').classList.add('connected');
  $('gateway-help').hidden=true;gatewayButtons(true);
  const performanceKey=String(data.nav_nzd)+'|'+performancePoints().date;
  if(history.portfolio.length&&lastChartNav!==performanceKey){lastChartNav=performanceKey;renderChart();}
  const positions=sortPositions(data.holdings);
  $('holding-count').textContent=String(positions.length);$('holding-count').hidden=false;
  const signature=JSON.stringify([displayedNav,positions]);if(signature===holdingsSignature)return;holdingsSignature=signature;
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
  const setText=(element,value)=>{if(element.textContent!==value)element.textContent=value;};
  for(const p of positions){
    const key=String(p.conid),raw=p.marked_value_nzd??p.value_nzd;
    let row=rows.get(key);
    if(!row){
      row=node('div','','position');row.dataset.conid=key;row.setAttribute('role','row');
      const name=node('div','','position-name'),valuation=node('div','','position-valuation'),value=node('strong','','position-market-value'),change=node('strong','—','position-change'),weight=node('strong','','position-weight');
      value.id='position-market-value-'+key;
      name.append(node('strong',''),node('small','','position-quantity'),node('small','','position-quote'));
      valuation.append(value,node('small','','position-last'),node('small','','position-extended-price'));
      const changes=node('div','','position-changes');changes.append(change,node('small','','position-extended-change'));
      for(const cell of [name,valuation,changes,weight])cell.setAttribute('role','cell');
      row.append(name,valuation,changes,weight);
    }
    if(row!==cursor)table.insertBefore(row,cursor);
    cursor=row.nextElementSibling;
    const [name,valuation,changes,weight]=row.children;
    const [change,extendedChange]=changes.children;
    const [symbol,amount,quote]=name.children;
    const [value,last,extendedPrice]=valuation.children;
    const hasRth=p.regular_price!=null;
    const changeRaw=p.quote_phase||hasRth?p.regular_change_percent:p.change_percent;
    const pct=changeRaw==null?null:Number(changeRaw);
    const validChange=pct!==null&&Number.isFinite(pct);
    change.dataset.direction=validChange?(pct>0?'up':pct<0?'down':'flat'):'none';
    setText(change,validChange?(pct>0?'+':'')+pct.toFixed(2)+'%':'—');
    change.title=validChange?(p.quote_phase==='Regular'?'Regular session vs previous close':'Last completed regular session vs its previous close'):'Verified regular session change unavailable';
    setText(symbol,p.symbol);
    const quoteLabel=p.currency+' · '+({'实时行情':'Real-time','延迟行情':'Delayed','收盘行情':'Frozen','最近成交价':'Last Price','券商市值':'Broker Value','券商估值 / 行情未就绪':'Broker Value'}[p.quote_status]||'Broker Value');
    setText(quote,quoteLabel);quote.title=quoteLabel;
    const displayPrice=p.quote_phase?p.regular_price:(p.regular_price??p.market_price??p.last_price);
    const lastLabel=displayPrice!=null&&Number.isFinite(Number(displayPrice))&&Number(displayPrice)>0?p.currency+' '+fmt.format(Number(displayPrice)):p.quote_phase?'—':'';
    setText(last,lastLabel);last.title=hasRth?(p.regular_source||'Regular session')+' · '+lastLabel:lastLabel+' · broker quote, regular close not verified';last.style.visibility=lastLabel?'visible':'hidden';
    const phase=({'Pre-market':'Pre-market','After-hours':'After-hours','Overnight':'24h','Early':'24h Early'})[p.extended_session];
    const ext=p.extended_price==null?null:Number(p.extended_price),extPct=p.extended_change_percent==null?null:Number(p.extended_change_percent);
    setText(extendedPrice,phase&&ext!==null&&Number.isFinite(ext)?p.currency+' '+fmt.format(ext):phase?'—':'');
    setText(extendedChange,phase?phase+' '+(extPct!==null&&Number.isFinite(extPct)?(extPct>0?'+':'')+extPct.toFixed(2)+'%':'—'):'');
    extendedPrice.hidden=extendedChange.hidden=!phase;
    extendedChange.dataset.direction=extPct!==null&&Number.isFinite(extPct)?(extPct>0?'up':extPct<0?'down':'flat'):'none';
    extendedChange.title=phase?(p.extended_source||'No verified session quote')+' · vs last regular close':'';
    if(p.quote_phase){setText(quote,p.currency+' · '+(p.quote_phase==='Regular'?(p.regular_source||'RTH unavailable'):'RTH close'));quote.title=quoteLabel+(phase?' · '+phase+(p.extended_source?' · '+p.extended_source:''):'');}
    setText(amount,'Qty '+fmt.format(finite(p.quantity)));
    const percent=netLiqPercent(p,displayedNav);setText(weight,percent===null?'—':fmt.format(percent)+'%');
    paintValue(value,value.id,raw,money(raw));
  }
}
async function refresh(withHistory=true){
  if(pageLeaving||!csrf||$('gateway-dialog').open)return;
  if(withHistory)manualHistoryPending=true;
  if(refreshRunning)return;
  clearTimeout(poll);const session=csrf;
  refreshRunning=true;
  $('workspace').dataset.loading=String(!account);
  const started=performance.now();
  try{
    try{const data=await api('/api/dashboard',undefined,account?4000:30000);if(csrf&&csrf===session&&!document.hidden&&navigator.onLine){renderAccount(data);notify('');}}
    catch(error){if(csrf===session&&!document.hidden){const recovering=['broker_upstream_unavailable','broker_disconnected','sdk_connect_failed','request_timeout','handshake_timeout','account_auth_timeout','account_download_timeout','summary_timeout'].includes(error.code);clearAccount(recovering?'正在恢复 IBKR 连接':'IBKR 已断开连接');if(error.code==='reauth_required'||error.code==='broker_login_required'){notify('IBKR 会话已失效，请重新登录。');$('gateway-open').textContent='重新登录 IBKR';}else notify(recovering?'IBKR 连接暂不可用，正在自动恢复。':brokerOnly?'IBKR 已断开连接，请重新登录。':error.message);}}
    const interval=history.benchmark_status==='loading'||['configured','syncing'].includes(history.flex_sync?.status)?10000:60000;
    if(csrf&&csrf===session&&!historyRunning&&(manualHistoryPending||Date.now()-lastHistoryRead>interval)){
      manualHistoryPending=false;historyRunning=true;renderRanking();
      // History network requests must not delay the one-second quote loop.
      void (async()=>{
        try{const data=await api('/api/history');if(csrf&&csrf===session){if(!history.portfolio.length&&data.portfolio.length&&!preferences.calendarDate){calendarDate=data.portfolio.at(-1).date.slice(0,7);calendarSelected='';}history=data;lastHistoryRead=Date.now();$('history-source').textContent='来源：'+history.source;renderChart();}}
        catch(error){if(csrf===session){notify(error.message);}}
        finally{historyRunning=false;if(csrf===session)renderRanking();}
      })();
    }
  }finally{
    refreshRunning=false;$('workspace').dataset.loading='false';
    if(!pageLeaving&&csrf&&!document.hidden&&!$('gateway-dialog').open)poll=setTimeout(()=>refresh(false),account?Math.max(0,1000-(performance.now()-started)):3000);
  }
}
async function action(fn){
  if(busy)return;busy=true;
  try{await fn();}catch(error){notify(error.message);}finally{busy=false;}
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
  $('login-card').hidden=true;$('workspace').hidden=false;document.querySelector('[data-page="calendar"]').hidden=false;document.querySelector('[data-page="ranking"]').hidden=false;$('gateway-open').hidden=false;notify('');selectPage(preferences.page||'overview');
  if(brokerOnly){if(residentMode&&data.broker_submitted!==false){void (async()=>{await refresh();if(!account&&csrf)$('gateway-open').click();})();}else $('gateway-open').click();}else await refresh();
});});
document.querySelectorAll('[data-gateway-open]').forEach(button=>button.addEventListener('click',()=>{
  if(!csrf){notify('请先登录 Rad Trader');return;}
  if($('gateway-dialog').open||(brokerOnly&&account?.authenticated===true))return;
  clearTimeout(poll);clearBrokerLogin();loginStatus('正在连接…',true);
  $('gateway-dialog').showModal();pollBrokerLogin();
}));
async function checkBrokerSnapshot(generation,session){
  if(brokerSnapshotRunning||brokerCanRelogin||brokerNeedsReset||brokerSubmitting)return;
  clearTimeout(brokerIdentityPoll);brokerSnapshotRunning=true;
  const active=()=>generation===brokerGeneration&&csrf===session&&$('gateway-dialog').open&&!document.hidden&&!brokerSubmitting&&!brokerCanRelogin&&!brokerNeedsReset;
  try{
    const data=await api(residentMode?'/api/gateway-login/ready':'/api/dashboard',undefined,30000);
    if(active()&&residentMode&&data.identity_verified===true){
      // The official SDK has verified the account. Show the dashboard now;
      // no placeholder balance is ever treated as a real broker value.
      $('account-mode').textContent='IBKR 已验证 · 正在读取资产';
      $('connection').textContent='正在加载';
      $('workspace').dataset.loading='true';
      gatewayButtons(false,true);$('gateway-dialog').close();notify('');
    }else if(active()&&!residentMode&&data.authenticated===true){
      renderAccount(data);$('gateway-dialog').close();notify('');
    }
  }catch(error){
    // No account data is expected until IBKR finishes its phone challenge.
    // Do not replace the approval prompt with a transient gateway error.
    if(active()){
      if(error.code==='reauth_required'){requireBrokerReset();}
      else if(error.code==='broker_identity_changed'){brokerRecoveryMessage='账户不一致，请退出后重新登录';loginStatus(brokerRecoveryMessage);}
      else if(error.code==='broker_upstream_unavailable'){brokerRecoveryMessage='IBKR 上游连接中断，正在重试 API 连接';loginStatus(brokerRecoveryMessage,true);}
      else if(['sdk_connect_failed','handshake_timeout','account_auth_timeout','account_download_timeout','summary_timeout','request_timeout','broker_disconnected'].includes(error.code)){
        const stages={sdk_connect_failed:'等待 Gateway API 启动',handshake_timeout:'正在建立 API 连接',account_auth_timeout:'正在核实账户身份',account_download_timeout:'正在读取账户和持仓',summary_timeout:'正在读取账户净值',request_timeout:'账户请求仍在处理中',broker_disconnected:'正在重新连接 Gateway API'};
        brokerRecoveryMessage=stages[error.code]+'，系统将自动重试';loginStatus(brokerRecoveryMessage,true);
      }
    }
  }finally{
    brokerSnapshotRunning=false;
    // Probe SDK readiness independently of slow native-window status requests.
    if(active()&&residentMode&&brokerPending&&!brokerNeedsReset)brokerIdentityPoll=setTimeout(()=>checkBrokerSnapshot(generation,session),450);
  }
}
async function pollBrokerLogin(force=false){
  if(pageLeaving||!csrf||!$('gateway-dialog').open||brokerSubmitting||brokerPollRunning||document.hidden||(!force&&(brokerCanRelogin||brokerNeedsReset)))return;
  clearTimeout(brokerPoll);
  const session=csrf,generation=brokerGeneration;
  brokerPollRunning=true;
  const active=()=>generation===brokerGeneration&&csrf===session&&$('gateway-dialog').open&&!brokerSubmitting&&!document.hidden;
  try{
    const status=await api('/api/gateway-login/status',undefined,8000);
    if(!active())return;
    if(status.state==='reauth_required'||status.code==='reauth_required'){
      requireBrokerReset();
      return;
    }
    if(status.can_relogin&&!status.can_submit){
      pauseBrokerRecovery();
      return;
    }
    brokerCanRelogin=false;
    // A reset can complete even when the proxy drops its HTTP reply.
    // The next authoritative status must unlock the fresh login form.
    if(brokerNeedsReset){
      if(status.can_submit||status.state==='awaiting_confirmation'){
        brokerNeedsReset=false;brokerPending=false;brokerUncertain=false;brokerRecoveryMessage='';
        loginStatus(status.can_submit?'请重新输入 IBKR 账号密码':'正在检查已恢复的 IBKR 会话',!status.can_submit);
      }else{return;}
    }
    if(status.relogin_ready&&status.can_submit){
      brokerPending=false;brokerUncertain=false;brokerRecoveryMessage='';
      loginStatus('请重新输入 IBKR 账号密码');
    }else if(status.state==='login_rejected'||(status.can_submit&&brokerPending&&Date.now()-brokerStarted>180000)){
      brokerPending=false;brokerUncertain=false;brokerRecoveryMessage='';
      loginStatus('登录未成功，请重新输入账号密码');
    }else if(status.state==='awaiting_confirmation'){
      if(!brokerPending)brokerStarted=Date.now();
      brokerPending=true;brokerUncertain=false;loginStatus(brokerRecoveryMessage||pendingMessage(),true);
    }else if(brokerPending){
      loginStatus(brokerRecoveryMessage||pendingMessage(),true);
    }else if(status.can_submit){
      brokerRecoveryMessage='';loginStatus('');
    }else if(status.state==='unsupported_layout'){
      loginStatus('官方登录窗口暂不兼容，未提交账号密码');
    }else if(status.state==='unavailable'){
      loginStatus(brokerRecoveryMessage||'Gateway 登录服务暂不可用，正在自动检查');
    }else if(status.state==='window_starting'){
      loginStatus(brokerRecoveryMessage||(Date.now()-brokerOpened<15000?'正在连接 IBKR…':'等待 Gateway 就绪或恢复已有会话，正在自动检查'),!brokerRecoveryMessage&&Date.now()-brokerOpened<15000);
    }else{
      loginStatus(brokerRecoveryMessage||status.message||'Gateway 暂未就绪，正在自动检查');
    }
    brokerReady=Boolean(status.can_submit);brokerControls();
    if(brokerPending||['awaiting_confirmation','window_starting','unavailable'].includes(status.state)){
      void checkBrokerSnapshot(generation,session);
    }
  }catch(error){
    if(active()){
      if(error.code==='reauth_required'){requireBrokerReset();return;}
      brokerReady=false;brokerControls();
      if(!brokerNeedsReset)loginStatus(brokerRecoveryMessage||(brokerPending?pendingMessage():error.code==='request_timeout'?'Gateway 状态请求超时，正在自动恢复':'Gateway 状态读取失败，正在自动恢复'),brokerPending&&!brokerRecoveryMessage);
      void checkBrokerSnapshot(generation,session);
    }
  }finally{
    brokerPollRunning=false;
    if(!pageLeaving&&csrf&&$('gateway-dialog').open&&!document.hidden&&!brokerSubmitting&&!brokerCanRelogin&&!brokerNeedsReset)brokerPoll=setTimeout(pollBrokerLogin,brokerPending?(residentMode?1500:450):1000);
  }
}
async function resetBrokerLogin(){
  if(brokerSubmitting||!(brokerNeedsReset||brokerCanRelogin))return;
  brokerResetAttempted=true;
  {
    const submitAfterPreparation=Boolean($('ibkr-username').value&&$('ibkr-password').value);
    let prepared=false,checkAfterFailure=false;
    brokerGeneration++;clearTimeout(brokerIdentityPoll);
    brokerSubmitting=true;brokerControls();clearTimeout(brokerPoll);
    loginStatus('正在准备 IBKR 重新登录，请勿重复点击',true);
    const session=csrf,generation=brokerGeneration;
    try{
      const result=await api('/api/gateway-login/reset',{},180000);
      if(csrf!==session||generation!==brokerGeneration||!$('gateway-dialog').open)return;
      brokerNeedsReset=false;brokerCanRelogin=false;brokerPending=false;brokerUncertain=false;brokerReady=Boolean(result.can_submit);brokerRecoveryMessage='';
      prepared=Boolean(result.can_submit);
      loginStatus(prepared?'请输入 IBKR 账号密码':'正在检查已恢复的 IBKR 会话',!prepared);
    }catch(error){
      if(csrf===session&&generation===brokerGeneration&&$('gateway-dialog').open){
        requireBrokerReset();checkAfterFailure=true;
        brokerRecoveryMessage='重新登录准备结果未确认，请检查后重试。';loginStatus(brokerRecoveryMessage);
      }
    }finally{
      brokerSubmitting=false;brokerControls();
      if(csrf===session&&$('gateway-dialog').open&&!document.hidden){
        if(prepared&&generation===brokerGeneration&&submitAfterPreparation&&$('ibkr-username').value&&$('ibkr-password').value){
          // One explicit click, one credential submission; never replay on an uncertain response.
          $('ibkr-login-form').requestSubmit();
        }else if(checkAfterFailure){
          // One authoritative read after an ambiguous preparation response.
          // Do not automatically submit credentials or repeat the reset.
          brokerPoll=setTimeout(()=>pollBrokerLogin(true),0);
        }else if(!brokerNeedsReset&&!brokerCanRelogin)brokerPoll=setTimeout(pollBrokerLogin,0);
      }
    }
  }
}
$('ibkr-reset').addEventListener('click',resetBrokerLogin);
// Explicitly request native form submission from the button (including WebKit).
// Keep keyboard submit and the one-attempt guard in the shared form handler.
$('ibkr-connect').addEventListener('click',event=>{event.preventDefault();if(!brokerSubmitting&&!brokerPending&&!brokerNeedsReset&&brokerReady)$('ibkr-login-form').requestSubmit();});
$('ibkr-login-form').addEventListener('submit',async event=>{
  event.preventDefault();if(brokerSubmitting||brokerPending||brokerNeedsReset||!brokerReady)return;
  brokerRecoveryMessage='';brokerSubmitting=true;brokerControls();clearTimeout(brokerPoll);loginStatus('正在连接 IBKR…',true);
  const body={attempt_id:crypto.randomUUID(),username:$('ibkr-username').value,password:$('ibkr-password').value};
  clearBrokerFields();const session=csrf,generation=brokerGeneration;
  try{
    const result=await api('/api/gateway-login',body);
    if(csrf!==session||generation!==brokerGeneration||!$('gateway-dialog').open)return;
    brokerPending=['awaiting_confirmation','uncertain'].includes(result.state);brokerUncertain=result.state==='uncertain';brokerStarted=Date.now();
    brokerReady=Boolean(result.can_submit);
    loginStatus(brokerPending?pendingMessage():result.state==='login_rejected'?'账号或密码有误，请重试':result.state==='rate_limited'?'登录过于频繁，请稍后重试':'登录未提交，请重试',brokerPending);
  }catch(error){
    if(csrf===session&&generation===brokerGeneration&&$('gateway-dialog').open){
      if(error.code==='reauth_required'){requireBrokerReset();}
      else{brokerPending=!(error.status===409||error.status===400||error.status===401||error.status===403);brokerUncertain=brokerPending;brokerStarted=Date.now();
      loginStatus(brokerPending?pendingMessage():error.message,brokerPending);}
    }
  }finally{
    delete body.username;delete body.password;brokerSubmitting=false;brokerControls();
    if(csrf===session&&generation===brokerGeneration&&$('gateway-dialog').open&&!document.hidden){
      // Begin the single guarded snapshot immediately after accepted credential
      // submission. Do not wait for another native-window status round trip.
      if(brokerPending)void checkBrokerSnapshot(generation,session);
      // The native window probe shares the owner lease lock. Give independent
      // SDK identity verification priority; rejection detection still polls.
      brokerPoll=setTimeout(pollBrokerLogin,residentMode&&brokerPending?1500:0);
    }
  }
});
$('gateway-advanced').addEventListener('toggle',()=>{
  const active=!brokerOnly&&$('gateway-advanced').open&&$('gateway-dialog').open&&Boolean(csrf);
  $('gateway-frame').hidden=!active;$('gateway-frame').src=active?$('gateway-login').getAttribute('href'):'about:blank';
});
$('gateway-close').addEventListener('click',()=>$('gateway-dialog').close());
$('gateway-finish').addEventListener('click',()=>$('gateway-dialog').close());
$('gateway-dialog').addEventListener('cancel',event=>{if(brokerSubmitting||brokerPending)event.preventDefault();});
$('gateway-dialog').addEventListener('close',()=>{
  clearBrokerLogin();
  if(csrf&&!document.hidden&&navigator.onLine)refresh();
});
$('refresh').addEventListener('click',()=>action(async()=>{
  const btn=$('refresh');btn.setAttribute('aria-busy','true');
  motion(btn,[{transform:'rotate(0deg)'},{transform:'rotate(360deg)'}],{duration:460});
  try{await refresh();}finally{btn.removeAttribute('aria-busy');}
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
$('disconnect-ibkr').addEventListener('click',()=>action(async()=>{
  if(!confirm('断开 IBKR 将结束券商连接，下次需要重新验证。继续？'))return;
  await api('/api/disconnect',{},120000);clearPrivate();ownerReauth=false;ownerUnlock=false;hideCaptcha();$('password-label').hidden=true;$('password').disabled=true;$('password').required=false;$('entry-button').textContent='登录 IBKR';notify('已断开 IBKR；后台预热登录窗口。');
}));
function performancePoints(){
  const stamp=Number(account?.nav_timestamp||account?.timestamp||0);
  let date='';
  if(stamp>0){const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date(stamp*1000));const part=k=>parts.find(p=>p.type===k)?.value;date=part('year')+'-'+part('month')+'-'+part('day');}
  return {date,all:liveHistory(history.portfolio,account?.nav_nzd,date,history.confirmed_through)};
}
function renderChart() {
  renderCalendar();renderRanking();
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
  $('flex-form').hidden=!history.sync_enabled||!history.flex_sync;
  const sync=history.flex_sync||{},labels={not_configured:'尚未配置自动同步',configured:'等待同步',syncing:'正在同步',ready:'自动同步正常',failed:'同步失败'};
  const saved=Boolean(sync.query_id),token=$('flex-token'),query=$('flex-query');
  token.required=!saved;token.placeholder=saved?'已保存，无需重填':'Flex Token';
  if(saved&&!query.value)query.value=sync.query_id;
  $('flex-form').querySelector('button[type=submit]').textContent=saved?'立即同步 / 更新授权':'启用自动同步';
  const failures={flex_1012:'Token 已过期',flex_1015:'Token 或 Query ID 无效',report_validation:'IBKR 报表缺少所需数据或校验失败',network_or_storage:'连接或存储错误'};
  $('flex-status').textContent=(labels[sync.status]||'')+(saved?' · 设置已保存':'')+(sync.last_success?' · 最近成功 '+new Date(sync.last_success*1000).toLocaleString('en-NZ'):'')+(sync.error_code?' · '+(failures[sync.error_code]||'IBKR 返回错误')+' ('+sync.error_code+')':'');
  const {date,all}=performancePoints(),points=range(all,currentRange),inception=currentRange==='ALL'&&history.inception===true,profit=gain(points,inception);
  const provisional=points.at(-1)?.provisional===true;
  const staleHistory=Boolean(date&&history.portfolio.length&&date>history.portfolio.at(-1).date&&!provisional);
  const partialAll=currentRange==='ALL'&&!inception&&points.length>0;
  $('performance-title').textContent=inception?'Investment P&L — Since Inception':partialAll?'Investment P&L — Available History':'Investment P&L';
  updateValue('profit',profit?.amount,profit?money(profit.amount):'—');$('profit').className='profit'+(profit?profit.amount>=0?' positive':' negative':'');
  const percent=profit?.percent;
  updateValue('profit-return',percent,percent==null?'—':(percent>0?'+':'')+fmt.format(percent)+'%');
  $('profit-return').className='profit-return'+(percent==null?'':percent>=0?' positive':' negative');
  $('profit-detail').textContent=profit?`${partialAll?'Observed net cash flows (not lifetime net deposits)':'Net Deposits & Withdrawals'} ${money(profit.deposits)} · ${profit.start} — ${profit.end}${provisional?' · Intraday (cash flows pending)':''}${partialAll?' · Lifetime net deposits unverified':''}${staleHistory?' · Last confirmed statement':''}`:'No performance data';
  const benchmark=history.benchmarks.find(b=>b.id===selected),shared=benchmark?comparison(points,benchmark.points):[];
  indexOnly=Boolean(benchmark&&points.length<2);
  plotted=indexOnly?indexCurve(range(benchmark.points,currentRange)):shared.length?shared:portfolioCurve(points,inception);selectedPoint=0;
  const comparisonReturn=benchmark?benchmarkSummary(indexOnly?plotted:shared,indexOnly,provisional?points.at(-1).date:null):null;
  const signedPercent=n=>n==null?'—':(n>0?'+':'')+fmt.format(n)+'%';
  $('benchmark-summary').hidden=!benchmark;
  $('benchmark-summary-name').textContent=benchmark?benchmarkNames[selected]:'Benchmark';
  $('benchmark-return').textContent=signedPercent(comparisonReturn?.benchmark);
  $('matched-portfolio-return').textContent=signedPercent(comparisonReturn?.portfolio);
  $('matched-portfolio-metric').hidden=indexOnly;
  $('benchmark-summary-period').textContent=comparisonReturn
    ?`${comparisonReturn.start} — ${comparisonReturn.end} · ${indexOnly?'Index only · no portfolio history':'Common confirmed dates'}`
    :'No common confirmed dates';
  $('benchmark-label').textContent=benchmark?(benchmark.method==='INDEX_LEVEL_LOCAL'?'Benchmark · '+benchmark.currency+' Local Index':'Benchmark · NZD Total Return'):'Benchmark';
  const values=plotted.flatMap(p=>[p.value,...(p.benchmark===undefined?[]:[p.benchmark])]),bounds=[Math.min(0,...values),Math.max(0,...values)];
  $('portfolio-path').setAttribute('d',indexOnly?'':path(plotted,'value',900,300,bounds));
  $('benchmark-path').setAttribute('d',indexOnly?path(plotted,'value',900,300,bounds):shared.length?path(shared.filter(p=>p.benchmark!==undefined),'benchmark',900,300,bounds,plotted.length):'');
  $('chart-empty').hidden=plotted.length>1;$('crosshair').setAttribute('hidden','');
  $('chart-tooltip').textContent='Touch chart to view returns';
  $('chart-dates').textContent=plotted.length?`${plotted[0].date} — ${plotted.at(-1).date}${benchmark&&!shared.length&&!indexOnly?' · No common benchmark dates':''}${benchmark?' · '+benchmark.source:''}`:'';
  $('chart').setAttribute('tabindex','0');
}
function showPoint(fraction){const p=nearest(plotted,fraction);if(!p)return;selectedPoint=plotted.indexOf(p);$('chart-tooltip').textContent=`${p.date} · ${indexOnly?'Benchmark':'Portfolio'} ${fmt.format(p.value)}%${p.benchmark===undefined?'':` · Benchmark ${fmt.format(p.benchmark)}%`}`;const x=20+selectedPoint*860/Math.max(1,plotted.length-1);$('crosshair').setAttribute('x1',x);$('crosshair').setAttribute('x2',x);$('crosshair').removeAttribute('hidden');}
$('chart').addEventListener('pointerdown',event=>{$('chart').setPointerCapture(event.pointerId);const r=$('chart').getBoundingClientRect();showPoint(((event.clientX-r.left)/r.width*900-20)/860);});
$('chart').addEventListener('pointermove',event=>{if(event.pointerType==='mouse'||event.buttons){const r=$('chart').getBoundingClientRect();showPoint(((event.clientX-r.left)/r.width*900-20)/860);}});
$('chart').addEventListener('keydown',event=>{if(['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();showPoint((selectedPoint+(event.key==='ArrowRight'?1:-1))/Math.max(1,plotted.length-1));}});
$('benchmark').addEventListener('change',()=>{remember('benchmark',$('benchmark').value);renderChart();reveal($('chart'));});
document.querySelectorAll('[data-range]').forEach(button=>button.addEventListener('click',()=>{currentRange=button.dataset.range;remember('range',currentRange);document.querySelectorAll('[data-range]').forEach(b=>b.classList.toggle('selected',b===button));renderChart();reveal($('chart'));}));

addEventListener('offline',()=>{clearTimeout(poll);clearAccount('网络离线');notify('离线状态，未缓存账户数据');});
addEventListener('online',()=>{if(csrf){if($('gateway-dialog').open)pollBrokerLogin();else refresh();}});
document.addEventListener('visibilitychange',()=>{clearTimeout(poll);clearTimeout(brokerPoll);clearTimeout(brokerIdentityPoll);if(document.hidden){clearBrokerFields();clearAccount('正在检查连接',true);}else if(csrf){if($('gateway-dialog').open){if(residentMode&&brokerPending&&!brokerSubmitting)void checkBrokerSnapshot(brokerGeneration,csrf);pollBrokerLogin();}else refresh();}});

let calendarView=preferences.calendarView||'month',calendarMetric=preferences.calendarMetric||'both',calendarDate=preferences.calendarDate||'',calendarSelected=preferences.calendarSelected||'';
const monthLabel=(key)=>new Intl.DateTimeFormat('en-NZ',{month:'short',year:'numeric',timeZone:'UTC'}).format(new Date(key+'-01T00:00:00Z'));
const sign=(n)=>n>0?'+':n<0?'−':'';
const pnlTone=n=>n>0?'pnl-positive':n<0?'pnl-negative':'pnl-neutral';
const pnlMoney=(n,compact=false)=>n==null?'—':sign(n)+(compact?new Intl.NumberFormat('en-NZ',{notation:'compact',maximumFractionDigits:2}).format(Math.abs(n)):new Intl.NumberFormat('en-NZ',{minimumFractionDigits:2,maximumFractionDigits:2}).format(Math.abs(n)));
const pnlPercent=n=>n==null?'—':sign(n)+Math.abs(n).toFixed(2)+'%';
function selectPage(page){
  const previous=document.querySelector('[data-page][aria-current="page"]')?.dataset.page;
  document.querySelectorAll('[data-view]').forEach(el=>el.hidden=el.dataset.view!==page);
  document.querySelectorAll('[data-page]').forEach(el=>{if(el.dataset.page===page)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');});
  $('page-label').textContent=page==='overview'?'OVERVIEW':'ANALYSIS';
  $('page-title').textContent=page==='calendar'?'P&L Calendar':page==='ranking'?'P&L Ranking':'Portfolio';
  if(page==='calendar')renderCalendar();
  if(page==='ranking')renderRanking();
  if(previous!==page){
    const view=document.querySelector('[data-view="'+page+'"]');
    reveal($('page-title'));
    if(view)Array.from(view.querySelectorAll('.card')).slice(0,5).forEach((card,i)=>reveal(card,Math.min(i*55,220)));
  }
}
function calendarDefault(){
  const now=new Date(),latest=performancePoints().all.at(-1)?.date;
  return (latest||now.toISOString()).slice(0,7);
}
function calendarDetail(label,data){
  const el=$('pnl-detail');el.replaceChildren();
  if(!data){el.hidden=true;return;}
  el.hidden=false;
  el.append(node('h3',label),node('p',data.days>1?'Statement interval: '+data.start+' → '+data.date+' (not a single-day observation)':'Statement coverage: '+data.start+' → '+(data.end||data.date),'muted'));
  if(data.provisional)el.append(node('p','Intraday estimate · cash flows pending confirmation','muted'));
  for(const [name,val,tone] of [['P&L','NZ$ '+pnlMoney(data.amount),pnlTone(data.amount)],['Return',pnlPercent(data.percent),pnlTone(data.percent)],['Starting NAV','NZ$ '+fmt.format(data.starting),''],['Ending NAV','NZ$ '+fmt.format(data.ending),''],['Net cash flow','NZ$ '+pnlMoney(data.flow),'']]){
    const row=node('div','','pnl-detail-row');row.append(node('span',name,'muted'),node('strong',val,tone));el.append(row);
  }
}
function renderCalendar(){
  if(!calendarDate)calendarDate=calendarDefault();
  const [year,month]=calendarDate.split('-').map(Number),annual=calendarView==='year',prefix=annual?String(year):calendarDate;
  const {all:points}=performancePoints(),live=points.at(-1)?.provisional?points.at(-1):null;
  const signature=[calendarDate,calendarView,calendarMetric,calendarSelected,history.confirmed_through,history.inception,live?.date,live?.value].join('|');
  if(calendarPoints===history.portfolio&&calendarSignature===signature)return;
  const periodChanged=calendarSignature.split('|').slice(0,2).join('|')!==signature.split('|').slice(0,2).join('|');
  calendarPoints=history.portfolio;calendarSignature=signature;
  const periods=calendarPeriods(points,true),selection=calendarSelection(periods,prefix),selected=selection.included,total=selection.total;
  $('pnl-period').hidden=annual;$('pnl-year').hidden=!annual;$('pnl-period').value=calendarDate;
  const firstYear=Math.min(year,Number(points[0]?.date.slice(0,4)||year)),lastYear=Math.max(year,new Date().getUTCFullYear(),Number(points.at(-1)?.date.slice(0,4)||year));
  const yearSelect=$('pnl-year');yearSelect.replaceChildren(...Array.from({length:lastYear-firstYear+1},(_,i)=>{const y=String(lastYear-i),o=node('option',y);o.value=y;return o;}));yearSelect.value=String(year);
  $('pnl-period-label').textContent=(annual?String(year):monthLabel(calendarDate))+(selection.excluded?' Partial P&L':' P&L')+' · NZD'+(total?.provisional?' · Intraday':'');
  for(const [id,value,formatter] of [['pnl-total',total?.amount,pnlMoney],['pnl-return',total?.percent,pnlPercent]]){const e=$(id);if(periodChanged)previousValues.delete(id);e.className=pnlTone(value);updateValue(id,value,formatter(value));}
  const grid=$('pnl-grid');grid.replaceChildren();grid.classList.toggle('pnl-year-grid',annual);$('pnl-weekdays').hidden=annual;
  const cells=annual?Array.from({length:12},(_,i)=>year+'-'+String(i+1).padStart(2,'0')):calendarMonth(year,month);
  let picked=null,pickedLabel='';
  const dailyByDate=new Map(selected.map(p=>[p.date,p]));
  for(const key of cells){
    if(!key){grid.append(node('div','','pnl-blank'));continue;}
    const label=annual?monthLabel(key).split(' ')[0]:String(Number(key.slice(-2)));
    const data=annual?calendarSelection(periods,key).total:dailyByDate.get(key);
    const multi=!annual&&data?.days>1;
    const cell=node('button','','pnl-cell '+(data?pnlTone(data.amount):'pnl-empty'));
    cell.type='button';cell.dataset.date=key;cell.disabled=!data;
    cell.append(node('span',label+(multi?'*':'')+(data?.provisional?' †':''),'pnl-day'));
    if(data){
      if(calendarMetric!=='return')cell.append(node('strong',pnlMoney(data.amount,true),'pnl-cell-amount'));
      if(calendarMetric!=='amount')cell.append(node('span',pnlPercent(data.percent),'pnl-cell-return'));
      cell.setAttribute('aria-label',key+' P&L NZD '+pnlMoney(data.amount)+', return '+pnlPercent(data.percent)+(multi?', multiple days':'')+(data.provisional?', intraday estimate, cash flows pending':''));
      cell.setAttribute('aria-pressed',String(calendarSelected===key));
      cell.addEventListener('click',()=>{calendarSelected=key;remember('calendarSelected',key);remember('calendarDate',calendarDate);renderCalendar();});
      if(calendarSelected===key){picked=data;pickedLabel=annual?monthLabel(key):key;}
    }else{cell.append(node('span','—','pnl-cell-return'));cell.setAttribute('aria-label',key+' no confirmed P&L');}
    grid.append(cell);
  }
  const intervalCount=selected.filter(p=>p.days>1).length;
  const confirmedCount=selected.filter(p=>!p.provisional).length;
  const coverage=total?'Confirmed through '+(history.confirmed_through||points.at(-1)?.date||total.end)+' · '+confirmedCount+' statement intervals'+(intervalCount?' · '+intervalCount+' multi-day intervals*':'')+' · Coverage '+total.start+' → '+total.end+(total.provisional?' · † Intraday estimate (cash flows pending)':''):'No confirmed statement P&L for this period.';
  $('pnl-coverage').textContent=coverage+(selection.excluded?' · Partial coverage: '+selection.excluded+' cross-period interval(s) excluded; exact period P&L unavailable.':'')+(points.length&&!history.inception?' · Available history only; inception incomplete.':'');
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
  const period=$('ranking-period').value,latest=history.confirmed_through||history.portfolio.at(-1)?.date||new Date().toISOString().slice(0,10);
  const key=period==='ALL'?'ALL':period==='YTD'?latest.slice(0,4):latest.slice(0,7);
  const open=period==='OPEN',live=period==='LIVE';
  const current=rankDailyPositions(account?.holdings||[]);
  const result=live?current:open?rankOpenPositions(account?.holdings||[]):rankPnl(history.ranking_days||[],key);
  const expected=(history.inception?history.portfolio:history.portfolio.slice(1)).filter(p=>key==='ALL'||p.date.startsWith(key));
  const missingCount=expected.filter(p=>!result.ranges.some(r=>r.start<=p.date&&p.date<=r.end)).length;
  const missing=missingCount>0;
  const archive=history.flex_sync?.ranking_status;
  const archiveLabel={pending:'Archive scan pending',backfilling:'Backfilling older reports',rate_limited:'IBKR rate limit · automatic retry',retry_pending:'Archive request failed · automatic retry',partial:'Archive scanned · missing source dates remain',complete:'Archive scan complete'}[archive]||'';
  const has=result.days.length>0;
  $('ranking-current-shortcut').hidden=open||live||has;
  $('ranking-live-shortcut').hidden=live;
  $('ranking-live-shortcut').textContent=current.available?'View Live Daily P&L · '+new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(current.timestamp*1000))+' ET':'View Live Daily P&L';
  $('ranking-profit').textContent=has?pnlMoney(result.profit):'—';
  $('ranking-loss').textContent=has?pnlMoney(result.loss):'—';
  $('ranking-coverage').textContent=live?(account?(has?'Broker daily P&L · current holdings only · '+result.available+' available · '+result.missing+' unavailable · updated '+new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',dateStyle:'medium',timeStyle:'medium'}).format(new Date(result.timestamp*1000))+' ET · broker reset schedule; not added to settled MTM':'Waiting for current broker daily P&L; no unverified or stale values shown.'):'Connect IBKR to load live daily P&L'):open?(account?(has?'Current holdings · broker-reported unrealized P&L · '+result.available+' available'+(result.missing?' · '+result.missing+' unavailable':''):'No current holding P&L returned by IBKR'):'Connect IBKR to load current holdings') : has?'Available MTM reports: '+result.ranges[0].start+' → '+result.ranges.at(-1).end+' · '+result.days.length+' non-overlapping report intervals · '+(missing?'Partial coverage; missing days are excluded.':'Coverage limited to received reports.'):(historyRunning||!lastHistoryRead?'Loading historical reports…':['configured','syncing'].includes(history.flex_sync?.status)?'Synchronizing Flex reports…':history.flex_sync?.status==='failed'?'Flex sync failed. Retry from Portfolio.':'No verified historical security P&L. Current Holdings is available separately; enable MTM fields below.');
  if(!open&&!live){
    const coverage=$('ranking-coverage');
    coverage.textContent+=(expected.length?' · '+(expected.length-missingCount)+'/'+expected.length+' NAV dates covered':'')+(key==='ALL'&&!history.inception?' · Inception not yet verified':'')+(archiveLabel?' · '+archiveLabel:'');
  }
  const list=$('ranking-list');
  for(const b of document.querySelectorAll('[data-ranking-mode]'))b.setAttribute('aria-pressed',String(b.dataset.rankingMode===rankingMode));
  const rows=result[rankingMode];
  const signature=JSON.stringify([period,rankingMode,has,rows]);
  if(signature===rankingSignature)return;
  const modeChanged=JSON.parse(rankingSignature||'[]').slice(0,2).join('|')!==[period,rankingMode].join('|');
  rankingSignature=signature;list.replaceChildren();
  if(!rows.length){list.append(node('p',has?'No '+(rankingMode==='gains'?'profitable':'loss-making')+' securities in available reports.':'Ranking unavailable','muted'));return;}
  const max=Math.max(...rows.map(r=>Math.abs(r.amount)));
  rows.forEach((r,i)=>{
    const item=node('div','','ranking-row');item.dataset.conid=r.conid;
    const head=node('div','','ranking-row-head');head.append(node('span',String(i+1),'ranking-number'),node('strong',r.symbol,'ranking-symbol'),node('strong','NZ$ '+pnlMoney(r.amount),pnlTone(r.amount)));
    const track=node('div','','ranking-track'),bar=node('progress','','ranking-bar '+pnlTone(r.amount));bar.max=max;bar.value=Math.abs(r.amount);bar.setAttribute('aria-label',r.symbol+' relative P&L magnitude');track.append(bar);
    item.append(head,track);list.append(item);
    if(modeChanged&&i<8){reveal(item,i*25);motion(bar,[{transform:'scaleX(.04)',opacity:.5},{transform:'scaleX(1)',opacity:1}],{duration:360,delay:i*25});}
  });
}
document.querySelectorAll('[data-ranking-mode]').forEach(b=>b.addEventListener('click',()=>{rankingMode=b.dataset.rankingMode;remember('rankingMode',rankingMode);renderRanking();}));
$('ranking-period').addEventListener('change',()=>{remember('rankingPeriod',$('ranking-period').value);renderRanking();});
$('ranking-live-shortcut').addEventListener('click',()=>{$('ranking-period').value='LIVE';remember('rankingPeriod','LIVE');renderRanking();});
$('ranking-current-shortcut').addEventListener('click',()=>{$('ranking-period').value='OPEN';remember('rankingPeriod','OPEN');renderRanking();});
$('ranking-period').value=preferences.rankingPeriod||'OPEN';
document.querySelectorAll('[data-range]').forEach(b=>b.classList.toggle('selected',b.dataset.range===currentRange));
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
    h=await api('/health',undefined,10000);captchaSitekey=h.captcha_sitekey||null;brokerOnly=h.login_mode==='broker';residentMode=h.resident_gateway&&h.owner_gate;$('disconnect-ibkr').hidden=!residentMode;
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
    const s=await api('/api/session');csrf=s.csrf;$('login-card').hidden=true;$('workspace').hidden=false;document.querySelector('[data-page="calendar"]').hidden=false;document.querySelector('[data-page="ranking"]').hidden=false;$('gateway-open').hidden=brokerOnly;selectPage(preferences.page||'overview');
    entryReady=true;entryControls();finishStartup();
    if(brokerOnly&&residentMode&&s.broker_submitted===false){gatewayButtons(false);$('gateway-open').click();}else if(brokerOnly){gatewayButtons(false,true);await refresh();}else await refresh();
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

