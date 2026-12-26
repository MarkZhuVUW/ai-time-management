"use strict";
const $=id=>document.getElementById(id);
let token="",fullConfig=null,connectionReady=false,gatewayState=null;
const configNotice=document.createElement("p");
configNotice.id="configNotice";configNotice.className="notice";configNotice.hidden=true;
configNotice.setAttribute("role","status");$("config").before(configNotice);
function clearOutput(){fullConfig=null;configNotice.hidden=true;configNotice.textContent="";$("config").textContent="";$("config").hidden=true;$("qrBox").hidden=true;$("qrImage").removeAttribute("src");}
function clearPrivate(){window.VpnOnboarding.clear();clearOutput();}
const msg=t=>$("message").textContent=t;
const safe=f=>async e=>{
 e?.preventDefault();$("message").setAttribute("aria-busy","true");
 try{
  const outcome=await f();
  msg(outcome??(gatewayState?.configured?(gatewayState.available?"操作成功 · 节点已同步":"操作已记录 · 节点同步待重试"):"操作成功 · 本地状态"));
 }catch(err){msg(err.message);}finally{$("message").removeAttribute("aria-busy");}
};
async function request(url,options,recovery){
 try{return await fetch(url,options);}
 catch{throw Error("网络连接中断，"+recovery);}
}
async function responseData(r,recovery){
 if(r.status>=500)throw Error("服务暂时不可用，"+recovery);
 let d;
 try{d=await r.json();}catch{throw Error("服务响应异常，"+recovery);}
 if(!r.ok)throw Error(d?.error||"请求失败，"+recovery);
 return d;
}
async function api(path,data){
 const session=token;
 const recovery=$("workspace").hidden?"请稍后重新登录。":data===undefined?"请刷新重试。":"操作结果尚未确认，请先刷新核对，避免重复提交。";
 const r=await request("/api/customer/"+path,{method:data===undefined?"GET":"POST",headers:{Authorization:"Bearer "+session,...(data===undefined?{}:{"Content-Type":"application/json"})},...(data===undefined?{}:{body:JSON.stringify(data)})},recovery);
 if(session!==token)throw Error("登录状态已变化，请核对当前账户。");
 // A proxy may send an empty or HTML 401. Clear local output before parsing anything.
 if(r.status===401){
  const signingIn=$("workspace").hidden;
  token="";connectionReady=false;gatewayState=null;clearPrivate();
  $("deviceForm").reset();$("checkoutLink").hidden=true;$("checkoutLink").removeAttribute("href");
  $("gatewayMode").textContent="登录后查看连接状态";
  $("workspace").hidden=true;$("login").hidden=false;
  throw Error(signingIn?"登录信息无效或已过期，请重新登录。":"登录已失效，请重新登录。");
 }
 const d=await responseData(r,recovery);
 if(session!==token)throw Error("登录状态已变化，请核对当前账户。");
 return d;
}
function row(parent,title,detail,action,label="撤销"){const el=document.createElement("div"),left=document.createElement("div"),strong=document.createElement("strong"),p=document.createElement("p");el.className="entry";strong.textContent=title;p.textContent=detail;left.append(strong,p);el.append(left);if(action){const b=document.createElement("button");b.textContent=label;b.type="button";b.onclick=safe(action);el.append(b);}parent.append(el);}
const date=t=>new Date(t*1000).toLocaleString();
const price=p=>p.currency+" "+(p.price_cents/100).toFixed(2);
const data=form=>Object.fromEntries(new FormData(form));
async function load(){clearOutput();connectionReady=false;$("configForm").querySelector("button").disabled=true;const s=await api("state");gatewayState=s.gateway||null;if(gatewayState?.configured){$("gatewayMode").textContent=gatewayState.available?"节点已同步":"节点同步待重试";document.querySelector("#workspace > .notice").textContent=gatewayState.available?"设备配置已接入真实节点；连接状态以设备最近握手为准。":gatewayState.error||"等待节点同步";}$("productRows").replaceChildren();for(const product of s.products||[])row($("productRows"),product.name+" · "+product.name_zh,product.local_available?(gatewayState?.configured?(gatewayState.available?(gatewayState.node_enabled===false?"海外出口 · 节点已停用":"海外出口 · 节点已同步"):"海外出口 · 节点同步中"):"海外出口 · 本地开发模式"):"中国大陆出口 · 规划中，未开放");$("account").textContent=s.email;const p=s.subscription;const usage=s.usage||{};const connection=s.connection||{};connectionReady=Boolean(connection.configured&&s.active&&!usage.quota_exceeded&&!usage.usage_uncertain);$("connectionStatus").textContent=!s.active?"订阅有效后可生成配置":usage.usage_uncertain?"计数中断，请管理员核对后恢复":usage.quota_exceeded?"已导入流量达到额度，暂不能生成配置":connection.configured?"节点："+connection.name+(gatewayState?.available?" · 节点已同步":" · 配置尚未下发"):connection.reason==="multiple_nodes"?"请管理员仅启用一个 Global VPN 节点":"等待管理员登记节点";$("usage").textContent=usage.available?(usage.gateway_bytes!==null&&usage.gateway_bytes!==undefined?"实测流量 ":"已导入流量 ")+(usage.imported_bytes/1e9).toFixed(2)+" GB / "+(usage.quota_bytes/1e9)+" GB · "+(usage.enforced?"节点执行中":"未实时执行"):"尚无真实流量导入";$("subscription").textContent=p?p.name+" · "+(s.active?"有效":"已到期")+" · "+date(p.expires)+" · "+p.quota_bytes/1e9+" GB"+(usage.enforced?"（节点执行中）":"（未执行）"):"暂无订阅";for(const id of ["plans","devices","receipts","sandboxOrders"])$(id).replaceChildren();for(const p of s.plans)row($("plans"),p.name,price(p)+" / "+p.days+"天 · "+p.device_limit+"台",s.sandbox_configured&&p.price_cents>0?async()=>{const r=await api("checkout",{plan_id:p.id});showCheckout(r);await load();}:null,"测试付款");for(const o of s.sandbox_orders||[])row($("sandboxOrders"),"测试订单 · "+o.status,o.currency+" "+(o.amount_cents/100).toFixed(2),s.sandbox_configured?async()=>{if(o.session_id){await api("reconcile",{order_id:o.id});}else{showCheckout(await api("checkout",{order_id:o.id}));}await load();}:null,o.session_id?"测试对账":"重试结算");const select=$("configForm").elements.id;select.replaceChildren();for(const d of s.devices){row($("devices"),d.name,d.address+" · "+(d.enabled?(gatewayState?.peers?.find(p=>p.id===d.id)?.connected?"已连接":gatewayState?.peers?.some(p=>p.id===d.id)?"已下发":"待下发"):"已撤销"),d.enabled?async()=>{await api("revoke",{id:d.id});clearPrivate();await load();}:null);if(d.enabled){const o=document.createElement("option");o.value=d.id;o.textContent=d.name;select.append(o);}}$("configForm").querySelector("button").disabled=!connectionReady||!select.options.length;for(const r of s.receipts)row($("receipts"),r.ref,r.currency+" "+(r.amount_cents/100).toFixed(2)+" · "+date(r.created));$("privacyCases").replaceChildren();for(const r of s.privacy_cases||[])row($("privacyCases"),r.kind,r.status+" · "+date(r.created));}
$("loginForm").onsubmit=safe(async()=>{token=$("token").value;$("token").value="";try{await load();$("login").hidden=true;$("workspace").hidden=false;}catch(e){token="";throw e;}});
async function account(path,body){
 const recovery=path==="login"?"请稍后重新登录。":"请先用新密码尝试登录，确认操作结果。";
 const r=await request("/api/account/"+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)},recovery);
 return responseData(r,recovery);
}
$("passwordLogin").onsubmit=safe(async()=>{const d=data($("passwordLogin"));$("passwordLogin").reset();const r=await account("login",d);token=r.token;try{await load();$("login").hidden=true;$("workspace").hidden=false;}catch(e){token="";throw e;}});
$("redeemCode").onsubmit=safe(async()=>{const d=data($("redeemCode"));$("redeemCode").reset();await account("redeem",d);});
function showCheckout(r){const url=new URL(r.url);if(url.origin!=="https://checkout.stripe.com")throw Error("Invalid sandbox URL");$("checkoutLink").href=r.url;$("checkoutLink").hidden=false;}
$("refresh").onclick=safe(load);$("logout").onclick=safe(async()=>{await api("logout",{});token="";clearPrivate();location.reload();});
$("exportPersonal").onclick=safe(async()=>{const d=await api("export"),url=URL.createObjectURL(new Blob([JSON.stringify(d,null,2)],{type:"application/json"})),a=document.createElement("a");a.href=url;a.download="vpn-personal-data.json";a.click();URL.revokeObjectURL(url);});
$("privacyForm").onsubmit=safe(async()=>{await api("privacy",data($("privacyForm")));await load();});
$("generateKey").onclick=safe(async()=>{clearOutput();$("deviceForm").elements.public_key.value=await window.VpnOnboarding.generate();});
$("clearKey").onclick=()=>{clearPrivate();$("deviceForm").elements.public_key.value="";msg("本机密钥已清除");};
$("downloadConfig").onclick=()=>{if(!fullConfig)return;const u=URL.createObjectURL(new Blob([fullConfig],{type:"text/plain"}));const a=document.createElement("a");a.href=u;a.download="wireguard.conf";a.click();URL.revokeObjectURL(u);};
$("deviceForm").onsubmit=safe(async()=>{const d=data($("deviceForm"));const r=await api("device",d);window.VpnOnboarding.bind(d.public_key,r.id);$("deviceForm").reset();await load();$("configForm").elements.id.value=r.id;if(connectionReady)return generateConfig();});
async function generateConfig(){
 clearOutput();
 const d=data($("configForm")),r=await api("config",d);
 if(!token||!connectionReady||$("configForm").elements.id.value!==d.id)return "";
 fullConfig=window.VpnOnboarding.fill(r.template,d.id);
 $("config").textContent=fullConfig||r.template;$("config").hidden=false;
 if(!fullConfig){
  configNotice.textContent="以下仅为模板，不能直接导入。当前浏览器没有这台设备的私钥。请在原设备的 WireGuard 客户端保留原私钥并填写其余配置。若私钥已丢失，请重新登记设备。请勿上传私钥。";
  configNotice.hidden=false;
  return "缺少本机私钥，已显示配置模板。";
 }
 $("qrImage").src=window.VpnOnboarding.qr(fullConfig);$("qrBox").hidden=false;
}
$("configForm").onsubmit=safe(generateConfig);
$("configForm").elements.id.onchange=clearOutput;
