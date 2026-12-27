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
 let browser,p,trace="";
 child.stderr.on("data",chunk=>{trace=(trace+chunk.toString()).slice(-4000);});
 try{
  const origin=(await once(child.stdout,"data"))[0].toString().trim();
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const read=async()=>{const response=await fetch(origin+"/api/plan");assert.equal(response.status,200);assert.match(response.headers.get("Cache-Control"),/no-store/);return response.json();};
  const offline=async on=>{const response=await fetch(origin+"/_fixture/offline",{method:"PUT",headers:{"X-Fixture-Device":"WealthFixtureA","X-Fixture-Offline":on?"1":"0"}});assert.equal(response.status,200);};
  browser=await engine.launch({headless:true,...(engine===chromium&&process.env.WEALTH_CHROMIUM_EXECUTABLE?{executablePath:process.env.WEALTH_CHROMIUM_EXECUTABLE,args:["--no-sandbox"]}:{})});
  const context=async (tag,options={})=>{
   const device=process.env.WEALTH_MOBILE==="1"?iphone:{};
   const c=await browser.newContext({...device,...options});
   await c.addCookies([{name:"wealth-fixture-device",value:tag,url:origin}]);
   await c.addInitScript(()=>{const f=window.fetch.bind(window);window.fetch=(input,...args)=>String(input).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("isolated network failure")):f(input,...args);});
   return c;
  };
  const a=await context("WealthFixtureA");p=await a.newPage();const errors=[];p.on("pageerror",e=>errors.push(e.message));
  // First-device legacy personal settings are seeded in browser storage, as an existing installation.
  await a.addInitScript(({key,settings})=>{if(!localStorage.getItem(key))localStorage.setItem(key,JSON.stringify({parameters:settings,views:{currency:"NZD",theme:"dark",monthlyTarget:{amount:999,currency:"AUD"}}}));},
   {key:storageKey,settings:{...simple,start:2025,stock:10000,fiRoute:0,fiWorkYears:1,fiYears:3,return:0,fiLife:0}});
  await p.goto(origin);await p.locator("#startup").waitFor({state:"hidden"});
  await p.locator('#planSyncStatus[data-sync="saved"]').filter({hasText:/数据库已(保存|同步)/}).waitFor();
  let doc=await read();assert.equal(doc.settings.parameters.start,2025);assert.equal(doc.settings.parameters.stock,10000);assert.equal(doc.settings.views.theme,"wuxia");
  assert.deepEqual(await p.locator(".roadmap-point").evaluateAll(ns=>ns.map(n=>n.dataset.year)),["2025","2026","2027","2028","2029"]);
  assert.equal(await p.locator("#themeToggle,.pip-startup").count(),0);
  assert.equal(await p.locator("#roadmap").isVisible(),true);
  assert.equal(await p.locator("#annual").isVisible(),false);
  assert.equal(await p.title(),"财务自由计算器");
  // Match the current Auckland year without making the existing calendar tests time-dependent.
  const today=new Intl.DateTimeFormat("en-NZ",{timeZone:"Pacific/Auckland",year:"numeric",month:"numeric"});
  const parts=Object.fromEntries(today.formatToParts(new Date()).map(x=>[x.type,Number(x.value)]));
  const goalLink=p.getByRole("link",{name:"目标",exact:true}),paramsLink=p.getByRole("link",{name:"参数修改"});
  async function edit(key,value){
   await p.locator("#parameters").waitFor({state:"visible"});
   const field=p.locator('#fields [data-key="'+key+'"]');
   const group=field.locator("xpath=ancestor::details[1]");
   if(!await group.evaluate(d=>d.open))await group.locator("summary").click();
   await field.fill(String(value));
  }
  assert.equal(await p.locator("#monthlyTarget").count(),0);
  await paramsLink.click();
  await edit("start",parts.year);await edit("other",54000);
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  await goalLink.click();
  const annualGap=p.locator("#targetGap"),actual=p.locator("#targetActual"),average=p.locator("#targetAverage");
  const number=n=>n.toLocaleString("zh-CN",{maximumFractionDigits:2});
  const posted=3500+Array.from({length:parts.month-1},(_,i)=>3500+(i+1)%3*500).reduce((a,b)=>a+b,0);
  const expectGap=async amount=>{
   await annualGap.filter({hasText:number(amount)}).waitFor({timeout:9000});
   assert.equal(await annualGap.innerText(),number(amount));
  };
  await expectGap(54000-posted);
  assert.equal(await p.locator("#targetPlan").innerText(),"54,000");
  assert.equal(await actual.innerText(),number(posted));
  assert.equal(await average.innerText(),number((54000-posted)/(13-parts.month)));
  assert.equal(await p.locator("#targetNote").innerText(),"剩余 "+(13-parts.month)+" 个月（含本月）");
  const months=p.locator("#targetHistory tbody tr");
  assert.equal(await months.count(),parts.month);
  for(const cells of await months.evaluateAll(rows=>rows.map(row=>Array.from(row.cells,c=>c.textContent)))){
   assert.equal(cells.length,2);assert.match(cells[1],/^[34],(500|000)$/);
  }
  const viewport=p.viewportSize();
  for(const width of [320,390]){
   await p.setViewportSize({width,height:844});
   assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   assert.ok(await months.evaluateAll(rs=>rs.every(r=>r.getBoundingClientRect().height<55)));
   assert.ok(await p.locator("#targetGap").evaluate(e=>e.getBoundingClientRect().bottom<innerHeight));
  }
  await p.setViewportSize(viewport);
  // A variable bonus is not a standing target. The true fortnightly
  // instalments in the wealth projection still fall two or three per month.
  await paramsLink.click();
  await edit("other",108000);await edit("bonus",36000);await edit("loan",500000);
  await edit("pay",2300);
  await p.locator('#fields [data-key="freq"]').selectOption("26");
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  await goalLink.click();
  await expectGap(48200-posted);
  assert.equal(await p.locator("#targetPlan").innerText(),"48,200");
  assert.equal(await actual.innerText(),number(posted));
  assert.equal((await read()).settings.parameters.bonus,36000);
  await paramsLink.click();
  await edit("bonus",0);await edit("pay",0);await edit("loan",0);await edit("other",54000);
  await goalLink.click();
  await expectGap(54000-posted);
  await paramsLink.click();await edit("start",parts.year-1);
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  await goalLink.click();await p.locator("#targetHistory details").nth(1).waitFor();
  assert.deepEqual((await read()).settings.views.monthlyTarget,{amount:999,currency:"AUD"});
  let reports=0;
  p.on("request",req=>{if(new URL(req.url()).pathname==="/api/expenses")reports++;});
  await p.reload();await expectGap(54000-posted);
  assert.equal(reports,1,"only the current year loads initially");
  const years=p.locator("#targetHistory details");
  assert.equal(await years.count(),2);
  await years.first().locator("summary").click();await years.first().locator("summary").click();
  assert.equal(await years.first().locator("tbody tr").count(),parts.month);
  assert.match(await years.first().locator("tbody tr").first().innerText(),/3,500/);
  await years.last().locator("summary").click();
  await years.last().locator("tbody tr").first().filter({hasText:/120/}).waitFor({timeout:8000});
  assert.equal(await years.last().locator("tbody tr").count(),12);
  assert.match(await years.last().locator("summary").innerText(),/还差 53,220/);
  assert.doesNotMatch(await years.last().innerText(),/平均每月|剩余|达标/);
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  assert.equal(reports,2);
  await p.locator("#goalRoute").selectOption("2");
  await annualGap.filter({hasText:"无需定投"}).waitFor({timeout:5000});
  await p.locator("#goalRoute").selectOption("0");
  await expectGap(54000-posted);
  await p.locator("#currency").selectOption("USD");
  const latest=years.first().locator("tbody td").first();
  await latest.filter({hasText:/1,995/}).waitFor({timeout:5000});
  const usd=await latest.innerText();
  assert.equal(await actual.innerText(),number(posted*.57));
  await p.getByRole("link",{name:"现金流"}).click();
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await p.locator("#targetUnit").textContent(),"USD");
  assert.equal(await p.locator("#cashInvestment").innerText(),"USD\u00a0"+usd+".00");
  assert.equal(reports,2,"both views use the same annual response across FX and route changes");
  await p.locator("#currency").selectOption("NZD");
  await p.locator("#expenseRefresh").click();
  await p.locator("#cashInvestment").filter({hasText:/4,400\.00/}).waitFor({timeout:8000});
  await goalLink.click();
  await expectGap(54000-posted-900);
  await paramsLink.click();await edit("other",posted);await goalLink.click();
  await p.locator("#gapLabel").filter({hasText:"超出"}).waitFor();
  await expectGap(900);
  assert.equal(await average.innerText(),"0");
  assert.equal(reports,3);
  await paramsLink.click();await edit("other",posted+900);await goalLink.click();
  await p.locator("#gapLabel").filter({hasText:/^已达标$/}).waitFor({timeout:5000});
  assert.equal(await average.innerText(),"0");
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  await offline(true);
  await p.getByRole("link",{name:"现金流"}).click();
  await p.locator("#expenseRefresh").click();
  await p.locator("#expenseStatus").filter({hasText:"暂不可用"}).waitFor({timeout:8000});
  await goalLink.click();
  await annualGap.filter({hasText:"待核对"}).waitFor({timeout:5000});
  assert.equal(await actual.innerText(),"—");assert.equal(await p.locator("#targetPlan").innerText(),number(posted+900));
  assert.equal(reports,4);
  await offline(false);
  await p.getByRole("button",{name:"重新核对"}).click();
  await expectGap(900);assert.equal(await p.locator("#gapLabel").innerText(),"还差");
  assert.equal(await p.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}).includes("IBKR synthetic")),false);
  await paramsLink.click();await edit("other",0);await edit("start",2025);
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.deepEqual((await read()).settings.views.monthlyTarget,{amount:999,currency:"AUD"});
  assert.equal(await p.locator("#fiFields summary span").last().innerText(),"财务自由");
  const retirement=p.locator('#fiFields [data-key="fiWorkYears"]'),life=p.locator('#fiFields [data-key="fiLife"]');
  assert.equal(await retirement.inputValue(),"2027");
  assert.equal(await life.inputValue(),"0");
  assert.equal(await p.locator("#saveDatabase").isVisible(),false);
  assert.deepEqual(await p.locator("#fiFields [data-key]").evaluateAll(els=>els.map(el=>el.dataset.key)),["fiWorkYears","fiLife","fiYears"]);
  await retirement.fill("2030");
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.fiWorkYears,4,"calendar year automatically saved as existing work-years field");
  await life.fill("1234");
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.fiLife,1234,"monthly spending saved without button or blur");
  await retirement.fill("2025");
  assert.equal(await retirement.getAttribute("aria-invalid"),"true");
  assert.equal((await read()).settings.parameters.fiWorkYears,4);
  await p.getByRole("link",{name:"财务自由",exact:true}).click();
  assert.match(await p.locator("#fiPeriod").innerText(),/2030 年1月辞职/);
  await p.getByRole("link",{name:"参数修改"}).click();
  await retirement.fill("2027");await life.fill("0");
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.fiWorkYears,1);
  assert.equal((await read()).settings.parameters.fiLife,0);
  await p.getByRole("link",{name:"目标",exact:true}).click();

  await p.locator("#goalRoute").selectOption("1");
  await p.getByRole("link",{name:"财务自由"}).click();
  assert.equal(await p.locator("#detailRoute").inputValue(),"1");
  assert.equal(await p.locator("#roadmap").isVisible(),false);
  await p.locator("#detailRoute").selectOption("0");
  await p.getByRole("link",{name:"目标",exact:true}).click();
  assert.equal(await p.locator("#goalRoute").inputValue(),"0");
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  const point=p.locator('[data-year="2025"]');
  await point.click();await p.locator("#roadmapAmount").fill("12000");await p.locator("#roadmapSave").click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  doc=await read();assert.deepEqual(doc.actuals["2025"],{amount:12000,currency:"NZD"});assert.equal(await point.getAttribute("data-status"),"reached");
  assert.match(await point.innerText(),/2,000\.00 NZD/);
  // Actuals never use inflation: toggle and currency only change formatting.
  await p.getByRole("link",{name:"财务自由"}).click();await p.locator("#real").check();await p.locator("#currency").selectOption("RMB");
  await p.getByRole("link",{name:"目标",exact:true}).click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  assert.deepEqual((await read()).actuals["2025"],{amount:12000,currency:"NZD"});assert.equal(await point.getAttribute("data-status"),"reached");
  await p.locator("#currency").selectOption("NZD");await p.getByRole("link",{name:"财务自由"}).click();await p.locator("#real").uncheck();
  await p.getByRole("link",{name:"目标",exact:true}).click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  // A different input currency and a different global display currency must
  // not reinterpret old actuals or store the new record as the display currency.
  await p.getByRole("link",{name:"参数修改"}).click();
  await p.locator("#baseCurrency").selectOption("AUD");
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  await p.getByRole("link",{name:"目标",exact:true}).click();
  await p.locator("#currency").selectOption("RMB");
  await p.locator('[data-year="2027"]').click();
  assert.match(await p.locator("#roadmapAmountLabel").innerText(),/AUD/);
  await p.locator("#roadmapAmount").fill("25000");await p.locator("#roadmapSave").click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  assert.deepEqual((await read()).actuals["2027"],{amount:25000,currency:"AUD"});
  await p.getByRole("link",{name:"参数修改"}).click();
  await p.locator("#baseCurrency").selectOption("NZD");
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  await p.getByRole("link",{name:"目标",exact:true}).click();
  await p.locator("#currency").selectOption("NZD");
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  assert.deepEqual((await read()).actuals["2027"],{amount:25000,currency:"AUD"});
  await p.locator('[data-year="2027"]').click();
  assert.match(await p.locator("#roadmapAmountLabel").innerText(),/AUD/);
  assert.equal(await p.locator("#roadmapAmount").inputValue(),"25000");
  await p.locator("#roadmapCancel").click();
  const thisYear=await p.evaluate(()=>new Date().getFullYear());
  assert.equal(await p.locator("#roadmapCurrentYear").innerText(),thisYear+" 年目标");
  if(thisYear===2026){
   assert.match(await p.locator("#roadmapCurrentSource").innerText(),/2025 年，非实时资产/);
   assert.match(await p.locator("#roadmapCurrentGap").innerText(),/已达标|还差/);
   await p.locator("#roadmapCurrentEdit").click();
   assert.match(await p.locator("#roadmapAmountLabel").innerText(),/NZD/);
   await p.locator("#roadmapCancel").click();
  }
  // Real browser worker checks only the revision of a verified local cache.
  const requests=async tag=>(await (await fetch(origin+"/_fixture/requests")).json())[tag];
  const beforeCheck=await requests("WealthFixtureA");
  await p.evaluate(()=>window.dispatchEvent(new Event("focus")));
  for(let i=0;i<100&&(await requests("WealthFixtureA")).unchanged===beforeCheck.unchanged;i++)await new Promise(r=>setTimeout(r,50));
  const afterCheck=await requests("WealthFixtureA");
  assert.ok(afterCheck.unchanged>beforeCheck.unchanged,"matching revision must use the lightweight response");
  assert.equal(afterCheck.full,beforeCheck.full,"same revision must not read the complete JSON document");
  // Another isolated device starts with no browser storage and reads the same DB.
  const b=await context("WealthFixtureB"),q=await b.newPage();q.on("pageerror",e=>errors.push(e.message));
  await q.goto(origin);await q.locator("#startup").waitFor({state:"hidden"});await q.locator('[data-year="2025"][data-status="reached"]').waitFor();
  await q.getByRole("link",{name:"参数修改"}).click();
  const stock=q.locator('[data-key="stock"]');await stock.fill("13000");
  await q.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,13000);
  const beforeMismatch=await requests("WealthFixtureA");
  await p.evaluate(()=>window.dispatchEvent(new Event("focus")));
  await p.locator('[data-year="2025"][data-status="behind"]').waitFor();
  assert.ok((await requests("WealthFixtureA")).full>beforeMismatch.full,"a changed revision downloads the new plan");
  assert.match(await p.locator('[data-year="2025"]').innerText(),/1,000\.00 NZD/);
  // Force a concurrent edit after p's last GET; p must not overwrite that revision.
  await offline(true);
  // A real second-device edit includes the locked-money anchor as well as
  // the numerical parameter; an inconsistent handcrafted document is not a
  // possible edit from the UI.
  await q.locator('[data-key="stock"]').fill("15000");
  await q.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,15000);
  await p.getByRole("link",{name:"参数修改"}).click();await p.locator('[data-key="stock"]').fill("14000");
  await p.locator('#storageStatus[data-sync="pending"]').filter({hasText:"尚未同步"}).waitFor();
  await offline(false);await p.evaluate(()=>window.dispatchEvent(new Event("online")));
  await p.locator('#storageStatus[data-sync="conflict"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,15000);
  p.once("dialog",dialog=>dialog.accept());await p.locator("#useServerPlan").click();
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal(await p.locator('[data-key="stock"]').inputValue(),"15000");
  // Server revision now unchanged: a temporarily unavailable request preserves
  // a local pending draft, then reconnect saves it with the original revision.
  await offline(true);
  await p.locator('[data-key="stock"]').fill("16000");
  await p.locator('#storageStatus[data-sync="pending"]').filter({hasText:"尚未同步"}).waitFor();
  assert.equal((await read()).settings.parameters.stock,15000);
  assert.equal(await p.locator('[data-key="stock"]').inputValue(),"16000");
  await offline(false);await p.evaluate(()=>window.dispatchEvent(new Event("online")));
  await p.locator('#storageStatus[data-sync="saved"]').waitFor();
  assert.equal((await read()).settings.parameters.stock,16000);
  await p.getByRole("link",{name:"目标",exact:true}).click();
  await p.locator('[data-year="2026"]').click();await p.locator("#roadmapAmount").fill("0");await p.locator("#roadmapSave").click();
  await p.locator('#planSyncStatus[data-sync="saved"]').waitFor();assert.deepEqual((await read()).actuals["2026"],{amount:0,currency:"NZD"});
  await q.evaluate(()=>window.dispatchEvent(new Event("focus")));
  await q.locator('[data-key="stock"]').evaluate(el=>el.value); // same tab keeps its parameter panel.
  await q.waitForFunction(()=>document.querySelector('[data-key="stock"]').value==="16000");
  await q.getByRole("link",{name:"目标",exact:true}).click();
  await q.locator('[data-year="2026"][data-status="behind"]').waitFor();
  await p.setViewportSize({width:320,height:730});
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepEqual(errors,[]);
  // The calendar year is independent of the database revision. Use a real
  // SQLite read and browser clock, not a simulated production account write.
  const rolloverContext=await context("WealthFixtureYear",{timezoneId:"Pacific/Auckland"});
  const y=await rolloverContext.newPage();y.on("pageerror",e=>errors.push(e.message));
  await y.clock.install({time:new Date("2026-12-31T10:59:00Z")});
  await y.goto(origin);await y.locator("#startup").waitFor({state:"hidden"});
  await y.locator('#planSyncStatus[data-sync="saved"]').waitFor();
  const title=y.locator("#roadmapCurrentYear"),source=y.locator("#roadmapCurrentSource");
  assert.equal(await title.innerText(),"2026 年目标");
  assert.match(await source.innerText(),/今年已记录/);
  const previous=await read(),oldListNode=await y.locator('[data-year="2026"]').elementHandle();
  const beforeYearCheck=await requests("WealthFixtureYear");
  await y.clock.fastForward(65000);
  assert.equal(await title.innerText(),"2027 年目标");
  assert.match(await source.innerText(),/今年已记录/); // 2027 AUD record already exists.
  const point2027=y.locator('[data-year="2027"]'),gap=y.locator("#roadmapCurrentGap");
  assert.equal(await gap.getAttribute("data-status"),await point2027.getAttribute("data-status"));
  const amountText=text=>Number(text.match(/[\d,]+\.\d{2}(?= NZD)/)?.[0].replaceAll(",",""));
  const currentTarget=amountText(await y.locator("#roadmapCurrentTarget").innerText());
  const currentActual=amountText(await y.locator("#roadmapCurrentActual").innerText());
  assert.ok(Number.isFinite(currentTarget)&&Number.isFinite(currentActual));
  assert.ok(Math.abs(amountText(await gap.innerText())-Math.abs(currentActual-currentTarget))<=0.02);
  assert.equal(await oldListNode.evaluate(el=>el.isConnected),true,"calendar-only refresh preserves roadmap nodes");
  await y.locator("#roadmapCurrentEdit").click();
  assert.match(await y.locator("#roadmapEditTitle").innerText(),/^2027 年/);
  assert.match(await y.locator("#roadmapAmountLabel").innerText(),/AUD/);
  assert.equal(await y.locator("#roadmapAmount").inputValue(),"25000");
  await y.locator("#roadmapCancel").click();
  // Simulate a sleeping/backgrounded page whose timers did not run: a
  // wall-clock jump followed by visibility/focus must refresh immediately.
  await y.clock.setSystemTime(new Date("2026-12-31T10:59:55Z"));
  await y.evaluate(()=>window.dispatchEvent(new Event("focus")));
  assert.equal(await title.innerText(),"2026 年目标");
  await y.clock.setSystemTime(new Date("2026-12-31T11:00:05Z"));
  await y.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  assert.equal(await title.innerText(),"2027 年目标");
  // The edit action itself also synchronizes the display year before using it.
  await y.clock.setSystemTime(new Date("2026-12-31T10:59:55Z"));
  await y.evaluate(()=>window.dispatchEvent(new Event("focus")));
  assert.equal(await title.innerText(),"2026 年目标");
  await y.clock.setSystemTime(new Date("2026-12-31T11:00:05Z"));
  await y.locator("#roadmapCurrentEdit").click();
  assert.equal(await title.innerText(),"2027 年目标");
  assert.match(await y.locator("#roadmapEditTitle").innerText(),/^2027 年/);
  await y.locator("#roadmapCancel").click();
  assert.deepEqual(await read(),previous,"rollover and opening/cancelling an editor cannot write the plan");
  assert.equal((await requests("WealthFixtureYear")).full,beforeYearCheck.full,"calendar changes must not reload the full JSON");
  assert.deepEqual(errors,[]);
  await rolloverContext.close();
 }catch(error){console.log(trace);if(p&&!p.isClosed())console.log("PLAN_FIXTURE_STATUS",await p.locator("#planSyncStatus").textContent().catch(()=>""),await p.evaluate(()=>({controlled:!!navigator.serviceWorker?.controller,online:navigator.onLine})).catch(()=>({})));throw error;}finally{await browser?.close();if(child.exitCode===null){child.kill();await once(child,"exit");}await rm(tmp,{recursive:true,force:true});}
});
