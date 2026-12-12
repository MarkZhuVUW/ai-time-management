"use strict";
const $=id=>document.getElementById(id);
let token="",state=null;
const message=t=>{$("message").textContent=t;};
async function api(path,data){
  const response=await fetch(path,{method:data===undefined?"GET":"POST",headers:{Authorization:"Bearer "+token,...(data===undefined?{}:{"Content-Type":"application/json"})},...(data===undefined?{}:{body:JSON.stringify(data)})});
  const result=await response.json();
  if(!response.ok){if(response.status===401){token="";state=null;$("workspace").hidden=true;$("login").hidden=false;$("issuedValue").textContent="";$("accountCodeOut").textContent="";}throw new Error(result.error||"Request failed");}
  return result;
}
function safe(f){return async e=>{if(e)e.preventDefault();$("message").setAttribute("aria-busy","true");try{await f(e);message(state?.gateway?.configured?(state.gateway.available?"操作成功 · 节点已同步":"操作已记录 · 节点同步待重试"):"操作成功 · 本地状态");}catch(error){message(error.message);}finally{$("message").removeAttribute("aria-busy");}};}
const date=ts=>new Date(ts*1000).toLocaleString();
const money=p=>p.currency+" "+(p.price_cents/100).toFixed(2);
function button(label,action){const b=document.createElement("button");b.type="button";b.textContent=label;b.onclick=safe(action);return b;}
function rows(id,data,describe){const box=$(id);box.replaceChildren();if(!data.length){box.textContent="暂无记录";return;}for(const x of data){const [name,detail,buttons=[]]=describe(x),entry=document.createElement("div"),left=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("p"),right=document.createElement("div");entry.className="entry";title.textContent=name;meta.textContent=detail;left.append(title,meta);right.append(...buttons);entry.append(left,right);box.append(entry);}}
async function mutate(path,data){await api(path,data);await load();}
function options(selector,items,label){document.querySelectorAll(selector).forEach(select=>{const current=select.value;select.replaceChildren();const placeholder=document.createElement("option");placeholder.value="";placeholder.textContent="请选择";select.append(placeholder);for(const x of items){const o=document.createElement("option");o.value=x.id;o.textContent=label(x);select.append(o);}if(items.some(x=>x.id===current))select.value=current;});}
async function load(){
 state=await api("/api/state");
 const gateway=state.gateway;
 if(gateway?.configured){$("mode").textContent=gateway.available?"节点已同步":"节点同步待重试";document.querySelector("#workspace > .notice").textContent=gateway.available?"已连接真实节点；设备下发、到期和流量额度由节点执行。":gateway.error||"等待节点同步";}
 $("gatewaySync").hidden=!gateway?.configured;
 rows("productRows",state.products||[],p=>[p.name+" · "+p.name_zh,p.local_available?(gateway?.configured?(gateway.available?(gateway.node_enabled===false?"海外出口 · 节点已停用":"海外出口 · 节点已同步"):"海外出口 · 节点同步中"):"开发中 · 海外出口 · 尚未部署"):"规划中 · 中国大陆出口 · 未开放"]);
 const capacity=state.global_capacity||{};
 if(gateway?.available){$("capacityPreview").textContent="Global VPN 节点容量："+(capacity.planned_capacity||0)+" / 已下发设备："+gateway.peers.length+" · 节点已同步";}else $("capacityPreview").textContent="Global VPN 规划容量："+(capacity.planned_capacity||0)+" / 本地有效设备："+(capacity.eligible_local_peers||0)+" / 缺口："+(capacity.capacity_shortfall||0)+" · 未连接节点，未分配";
 const users=new Map(state.users.map(x=>[x.id,x.email])),plans=new Map(state.plans.map(x=>[x.id,x.name]));
 const active=state.subscriptions.filter(s=>s.expires>state.now&&state.users.some(u=>u.id===s.user_id&&u.enabled));
 $("metrics").replaceChildren(...[["用户",state.users.length],["有效订阅",active.length],["设备",state.devices.filter(d=>d.enabled).length],["真实流量",gateway?.available?"节点计量":"未接入"]].map(([label,value])=>{const d=document.createElement("div"),t=document.createElement("strong");d.className="metric";t.textContent=value;d.append(t,document.createTextNode(label));return d;}));
 rows("userRows",state.users,u=>{const s=state.subscriptions.find(x=>x.user_id===u.id);return [u.email,(u.enabled?"启用":"停用")+(s?" · "+plans.get(s.plan_id)+" · 到期 "+date(s.expires):" · 无订阅"),[button(u.enabled?"停用":"启用",()=>mutate("/api/user-enabled",{id:u.id,enabled:!u.enabled})),...(u.enabled?[button("签发客户令牌",async()=>{const r=await api("/api/customer-token",{id:u.id});$("issuedValue").textContent=r.token;$("issuedToken").hidden=false;await load();})]:[]),button("撤销客户令牌",async()=>{await mutate("/api/customer-token-revoke",{id:u.id});$("clearIssued").click();}),...(s?[button("取消订阅",()=>mutate("/api/cancel",{id:u.id}))]:[])]];});
 rows("planRows",state.plans,p=>[p.name,(p.product_id==="global_vpn"?"Global VPN · ":"")+" "+money(p)+" / "+p.days+"天 · "+p.quota_bytes/1e9+" GB · "+p.device_limit+"台 · "+(p.enabled?"启用":"停售"),[button(p.enabled?"停售":"启售",()=>mutate("/api/plan-enabled",{id:p.id,enabled:!p.enabled}))]]);
 rows("receiptRows",state.receipts,r=>[r.ref,(users.get(r.user_id)||"")+" · "+r.currency+" "+(r.amount_cents/100).toFixed(2)+" · "+date(r.created)+" · 手动登记"]);
 rows("deviceRows",state.devices,d=>[d.name,(users.get(d.user_id)||"")+" · "+d.address+" · "+(d.enabled?(gateway?.peers?.find(p=>p.id===d.id)?.connected?"已连接":gateway?.peers?.some(p=>p.id===d.id)?"已下发":"已登记，未下发"):gateway?.configured?"已撤销":"已撤销，未下发"),d.enabled?[button("撤销",()=>mutate("/api/revoke",{id:d.id}))]:[]]);
 rows("sandboxRows",state.sandbox_orders||[],o=>[o.id,o.status+" · "+o.currency+" "+(o.amount_cents/100).toFixed(2)+" · 测试订单",state.sandbox_configured&&["paid","partially_refunded"].includes(o.status)?[button("测试退款",async()=>{if(confirm("仅对 Stripe 测试订单退款，继续？"))await mutate("/api/sandbox-refund",{order_id:o.id});})]:[]]);
 rows("usageRows",Object.entries(state.usage_reports||{}),([id,u])=>[users.get(id),u.usage_uncertain?"计数中断，待管理员核对":u.available?(u.imported_bytes/1e9).toFixed(2)+" GB / "+u.quota_bytes/1e9+" GB · "+(u.quota_exceeded?"额度已用尽":u.enforced?"节点计量执行中":"未实时执行"):"无真实流量记录",u.usage_uncertain?[button("核对并恢复",async()=>{if(confirm("部分计数区间无法确认。确认接受已记录流量并恢复服务？未知流量不会被编造。"))await mutate("/api/usage-gap-acknowledge",{user_id:id,confirm:true});})]:[]]);
 options('#usageForm select[name="device_id"]',state.devices,d=>d.name+" · "+users.get(d.user_id));
 rows("nodeRows",state.nodes||[],n=>[n.name,(n.product_id==="global_vpn"?"Global VPN · ":"")+n.region+" · "+n.endpoint+(n.connected?" · 节点已同步 · ":" · 实时状态未知 · ")+(n.last_imported_observation?n.last_imported_observation.status+(n.observation_stale?"（过期）":"（人工导入）"):"无观测"),[button(n.enabled?"停用登记":"启用登记",()=>mutate("/api/node-enabled",{id:n.id,enabled:!n.enabled}))]]);
 options('#nodeObservation select[name="node_id"]',state.nodes||[],n=>n.name);
 rows("businessRows",Object.entries(state.accounting?.currencies||{}),([currency,v])=>[currency,"登记收入 "+(v.manual_receipts_cents/100).toFixed(2)+" · 支出 "+(v.manual_expenses_cents/100).toFixed(2)+" · 净额 "+(v.recorded_net_cents/100).toFixed(2)]);
 rows("expenseRows",state.accounting?.expenses||[],r=>[r.reference,r.category+" · "+r.currency+" "+(r.amount_cents/100).toFixed(2)]);
 rows("reminderRows",state.reminders||[],r=>[r.email,r.plan+" · "+r.days_left+"天后到期 · 未发送",[button("标记已审阅",()=>mutate("/api/reminder-review",r))]]);
 rows("privacyRows",state.privacy_cases||[],r=>[r.email+" · "+r.kind,r.status+" · "+date(r.created),r.status==="pending"?[button("标记已审阅",()=>mutate("/api/privacy/review",{id:r.id,decision:"reviewed"})),button("拒绝",()=>mutate("/api/privacy/review",{id:r.id,decision:"declined"})),...(r.kind==="closure"?[button("关闭账户",async()=>{if(confirm("确认关闭账户并撤销设备和凭据？财务记录保留，不自动退款。"))await mutate("/api/privacy/review",{id:r.id,decision:"close_account",confirm:true});})]:[])]:[]]);
 rows("auditRows",state.audit,a=>[a.action,a.target+" · "+date(a.created)]);
 options('select[name="user_id"]',state.users.filter(u=>u.enabled),u=>u.email);
 options('select[name="plan_id"]',state.plans.filter(p=>p.enabled),p=>p.name+" · "+money(p));
 options('#configForm select[name="id"]',state.devices.filter(d=>d.enabled),d=>d.name+" · "+users.get(d.user_id));
}
function data(form){const result=Object.fromEntries(new FormData(form));for(const x of form.querySelectorAll('input[type="number"]'))result[x.name]=Number(result[x.name]);return result;}
$("loginForm").onsubmit=safe(async()=>{token=$("token").value;$("token").value="";try{await load();$("login").hidden=true;$("workspace").hidden=false;}catch(e){token="";throw e;}});
$("logout").onclick=()=>{token="";state=null;location.reload();};
$("refresh").onclick=safe(load);
$("gatewaySync").onclick=safe(async()=>{await api("/api/gateway-sync",{});await load();});
$("clearIssued").onclick=()=>{$("issuedValue").textContent="";$("issuedToken").hidden=true;};
for(const form of document.querySelectorAll("form[data-api]"))form.onsubmit=safe(async()=>{await mutate(form.dataset.api,data(form));form.reset();});
$("accountCode").onsubmit=safe(async()=>{const r=await api("/api/account/code",data($("accountCode")));$("accountCodeOut").textContent=r.code;$("accountCodeOut").hidden=false;});
$("clearAccountCode").onclick=()=>{$("accountCodeOut").textContent="";$("accountCodeOut").hidden=true;};
$("nodeObservation").onsubmit=safe(async()=>{await mutate("/api/node-observation",data($("nodeObservation")));$("nodeObservation").reset();});
$("usageForm").onsubmit=safe(async()=>{await mutate("/api/usage-import",data($("usageForm")));$("usageForm").reset();});
$("configForm").onsubmit=safe(async()=>{const r=await api("/api/config",data($("configForm")));$("configOut").textContent=r.template;$("configOut").hidden=false;});
$("export").onclick=safe(async()=>{const d=await api("/api/desired"),url=URL.createObjectURL(new Blob([JSON.stringify(d,null,2)],{type:"application/json"})),a=document.createElement("a");a.href=url;a.download="vpn-desired.json";a.click();URL.revokeObjectURL(url);});
for(const b of document.querySelectorAll("nav button"))b.onclick=()=>{for(const t of document.querySelectorAll("nav button")){t.setAttribute("aria-current",String(t===b));$(t.dataset.tab).hidden=t!==b;}};
document.querySelector("nav button").click();
