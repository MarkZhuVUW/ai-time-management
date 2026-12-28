import {test} from "node:test";
import assert from "node:assert/strict";
import {roadmapPoints,validActuals,actualRecord,currentRoadmapSummary,actualInNzd,planCacheSignature,connectPlan} from "./site/plan.mjs";
import {simulateRetirement} from "./site/model.mjs";
import {calculationReadiness,retirementCalendarYear,retirementWorkYears,retirementYearBounds,loadSettings,serializeSettings,storeSettings} from "./site/parameters.mjs";
import {simple} from "./financial.mock.mjs";

test("roadmap calendar years use nominal net assets, including exact zero and negative actuals",()=>{
 const p=calculationReadiness({...simple,start:2025,fiWorkYears:1,fiYears:2,stock:10000,return:0}, {retirement:true}).parameters;
 const route=simulateRetirement(p),annual=route.fullAnnual;
 const points=roadmapPoints({annual},2025,{"2025":10000,"2026":0,"2027":12000});
 assert.deepEqual(points.map(x=>x.year),[2025,2026,2027,2028]);
 assert.deepEqual(points.map(x=>x.status),["reached","behind","reached","unrecorded"]);
 assert.deepEqual(points.map(x=>x.difference),[0,-10000,2000,null]);
 assert.equal(roadmapPoints({annual},2026,{"2025":-1000})[0].actual,null);
 assert.equal(roadmapPoints({annual},2025,{"2025":-100})[0].difference,-10100);
});
test("roadmap backup accepts signed finite nominal values only, without prototype or arbitrary keys",()=>{
 for(const x of [{2025:0,2026:-1,2300:1e15},{}])assert.equal(validActuals(x),true);
 for(const x of [[],{2025:"100"},{2025:Infinity},{2025:NaN},{2025:true},{1999:1},{2301:1},{x:0},JSON.parse('{"__proto__":100}')])assert.equal(validActuals(x),false);
});

test("mixed legacy and native-currency actuals retain denominations and compare using verified reference FX",()=>{
 const p={fx:1.2,rmbfx:4.5,usdfx:.6};
 const actuals={2025:12000,2026:{amount:10000,currency:"AUD"},2027:{amount:-4500,currency:"RMB"},2028:{amount:0,currency:"USD"}};
 assert.deepEqual(actualRecord(actuals[2025]),{amount:12000,currency:"NZD"});
 assert.equal(validActuals(actuals),true);
 const route={annual:[0,1,2,3].map(year=>({year,total:10000}))};
 const points=roadmapPoints(route,2025,actuals,p);
 assert.deepEqual(points.map(x=>x.actual),[12000,12000,-1000,0]);
 assert.deepEqual(points.map(x=>x.difference),[2000,2000,-11000,-10000]);
 assert.equal(roadmapPoints(route,2025,actuals,{fx:1.2})[2].status,"rate-unavailable");
 assert.equal(actualInNzd({amount:600,currency:"USD"},{}),null);
 assert.equal(actuals[2026].currency,"AUD");assert.equal(actuals[2026].amount,10000);
 for(const record of [{amount:1,currency:"JPY"},{amount:1,currency:[]},{amount:NaN,currency:"NZD"},{amount:true,currency:"AUD"},{amount:1,currency:"RMB",extra:1}])
  assert.equal(validActuals({2025:record}),false);
});
test("current-year goal uses actual or explicitly dated last record, never a projection or future entry",()=>{
 const p={fx:1.2,rmbfx:4.5,usdfx:.6},route={annual:[0,1,2].map(year=>({year,total:10000+year*5000}))};
 const actuals={2025:12000,2027:{amount:20000,currency:"AUD"}};
 const points=roadmapPoints(route,2025,actuals,p);
 assert.deepEqual(currentRoadmapSummary(points,actuals,p,2026),{year:2026,target:15000,latest:2025,record:{amount:12000,currency:"NZD"},actual:12000,difference:-3000});
 const current={...actuals,2026:{amount:0,currency:"AUD"}};
 assert.equal(currentRoadmapSummary(points,current,p,2026).difference,-15000);
 assert.equal(currentRoadmapSummary(points,actuals,p,2028).target,null);
 const absent=currentRoadmapSummary(points,{},p,2026);
 assert.equal(absent.actual,null);assert.equal(absent.difference,null);
});

test("cache signature is deterministic and detects repaired settings or missing annual actuals",()=>{
 const settings={views:{baseCurrency:"AUD"},parameters:{start:2025,stock:100}};
 const actuals={2025:{amount:120,currency:"AUD"}};
 const sig=planCacheSignature(settings,actuals);
 assert.equal(sig,planCacheSignature({parameters:{stock:100,start:2025},views:{baseCurrency:"AUD"}},{2025:{currency:"AUD",amount:120}}));
 assert.notEqual(sig,planCacheSignature({...settings,parameters:{start:2025,stock:101}},actuals));
 assert.notEqual(sig,planCacheSignature(settings,{}));
});

test("calendar retirement input preserves the persisted work-years model and rejects incomplete years",()=>{
 const p={...simple,start:2025,fiWorkYears:1};
 assert.deepEqual(retirementYearBounds(p),{min:2026,max:2126});
 assert.equal(retirementCalendarYear(p),2027);
 assert.equal(retirementWorkYears("2026",p),0);
 assert.equal(retirementWorkYears("2126",p),100);
 for(const invalid of ["","2","202","2025","2127","2027.5","2e3"])assert.ok(Number.isNaN(retirementWorkYears(invalid,p)));
 const edited={...p,fiWorkYears:retirementWorkYears("2032",p)};
 assert.equal(edited.fiWorkYears,6);
 const model=simulateRetirement(calculationReadiness(edited,{retirement:true}).parameters);
 assert.equal(model.retirementStartYear,2032);
 assert.equal(retirementCalendarYear({...edited,start:2026}),2033);
});

// Component contract: all browser storage and transport are fictional and isolated.
// The existing real SQLite/browser workflow remains the integration acceptance.
const planKey="wealth-calculator:plan-v1";
function syncFixture(t,{worker}={}){
 const map=new Map(),window=new EventTarget(),document=new EventTarget();
 window.isSecureContext=!!worker;
 document.hidden=false;
 document.querySelector=()=>worker?{content:"abcdef123456"}:null;
 document.getElementById=()=>null;
 const localStorage={getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,String(v)),removeItem:k=>map.delete(k)};
 const navigator={onLine:true, ...(worker?{serviceWorker:{controller:worker}}:{})};
 const descriptors=new Map();
 for(const [key,value] of Object.entries({window,document,navigator,localStorage})){
  descriptors.set(key,Object.getOwnPropertyDescriptor(globalThis,key));
  Object.defineProperty(globalThis,key,{value,writable:true,configurable:true});
 }

 storeSettings({...loadSettings(),parameters:{...loadSettings().parameters,start:2025,stock:100}});
 const settings=serializeSettings(loadSettings());
 let remote={revision:1,settings,actuals:{2025:{amount:100,currency:"NZD"}}}, mode="normal", changes=0;
 const calls=[],statuses=[];
 const response=(body,status=200,challenge="fictional-challenge")=>new Response(JSON.stringify(body),{status,headers:challenge?{"X-Wealth-Plan-CSRF":challenge}:{}});
 t.mock.method(globalThis,"fetch",async(_url,options)=>{
  const method=options.method??"GET",known=options.headers?.["X-Wealth-Plan-Known-Revision"];
  calls.push({method,known,body:options.body?JSON.parse(options.body):null,csrf:options.headers?.["X-Wealth-Plan-CSRF"]});
  if(mode==="offline")throw new TypeError("isolated offline");
  if(mode==="auth")return response({},403,null);
  if(mode==="http")return response({},503,null);
  if(mode==="invalid")return response({revision:"invalid"});
  if(mode==="malformed")return new Response("{",{status:200,headers:{"X-Wealth-Plan-CSRF":"fictional-challenge"}});
  if(method==="GET"){
   if(mode==="bad-unchanged")return response({revision:remote.revision+1,unchanged:true});
   return response(known===String(remote.revision)?{revision:remote.revision,unchanged:true}:remote);
  }
  const body=JSON.parse(options.body);
  if(body.revision!==remote.revision)return response({},409);
  if(mode==="bad-write")return response({revision:0});
  remote={...body,revision:remote.revision+1};
  return response({revision:remote.revision});
 });
 const start=(hadLocal=true)=>connectPlan({hadLocal,onChange:()=>changes++,status:(message,kind)=>statuses.push({message,kind})});
 const meta=()=>JSON.parse(map.get(planKey));
 const stop=()=>window.dispatchEvent(new Event("pagehide"));
 t.after(()=>{stop();for(const [key,desc] of descriptors)desc?Object.defineProperty(globalThis,key,desc):delete globalThis[key];});
 return {map,window,document,navigator,settings,calls,statuses,start,meta,stop,last:()=>statuses.at(-1)?.kind,
  changeCount:()=>changes,remote:()=>remote,setRemote:value=>remote=value,setMode:value=>mode=value};
}

test("plan component: verified revisions avoid full reads and corrupt cache is recovered",async t=>{
 const f=syncFixture(t),p=f.start();await p.ready;
 assert.equal(f.last(),"saved");assert.equal(f.changeCount(),1);
 assert.deepEqual(p.actuals(),{2025:{amount:100,currency:"NZD"}});
 assert.equal(f.meta().revision,1);
 const saved=f.map.get(planKey),n=f.changeCount();
 await p.retry();
 assert.equal(f.calls.at(-1).known,"1");assert.equal(f.changeCount(),n);assert.equal(f.map.get(planKey),saved);
 f.map.set(planKey,JSON.stringify({...f.meta(),signature:"corrupt"}));
 await p.retry();
 assert.equal(f.calls.at(-1).known,undefined);
 assert.equal(f.meta().signature,planCacheSignature(serializeSettings(loadSettings()),p.actuals()));
 f.setRemote({...f.remote(),revision:2,actuals:{2025:{amount:222,currency:"AUD"}}});
 await p.retry();assert.equal(f.meta().revision,2);assert.equal(p.actuals()[2025].amount,222);
 assert.ok(f.calls.every(c=>c.method==="GET"),"view-only sync must not write");
});

test("plan component: offline edits survive, conflict never overwrites unseen changes, explicit choices work",async t=>{
 const f=syncFixture(t),p=f.start();await p.ready;
 f.setMode("offline");p.record(2026,0,"USD");await p.retry();
 assert.equal(f.last(),"pending");assert.equal(f.meta().pending,true);
 assert.deepEqual(f.meta().actuals[2026],{amount:0,currency:"USD"});
 f.setMode("normal");f.setRemote({...f.remote(),revision:2,actuals:{2025:333}});
 await p.retry();assert.equal(f.last(),"conflict");assert.deepEqual(f.remote().actuals,{2025:333});
 const count=f.calls.length;await p.retry();assert.equal(f.calls.length,count);
 await p.useServer();assert.equal(f.last(),"saved");assert.deepEqual(p.actuals(),{2025:333});
 p.replaceActuals({2025:-20,2026:{amount:0,currency:"USD"}});
 f.setRemote({...f.remote(),revision:3,actuals:{2025:444}});
 await p.retry();assert.equal(f.last(),"conflict");
 await p.overwrite();assert.equal(f.last(),"saved");assert.equal(f.remote().revision,4);
 assert.deepEqual(f.remote().actuals,{2025:-20,2026:{amount:0,currency:"USD"}});
 assert.equal(f.meta().pending,false);assert.ok(f.calls.filter(c=>c.method==="PUT").every(c=>c.csrf==="fictional-challenge"));
 assert.throws(()=>p.replaceActuals({2030:"invalid"}),/Invalid roadmap/);
 assert.throws(()=>p.record(1999,1,"NZD"),/Invalid year/);
});

test("plan component: auth, invalid and unavailable responses retain the last verified cache",async t=>{
 const f=syncFixture(t),p=f.start();await p.ready;
 const actuals=p.actuals();
 for(const mode of ["auth","http","invalid","malformed","bad-unchanged","offline"]){
  f.setMode(mode);await p.retry();assert.equal(f.last(),"cached",mode);
  assert.deepEqual(p.actuals(),actuals,mode);
  assert.equal(f.meta().revision,1,mode);assert.equal(f.meta().pending,false,mode);
 }
 f.setMode("normal");await p.retry();assert.equal(f.last(),"saved");
 f.setMode("bad-write");p.record(2026,15,"AUD");await p.retry();
 assert.equal(f.last(),"pending");assert.equal(f.meta().revision,1);
 f.setMode("normal");await p.retry();assert.equal(f.last(),"saved");assert.equal(f.meta().revision,2);
 assert.deepEqual(f.remote().actuals[2026],{amount:15,currency:"AUD"});
});

test("plan component: matching service worker carries revision and conflict replies without page fetch",async t=>{
 const messages=[];let remote,mode="normal";
 const worker={scriptURL:"https://example.test/sw.js?v=abcdef123456",postMessage(message,[port]){
  messages.push(message);
  try{
   if(mode==="throw")throw new Error("isolated worker failure");
   if(mode==="auth"){port.postMessage({status:403});return;}
   if(mode==="http"){port.postMessage({status:503});return;}
   if(mode==="network"){port.postMessage({status:0});return;}
   if(message.method==="GET"){
    port.postMessage({status:200,value:message.knownRevision===remote.revision?{revision:remote.revision,unchanged:true}:remote});return;
   }
   const body=JSON.parse(message.body);
   if(body.revision!==remote.revision){port.postMessage({status:409});return;}
   remote={...body,revision:remote.revision+1};
   port.postMessage({status:200,value:{revision:remote.revision}});
  }finally{port.close();}
 }};
 const f=syncFixture(t,{worker});remote={revision:1,settings:f.settings,actuals:{}};
 const p=f.start();await p.ready;assert.equal(f.last(),"saved");
 await p.retry();assert.equal(messages.at(-1).knownRevision,1);
 for(const state of ["auth","http","network","throw"]){
  mode=state;await p.retry();assert.equal(f.last(),"cached",state);
 }
 mode="normal";p.record(2025,0,"AUD");remote={...remote,revision:2,actuals:{2025:99}};
 await p.retry();assert.equal(f.last(),"conflict");assert.deepEqual(remote.actuals,{2025:99});
 await p.overwrite();assert.equal(remote.revision,3);assert.deepEqual(remote.actuals,{2025:{amount:0,currency:"AUD"}});
 assert.equal(f.last(),"saved");assert.equal(f.calls.length,0);
 assert.ok(messages.every(m=>m.kind==="wealth-private-plan"));
});

test("plan component: blank server and unedited browser stay empty until an explicit local change",async t=>{
 const f=syncFixture(t);f.setRemote({revision:0,settings:null,actuals:{}});
 const p=f.start(false);await p.ready;
 assert.equal(f.meta().revision,0);assert.equal(f.last(),"saved");assert.equal(f.calls.length,1);
 // Merely fetching a reference exchange rate must not create a financial plan.
 storeSettings({...loadSettings(),parameters:{...loadSettings().parameters,fx:1.25}});
 await p.retry();assert.ok(f.calls.every(c=>c.method==="GET"));
 storeSettings({...loadSettings(),parameters:{...loadSettings().parameters,stock:250}});
 await p.retry();assert.equal(f.remote().settings.parameters.stock,250);assert.equal(f.remote().revision,1);
 assert.equal(f.meta().pending,false);
});
test("plan component: force-save detects intervening revisions and same-device storage updates stay read-only",async t=>{
 const f=syncFixture(t),p=f.start();await p.ready;
 f.setRemote({...f.remote(),revision:2,actuals:{2025:200}});
 await p.save();assert.equal(f.last(),"conflict");assert.ok(f.calls.every(c=>c.method==="GET"));
 await p.useServer();
 const next={revision:3,settings:f.settings,actuals:{2025:300}};
 f.setRemote(next);
 f.map.set(planKey,JSON.stringify({revision:3,actuals:next.actuals,pending:false,signature:planCacheSignature(f.settings,next.actuals)}));
 const storage=new Event("storage");Object.defineProperty(storage,"key",{value:planKey});
 f.window.dispatchEvent(storage);
 await new Promise(resolve=>setImmediate(resolve));
 assert.deepEqual(p.actuals(),next.actuals);assert.equal(f.calls.at(-1).known,"3");
 assert.ok(f.calls.every(c=>c.method==="GET"));
});

test("plan component: a not-yet-controlled page waits for the matching worker instead of making a duplicate request",async t=>{
 const messages=[];
 const worker={scriptURL:"https://example.test/sw.js?v=abcdef123456",postMessage(message,[port]){
  messages.push(message);
  port.postMessage({status:200,value:{revision:1,settings:f.settings,actuals:{}}});port.close();
 }};
 const f=syncFixture(t,{worker});
 f.navigator.serviceWorker={controller:null,ready:Promise.resolve({active:worker})};
 f.document.getElementById=()=>({});
 const p=f.start();await p.ready;assert.equal(f.last(),"saved");
 assert.equal(messages.length,1);assert.equal(f.calls.length,0);
 f.navigator.serviceWorker.ready=Promise.resolve({active:{...worker,scriptURL:"https://example.test/sw.js?v=000000000000"}});
 await p.retry();assert.equal(f.last(),"saved");assert.equal(f.calls.length,1,"old worker must not serve current plan");
 f.navigator.serviceWorker.ready=Promise.reject(new Error("isolated registration failure"));
 await p.retry();assert.equal(f.last(),"cached");assert.equal(f.calls.length,1);
});
