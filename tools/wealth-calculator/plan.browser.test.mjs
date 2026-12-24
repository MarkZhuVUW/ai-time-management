import {test} from "node:test";
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdtemp,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {resolve} from "node:path";
import {chromium,webkit,devices} from "playwright";
import {simple} from "./financial.mock.mjs";
import {storageKey} from "./site/parameters.mjs";
const engine=process.env.WEALTH_BROWSER==="webkit"?webkit:chromium;
const {defaultBrowserType:ignored,...iphone}=devices["iPhone 13"];

test("real SQLite persistence: first-device migration, annual actuals, cross-device cache invalidation, conflict, and offline draft",{timeout:150000},async()=>{
 const tmp=await mkdtemp(resolve(tmpdir(),"wealth-plan-"));
 const child=spawn(process.env.WEALTH_PYTHON||"python3",[
  resolve("tools/wealth-calculator/akahu-service/plan_browser_fixture.py"),
  resolve("dist/wealth-calculator"),resolve(tmp,"plan.sqlite3")
 ],{stdio:["ignore","pipe","pipe"]});
 let browser;
 try{
  const origin=(await once(child.stdout,"data"))[0].toString().trim();
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const read=async()=>{const response=await fetch(origin+"/api/plan");assert.equal(response.status,200);assert.match(response.headers.get("Cache-Control"),/no-store/);return response.json();};
  const external=async doc=>{const response=await fetch(origin+"/api/plan",{method:"PUT",headers:{Origin:origin,"Content-Type":"application/json"},body:JSON.stringify(doc)});assert.equal(response.status,200);return response.json();};
  browser=await engine.launch({headless:true,...(engine===chromium&&process.env.WEALTH_CHROMIUM_EXECUTABLE?{executablePath:process.env.WEALTH_CHROMIUM_EXECUTABLE,args:["--no-sandbox"]}:{})});
  const context=async()=>{
   const c=await browser.newContext(process.env.WEALTH_MOBILE==="1"?iphone:{});
   await c.addInitScript(()=>{const f=window.fetch.bind(window);window.fetch=(input,...args)=>String(input).startsWith("https://api.frankfurter.dev/")||window.__planOffline&&String(input).includes("/api/plan")?Promise.reject(Error("isolated network failure")):f(input,...args);});
   return c;
  };
  const a=await context(),p=await a.newPage(),errors=[];p.on("pageerror",e=>errors.push(e.message));
  // First-device legacy personal settings are seeded in browser storage, as an existing installation.
  await a.addInitScript(({key,settings})=>{if(!localStorage.getItem(key))localStorage.setItem(key,JSON.stringify({parameters:settings,views:{currency:"NZD",theme:"dark"}}));},
   {key:storageKey,settings:{...simple,start:2025,stock:10000,fiRoute:0,fiWorkYears:1,fiYears:3,return:0,fiLife:0}});
  await p.goto(origin);await p.locator("#startup").waitFor({state:"hidden"});
  await p.locator('#planSyncStatus[data-sync="saved"]').filter({hasText:"数据库已保存"}).waitFor();
  let doc=await read();assert.equal(doc.settings.parameters.start,2025);assert.equal(doc.settings.parameters.stock,10000);assert.equal(doc.settings.views.theme,"wuxia");
  assert.deepEqual(await p.locator(".roadmap-point").evaluateAll(ns=>ns.map(n=>n.dataset.year)),["2025","2026","2027","2028","2029"]);
  assert.equal(await p.locator("#themeToggle,.pip-startup").count(),0);
  const point=p.locator('[data-year="2025"]');
  await point.click();await p.locator("#roadmapAmount").fill("12000");await p.locator("#roadmapSave").click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  doc=await read();assert.equal(doc.actuals["2025"],12000);assert.equal(await point.getAttribute("data-status"),"reached");
  assert.match(await point.innerText(),/2,000\.00 NZD/);
  // Actuals never use inflation: toggle and currency only change formatting.
  await p.locator("#real").check();await p.locator("#currency").selectOption("RMB");
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).actuals["2025"],12000);assert.equal(await point.getAttribute("data-status"),"reached");
  await p.locator("#currency").selectOption("NZD");await p.locator("#real").uncheck();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  // Another isolated device starts with no browser storage and reads the same DB.
  const b=await context(),q=await b.newPage();q.on("pageerror",e=>errors.push(e.message));
  await q.goto(origin);await q.locator("#startup").waitFor({state:"hidden"});await q.locator('[data-year="2025"][data-status="reached"]').waitFor();
  await q.getByRole("link",{name:"参数调整"}).click();
  const stock=q.locator('[data-key="stock"]');await stock.fill("13000");
  await q.locator("#saveDatabase").click();await q.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,13000);
  await p.evaluate(()=>window.dispatchEvent(new Event("focus")));
  await p.locator('[data-year="2025"][data-status="behind"]').waitFor();
  assert.match(await p.locator('[data-year="2025"]').innerText(),/1,000\.00 NZD/);
  // Force a concurrent edit after p's last GET; p must not overwrite that revision.
  await p.evaluate(()=>{window.__planOffline=true;});
  // A real second-device edit includes the locked-money anchor as well as
  // the numerical parameter; an inconsistent handcrafted document is not a
  // possible edit from the UI.
  await q.locator('[data-key="stock"]').fill("15000");
  await q.locator("#saveDatabase").click();
  await q.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,15000);
  await p.getByRole("link",{name:"参数调整"}).click();await p.locator('[data-key="stock"]').fill("14000");
  await p.locator('#storageStatus[data-sync="pending"]').filter({hasText:"尚未同步"}).waitFor();
  await p.evaluate(()=>{window.__planOffline=false;window.dispatchEvent(new Event("online"));});
  await p.locator('#storageStatus[data-sync="conflict"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,15000);
  p.once("dialog",dialog=>dialog.accept());await p.locator("#useServerPlan").click();
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal(await p.locator('[data-key="stock"]').inputValue(),"15000");
  // Server revision now unchanged: a temporarily unavailable request preserves
  // a local pending draft, then reconnect saves it with the original revision.
  await p.evaluate(()=>{window.__planOffline=true;});
  await p.locator('[data-key="stock"]').fill("16000");
  await p.locator('#storageStatus[data-sync="pending"]').filter({hasText:"尚未同步"}).waitFor();
  assert.equal((await read()).settings.parameters.stock,15000);
  assert.equal(await p.locator('[data-key="stock"]').inputValue(),"16000");
  await p.evaluate(()=>{window.__planOffline=false;window.dispatchEvent(new Event("online"));});
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,16000);
  await p.getByRole("link",{name:"财务自由"}).click();
  await p.locator('[data-year="2026"]').click();await p.locator("#roadmapAmount").fill("0");await p.locator("#roadmapSave").click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();assert.equal((await read()).actuals["2026"],0);
  await q.evaluate(()=>window.dispatchEvent(new Event("focus")));
  await q.locator('[data-key="stock"]').evaluate(el=>el.value); // same tab keeps its parameter panel.
  await q.waitForFunction(()=>document.querySelector('[data-key="stock"]').value==="16000");
  await q.getByRole("link",{name:"财务自由"}).click();
  await q.locator('[data-year="2026"][data-status="behind"]').waitFor();
  await p.setViewportSize({width:320,height:730});
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepEqual(errors,[]);
 }finally{await browser?.close();if(child.exitCode===null){child.kill();await once(child,"exit");}await rm(tmp,{recursive:true,force:true});}
});
