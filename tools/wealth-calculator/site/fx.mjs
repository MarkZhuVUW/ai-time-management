import {logDiagnostic} from "./diagnostics.mjs";
import {fxCacheKey,fxEndpoint,fxRateKeys,readFxCache,parseFxQuote,loadSettings,storeSettings,setBaseCurrency,storageKey} from "./parameters.mjs";
const fmt=new Intl.NumberFormat("en-NZ",{minimumFractionDigits:2,maximumFractionDigits:2});
const codes=["NZD","AUD","RMB","USD"];
// Scope key is shared by the three internal pages. Navigation/reload does not
// reset sessionStorage; a new top-level browsing session does.
const sessionKey="wealth-calculator:fx-attempted:"+new URL("./",location.href).pathname;
let attempted=false;
function claimSession(){
 if(attempted)return false;
 attempted=true;
 try{
  if(sessionStorage.getItem(sessionKey))return false;
  sessionStorage.setItem(sessionKey,"1");
 }catch{logDiagnostic("storage-read");/* Restricted storage: only one attempt per document is possible. */}
 return true;
}
export function connectFx(reload){
 const control=document.getElementById("baseCurrency"),status=document.getElementById("fxStatus");
 const heading=document.getElementById("fxBaseLabel");
 let pending=false,live=false,message="";
 function paint(){
   const s=loadSettings(),q=readFxCache(),p=s.parameters,base=s.views.baseCurrency;
   if(control)control.value=base;
   const matches=q&&fxRateKeys.every(k=>p[k]===q[k]);
   const rates={NZD:1,AUD:Number.isFinite(p.fx)&&p.fx>0?1/p.fx:null,RMB:Number.isFinite(p.rmbfx)&&p.rmbfx>0?p.rmbfx:null,USD:Number.isFinite(p.usdfx)&&p.usdfx>0?p.usdfx:null};
   const complete=fxRateKeys.every(k=>Number.isFinite(p[k])&&p[k]>0);
   heading.textContent="1 "+base+" 等于";
   for(const code of codes){
     const n=code===base?1:rates[code]&&rates[base]?rates[code]/rates[base]:null;
     document.querySelector('[data-fx-rate="'+code+'"]').textContent=n==null?"—":fmt.format(n);
   }
   const state=pending?"loading":live&&matches&&navigator.onLine?"live":matches?"cached":"fallback";
   status.dataset.fxState=state;
   status.textContent=pending?"正在获取最新参考汇率…":
     matches?(navigator.onLine?(live?"本次已更新":"使用已缓存汇率"):"离线 · 使用缓存汇率")+" · ECB "+q.date:
     complete?(q?"缓存未应用 · 使用已保存汇率":"使用旧备份汇率 · 日期未知"):"暂无完整汇率 · 联网后关闭并重新打开";
   if(!pending&&message)status.textContent+=" · "+message;
 }
 control?.addEventListener("change",()=>{
   try{const s=setBaseCurrency(loadSettings(),control.value);storeSettings(s);message="";reload();}
   catch{message="本币未更改：金额超出允许范围，原参数已保留。";}
   paint();
 });
 window.addEventListener("storage",e=>{if(e.key===fxCacheKey){reload();paint();}else if(e.key===null||e.key===storageKey)paint();});
 window.addEventListener("wealth-settings-changed",paint);
 async function refreshOnce(){
   if(!claimSession()){paint();return;}
   if(!navigator.onLine){message="本次未联网";paint();return;}
   pending=true;paint();
   const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),6000);
   try{
     const response=await fetch(fxEndpoint,{signal:controller.signal,cache:"no-store",credentials:"omit",referrerPolicy:"no-referrer"});
     if(!response.ok){logDiagnostic("fx-http");throw Error("FX HTTP "+response.status);}
     let quote;try{quote=parseFxQuote(await response.json());}catch(error){logDiagnostic("fx-invalid");throw error;}
     const current=readFxCache();
     if(!current||quote.date>=current.date){try{localStorage.setItem(fxCacheKey,JSON.stringify(quote));}catch(error){logDiagnostic("storage-write");throw error;}}
     storeSettings(loadSettings());reload();
     live=true;
   }catch(error){if(controller.signal.aborted)logDiagnostic("fx-timeout");else if(error instanceof TypeError)logDiagnostic("fx-network");message="本次获取失败，下次新开时再更新";}
   finally{clearTimeout(timer);pending=false;paint();}
 }
 // Reconnection, foregrounding, page refresh and internal navigation are not
 // FX refresh triggers. They only repaint the current cached quote.
 window.addEventListener("online",paint);
 window.addEventListener("offline",paint);
 // History traversal may restore a remembered form value after pageshow
 // (even when the document is not restored from BFCache). Reapply the
 // canonical shared display settings after that browser restoration step.
 window.addEventListener("pageshow",e=>{if(e.persisted||performance.getEntriesByType("navigation")[0]?.type==="back_forward")setTimeout(()=>{reload();paint();},0);});
 paint();refreshOnce();
}
