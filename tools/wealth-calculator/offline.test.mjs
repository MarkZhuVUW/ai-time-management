import {test} from "node:test";
import assert from "node:assert/strict";
import {readFile,readdir} from "node:fs/promises";
import vm from "node:vm";
const root=new URL("../../dist/wealth-calculator/",import.meta.url);
const site=new URL("./site/",import.meta.url);
const version=JSON.parse(await readFile(new URL("release.json",root),"utf8")).version;
const source=await readFile(new URL("sw.js",root),"utf8");
const manifest=JSON.parse(await readFile(new URL("release.json",root),"utf8"));
assert.equal(manifest.worker,"sw-"+version+".js");
assert.equal(await readFile(new URL(manifest.worker,root),"utf8"),source);
const scope="https://example.test/project/wealth-calculator/";
const prefix="wealth-offline:"+scope+":";
const cacheName=prefix+version;
const onlineOnly=["expense-model.mjs","expenses.css","expenses.html","expenses.mjs"];
const allSiteFiles=(await readdir(site)).filter(n=>/\.(html|mjs|js|css)$/.test(n)&&n!=="sw.js");
// The retired sensitivity tab remains a tested source-only model, not a published entry point.
const unpublished=["sensitivity.mjs"];
const localFiles=allSiteFiles.filter(n=>!onlineOnly.includes(n)&&!unpublished.includes(n));
function harness({requested=version,failAfter=Infinity,existing=new Map(),network}={}){
 const events=new Map(),storage=existing;let puts=0,skipped=false,claimed=false,net=0;
 const caches={keys:async()=>[...storage.keys()],delete:async k=>storage.delete(k),open:async k=>{
   if(!storage.has(k))storage.set(k,new Map());const store=storage.get(k);
   return {keys:async()=>[...store.keys()],put:async(k,v)=>{if(++puts>failAfter)throw Error("quota");store.set(k,v.clone());},match:async k=>store.get(k)?.clone()};
 }};
 const self={registration:{scope},location:{href:scope+"sw.js?v="+requested,origin:new URL(scope).origin},addEventListener:(name,cb)=>events.set(name,cb),skipWaiting:async()=>{skipped=true;},clients:{claim:async()=>{claimed=true;}}};
 vm.runInNewContext(source,{self,caches,URL,Response,AbortController,DecompressionStream,atob,setTimeout,clearTimeout,fetch:async (req,options)=>{net++;if(network)return network(req,options);throw Error("offline");},console:{error(){}}});
 const lifecycle=async name=>{let task;events.get(name)({waitUntil:p=>{task=p;}});await task;};
 const request=async(url,mode="navigate")=>{let result;events.get("fetch")({request:{url,method:"GET",mode},respondWith:p=>{result=p;}});return await result;};
 const message=async(data,{closed=false}={})=>{let result,task;events.get("message")({data,source:{url:scope+"index.html"},ports:[{postMessage:value=>{if(closed)throw Error("peer closed");result=value;},close(){}}],waitUntil:promise=>{task=promise;}});await task;return result;};
 return {storage,lifecycle,request,message,get skipped(){return skipped;},get claimed(){return claimed;},get net(){return net;}};
}
test("offline bundle includes every offline-capable page/module/style and contains exact staged contents",async()=>{
 const h=harness();await h.lifecycle("install");assert.equal(h.skipped,true);assert.equal(h.net,0);
 const cached=h.storage.get(cacheName);
 assert.deepEqual([...cached.keys()].map(k=>k.split("/").at(-1)).sort(),localFiles.sort());
 for(const name of localFiles){
  const path="assets/"+version+"/"+name;
  const response=cached.get(scope+path);
  assert.equal(await response.clone().text(),await readFile(new URL(path,root),"utf8"),name);
  assert.equal(response.headers.get("X-Wealth-Release"),version);
 }
 await h.lifecycle("activate");assert.equal(h.claimed,true);
 for(const file of ["","index.html","overview.html","retirement.html"]){
  const r=await h.request(scope+file+"?v=stale&refresh=123");
  assert.equal(r.status,200);assert.match(await r.text(),new RegExp('name="release" content="'+version+'"'));
 }
 assert.equal(await (await h.request(scope+"overview.html")).text(),await (await h.request(scope+"index.html")).text());
 assert.equal(await readFile(new URL("overview.html",root),"utf8"),await readFile(new URL("index.html",root),"utf8"));
 assert.equal(await readFile(new URL("retirement.html",root),"utf8"),await readFile(new URL("index.html",root),"utf8"));
 assert.ok(!localFiles.includes("overview.mjs")&&!localFiles.includes("overview.html"));
 assert.ok(![...cached.keys()].some(k=>k.endsWith("/sensitivity.mjs")));
 for(const file of localFiles.filter(n=>!n.endsWith(".html"))){
  const r=await h.request(scope+"assets/"+version+"/"+file,"cors");assert.equal(r.status,200);
 }

 assert.equal(await h.request("https://elsewhere.test/", "navigate"),undefined);
 assert.equal(h.net,0);
});
test("actual bank report and online-only shell are never placed in offline caches",async()=>{
 const h=harness();await h.lifecycle("install");const cached=h.storage.get(cacheName);
 const offlineTab=await h.request(scope+"expenses.html");assert.equal(offlineTab.status,503);assert.match(await offlineTab.text(),/实际支出需要联网/);
 assert.equal(await h.request(scope+"api/expenses?year=2026","cors"),undefined);
 for(const name of onlineOnly){
  assert.ok(![...cached.keys()].some(key=>key.endsWith("/"+name)));
  const path=name.endsWith(".html")?name:"assets/"+version+"/"+name;
  const actual=await readFile(new URL(path,root),"utf8");
  assert.ok(actual.length>0);
  assert.ok(!/user_token_[a-z0-9]{12,}|app_token_[a-z0-9]{12,}|Authorization: Bearer [A-Za-z0-9]{12,}/i.test(actual));
 }
 assert.ok(![...cached.keys()].some(key=>key.includes("/api/expenses")));
});
test("release manifest is fetched fresh and reports unavailable offline, never a cached version",async()=>{
 const url=scope+"release.json?t=123";
 const h=harness({network:req=>{
  assert.equal(req.url,url);
  return Response.json({version:"new-release"});
 }});
 await h.lifecycle("install");
 assert.deepEqual(await (await h.request(url,"cors")).json(),{version:"new-release"});
 assert.equal(h.net,1);
 const offline=harness({existing:h.storage});
 assert.equal((await offline.request(url,"cors")).status,503);
 assert.equal(offline.net,1);
});
test("controlled tabs discover releases via the worker, without cached or failed page fetches",async()=>{
 const h=harness({network:(url)=>{
  const request=new URL(url);
  assert.equal(request.pathname,new URL("release.json",scope).pathname);
  assert.ok(request.searchParams.has("t"));
  return Response.json({version:"new-release"});
 }});
 await h.lifecycle("install");
 assert.equal((await h.message("wealth-online-release")).version,"new-release");
 assert.equal(h.net,1);
 const offline=harness({existing:h.storage});
 assert.equal(await offline.message("wealth-online-release"),null);
 assert.equal(offline.net,1);
 assert.equal(await offline.message("wealth-online-release",{closed:true}),undefined);
 assert.equal((await offline.message("wealth-offline-version")).ready,true);
 assert.equal(await offline.message("wealth-offline-version",{closed:true}),undefined);
 offline.storage.get(cacheName).delete(scope+"assets/"+version+"/index.html");
 assert.equal((await offline.message("wealth-offline-version")).ready,false);

});
test("partial install or version mismatch cannot activate or erase previous release",async()=>{
 const old=prefix+"old",other="other-app";const storage=new Map([[old,new Map()],[other,new Map()]]);
 const fail=harness({failAfter:2,existing:storage});
 await assert.rejects(fail.lifecycle("install"),/quota/);assert.equal(fail.skipped,false);assert.equal(storage.has(cacheName),false);assert.ok(storage.has(old)&&storage.has(other));
 const active=harness({existing:storage});await active.lifecycle("install");
 const mismatch=harness({requested:"wrong",existing:storage});await assert.rejects(mismatch.lifecycle("install"),/mismatch/);assert.equal(mismatch.skipped,false);assert.ok(storage.has(cacheName));
 await active.lifecycle("activate");assert.equal(storage.has(old),false);assert.ok(storage.has(other));
 storage.get(cacheName).delete(scope+"assets/"+version+"/index.html");
 const missing=await active.request(scope);assert.equal(missing.status,503);assert.equal(active.net,1);
});

test("compressed worker budget and public asset privacy allowlist",async()=>{
 const total=(await Promise.all(localFiles.map(n=>readFile(new URL("assets/"+version+"/"+n,root))))).reduce((a,b)=>a+b.byteLength,0);
 assert.ok(Buffer.byteLength(source)<total*.65,"compressed worker must be below 65% of raw assets");
 assert.ok(Buffer.byteLength(source)<90000,"worker byte budget");
 for(const name of localFiles){const content=await readFile(new URL("assets/"+version+"/"+name,root),"utf8");assert.ok(!/chinaProperties|chinaSummary|chinaPanel|chinaXi|chinaHz|chinaSz|同小区|projcode=|MarkZhuVUW/.test(content),"private data marker in "+name);}
 assert.ok(!(await readdir(root)).some(x=>/test|fixture|private|personal/i.test(x)));
});

test("installed PWA cold navigation never reuses stale HTTP expense shell",async()=>{
 const stale="<html>old cashflow shell</html>",fresh="<html>current cashflow shell</html>";
 const oldCache=prefix+"a".repeat(12),staleResponse=new Response(stale);
 let mode;
 const h=harness({existing:new Map([[oldCache,new Map([[scope+"expenses.html",staleResponse]])]]),
   network:(req,options)=>{mode=options?.cache;return new Response(mode==="no-store"?fresh:stale);}});
 await h.lifecycle("install");await h.lifecycle("activate");
 const response=await h.request(scope+"expenses.html");
 assert.equal(await response.text(),fresh);assert.equal(mode,"no-store");
 assert.equal(h.storage.has(oldCache),false);
 assert.equal(h.storage.get(cacheName).has(scope+"expenses.html"),false);
});


test("controlled plan requests are same-origin network-only via worker, never cache personal data",async()=>{
 const calls=[];
 const h=harness({network:(url,options)=>{calls.push([url,options.method??"GET",options.cache,options.mode]);if(options.method==="PUT")assert.equal(options.headers["X-Wealth-Plan-CSRF"],"synthetic-test-challenge");const same=options.headers?.["X-Wealth-Plan-Known-Revision"]==="1";return Response.json(same?{revision:1,unchanged:true}:{revision:1,settings:null,actuals:{}},{headers:{"X-Wealth-Plan-CSRF":"synthetic-test-challenge"}});}});
 await h.lifecycle("install");
 const cache=h.storage.get(cacheName),size=cache.size;
 assert.deepEqual(JSON.parse(JSON.stringify(await h.message({kind:"wealth-private-plan",method:"GET",body:null}))),{status:200,value:{revision:1,settings:null,actuals:{}}});
 assert.equal((await h.message({kind:"wealth-private-plan",method:"PUT",body:'{"revision":0}'})).status,200);
 assert.deepEqual(calls,[[scope+"api/plan","GET","no-store","same-origin"],[scope+"api/plan","PUT","no-store","same-origin"]]);
 assert.equal(cache.size,size);
 assert.equal((await h.message({kind:"wealth-private-plan",method:"DELETE"})).status,403);
 assert.equal((await h.message({kind:"wealth-private-plan",method:"PUT",body:"x".repeat(65537)})).status,403);
 assert.equal(h.net,2);
 assert.deepEqual(JSON.parse(JSON.stringify(await h.message({kind:"wealth-private-plan",method:"GET",body:null,knownRevision:1}))),{status:200,value:{revision:1,unchanged:true}});
 assert.equal((await h.message({kind:"wealth-private-plan",method:"GET",knownRevision:-1})).status,403);
 assert.equal((await h.message({kind:"wealth-private-plan",method:"PUT",body:"{}",knownRevision:1})).status,403);
 assert.equal(h.net,3);assert.equal(cache.size,size);
 const offline=harness();
 assert.equal((await offline.message({kind:"wealth-private-plan",method:"GET"})).status,503);
 assert.equal((await offline.message({kind:"wealth-private-plan",method:"PUT",body:"{}"})).status,503);
});
