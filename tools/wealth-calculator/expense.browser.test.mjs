import {test} from "node:test";
import {testParameters} from "./test-fixtures.mjs";
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile,mkdir,mkdtemp,cp,rm,writeFile} from "node:fs/promises";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {tmpdir} from "node:os";
import {extname,resolve,sep} from "node:path";
import {chromium,webkit,devices} from "playwright";
const browserType=process.env.WEALTH_BROWSER==="webkit"?webkit:chromium;
const {defaultBrowserType:ignored,...iphone}=devices["iPhone 13"];
const root=resolve("dist/wealth-calculator");
const mime={".html":"text/html",".js":"text/javascript",".mjs":"text/javascript",".css":"text/css",".json":"application/json"};
const launch={headless:true,...(browserType===chromium&&process.env.WEALTH_CHROMIUM_EXECUTABLE?{executablePath:process.env.WEALTH_CHROMIUM_EXECUTABLE,args:["--no-sandbox","--disable-dev-shm-usage"]}:{})};

test("actual expense tab: real navigation, all-month and per-month drilldown, shared display currency and reference FX, private data not persisted", {timeout:60000},async()=>{
 let requests=0,fail=false,forced=false,categorized=false,diningCategorized=false,groceryCategorized=false,mergedCategorized=false;
 const server=createServer(async(req,res)=>{
  const url=new URL(req.url,"http://localhost");
  if(url.pathname==="/api/expenses"){
   requests++;forced ||= url.searchParams.get("refresh")==="1";
   if(fail){
    const [status,type,body]=fail===true?[503,"application/json","{}"]:fail;
    res.writeHead(status,{"Content-Type":type,"Cache-Control":"no-store"});res.end(body);return;
   }
   const year=Number(url.searchParams.get("year"));
   res.writeHead(200,{"Content-Type":"application/json","Cache-Control":"no-store"});
   const extra=categorized?[
    {date:year+"-01-02",category:"Utilities",merchant:"Watercare synthetic bill",amount:20,currency:"NZD"},
    {date:year+"-01-03",category:"未分类",merchant:"Powershop synthetic bill",amount:30,currency:"NZD"},
    {date:year+"-01-04",category:"Internet and phone",merchant:"Skinny Broadband synthetic bill",amount:40,currency:"NZD"},
    {date:year+"-01-05",category:"未分类",merchant:"Unknown synthetic bill",amount:10,currency:"NZD"},
    {date:year+"-01-06",category:"Local Government",merchant:"AUCKLAND COUNCIL",amount:50,currency:"NZD"},
    {date:year+"-01-07",category:"Insurance",merchant:"Mock home insurance",amount:60,currency:"NZD"}]:[];
   if(diningCategorized)extra.push(
    {date:year+"-01-08",category:"Dining",merchant:"DOORDASH mock order",amount:30,currency:"NZD"},
    {date:year+"-01-09",category:"Cafes and restaurants",merchant:"Mock restaurant purchase",amount:40,currency:"NZD"});
   if(groceryCategorized)extra.push(
    {date:year+"-01-10",category:"Groceries",merchant:"WINDCAVE*EXAMPLE SUPERMARKET",amount:12,currency:"NZD"},
    {date:year+"-01-11",category:"Supermarkets and grocery stores",merchant:"Example Asian market",amount:23,currency:"NZD"});
   if(mergedCategorized)extra.push(
    {date:year+"-01-12",category:"Building and carpentry services",merchant:"Synthetic carpenter",amount:10,currency:"NZD"},
    {date:year+"-01-13",category:"房屋维修",merchant:"Synthetic home repair",amount:20,currency:"NZD"},
    {date:year+"-01-14",category:"Train and rail transport services",merchant:"Synthetic train",amount:5,currency:"NZD"},
    {date:year+"-01-15",category:"Bus and shuttle transport services",merchant:"Synthetic bus trip",amount:15,currency:"NZD"});
   res.end(JSON.stringify({year,accounts:3,transactionAccounts:2,excludedTransfers:1,firstDate:year+"-01-01",cacheMode:year===Number(new Intl.DateTimeFormat("en",{timeZone:"Pacific/Auckland",year:"numeric"}).format(new Date()))?"incremental":"archive",historicalThrough:year+"-02-01",fetchedAt:year+"-03-01T00:00:00Z",incomeItems:[{date:year+"-01-01",category:"salary",merchant:"Mock employer",amount:1000,currency:"NZD"},{date:year+"-02-01",category:"rent",merchant:"Mock tenant",amount:150,currency:"NZD"}],cashFlows:[
    {date:year+"-01-01",category:"salary",amount:1000,currency:"NZD"},
    {date:year+"-01-01",category:"invest",amount:-300,currency:"NZD"},
    {date:year+"-01-01",category:"transfer_out",amount:-333,currency:"NZD"},
    {date:year+"-01-01",category:"spend",amount:-25,currency:"NZD"},
    {date:year+"-02-01",category:"rent",amount:150,currency:"NZD"},
    {date:year+"-02-01",category:"spend",amount:-20,currency:"NZD"},...extra.map(r=>({date:r.date,category:r.category==="未分类"?"unknown_out":"spend",amount:-r.amount,currency:r.currency}))],items:[
    {date:year+"-01-01",category:"Mock food",merchant:"Mock shop <script>",amount:25,currency:"NZD",card:"amex"},
    {date:year+"-01-05",category:"退款（已剔除）",merchant:"Mock refund",amount:-5,currency:"NZD",refund:true,card:"amex"},
    {date:year+"-02-01",category:"Mock travel",merchant:"Mock bus",amount:20,currency:"NZD",card:"platinum"},
    {date:year+"-01-01",category:"投资",merchant:"Mock investment",amount:300,currency:"NZD"},
    {date:year+"-01-02",category:"内部转账（已剔除）",merchant:"Mock own transfer",amount:333,currency:"NZD"},
    {date:year+"-01-03",category:"再融资（已剔除）",merchant:"Mock refinance",amount:900000,currency:"NZD"},...extra]}));return;
  }
  try{const p=resolve(root,"."+url.pathname);if(!p.startsWith(root+sep))throw Error("path");
   const file=await readFile(p);res.writeHead(200,{"Content-Type":mime[extname(p)]??"text/plain"});res.end(file);
  }catch{res.writeHead(404);res.end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 const browser=await browserType.launch(launch);
 try{
  const c=await browser.newContext(process.env.WEALTH_MOBILE==="1"?iphone:{});
  const p=await c.newPage();
  const settingsKey="ai-time-management:wealth-calculator:parameters";
  await c.addInitScript(({key,parameters})=>{if(!localStorage.getItem(key))localStorage.setItem(key,JSON.stringify({parameters,views:{currency:"USD",real:true}}));},{key:settingsKey,parameters:{...testParameters,currentAge:41,inflation:12}});
  // Mock the public FX request in every document before app modules run.
  // WebKit can bypass page routing for fetches controlled by a service worker.
  // The native Response exercises the same JSON parsing without live quote drift.
  await c.addInitScript(()=>{
   const fetchOriginal=window.fetch.bind(window);
   window.fetch=(input,...args)=>{
    const url=typeof input==="string"?input:input instanceof URL?input.href:input.url;
    if(!String(url).startsWith("https://api.frankfurter.dev/"))return fetchOriginal(input,...args);
    sessionStorage.setItem("expense-test-fx-count",String(Number(sessionStorage.getItem("expense-test-fx-count")??0)+1));
    const rows=[["AUD",.8],["CNY",4],["USD",.5]].map(([quote,rate])=>({date:"2026-01-01",base:"NZD",quote,rate}));
    return Promise.resolve(new Response(JSON.stringify(rows),{status:200,headers:{"Content-Type":"application/json"}}));
   };
  });
  await c.route("https://**/*",route=>route.abort());
  await p.goto("http://127.0.0.1:"+server.address().port+"/index.html");
  await p.locator("#startup").waitFor({state:"hidden"});
  const animation=p.locator(".pip-startup .pip-skip");
  if(await animation.isVisible())await animation.click();
  assert.deepEqual(await p.locator("nav.page-tabs a").allTextContents(),["目标","财务自由","现金流","参数修改"]);
  // Simulation fixture intentionally starts with USD and real purchasing-power display.
  assert.equal(await p.locator("#real").isChecked(),true);
  assert.equal(await p.locator("#currency").inputValue(),"USD");
  await p.locator("#fxStatus").filter({hasText:"ECB 2026-01-01"}).waitFor();
  const simulatorSettings=await p.evaluate(key=>JSON.parse(localStorage.getItem(key)),settingsKey);
  const themeBefore=await p.evaluate(()=>document.documentElement.dataset.theme);
  await p.evaluate(()=>{window.__expenseHostToken={};});
  const fxKey="wealth-calculator:fx-reference-v1",simulatorFx=await p.evaluate(key=>localStorage.getItem(key),fxKey);
  await p.getByRole("link",{name:"现金流"}).click();
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await p.locator("#expenseCurrency").count(),0);
  assert.equal(await p.locator("#real").isVisible(),false);
  assert.equal(await p.evaluate(()=>Boolean(window.__expenseHostToken)),true);
  assert.match(p.url(),/index\.html#cash$/);
  assert.equal(await p.locator("#currency").inputValue(),"USD");
  await p.locator("#fxStatus").filter({hasText:"ECB 2026-01-01"}).waitFor();
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").innerText(),/USD\s+22\.50/);
  assert.deepEqual((await p.locator(".flow-kpis strong").allTextContents()).map(value=>Number(value.replace(/[^0-9.]/g,""))),[575,172.5,402.5]);
  assert.equal(await p.evaluate(()=>sessionStorage.getItem("expense-test-fx-count")),"1");
  const firstRequestCount=requests;
  const expenseNode=await p.locator("#expenseReport").elementHandle();
  await p.getByRole("link",{name:"财务自由"}).click();
  await p.locator("#annual").waitFor({state:"visible"});
  assert.equal(await p.locator("#expenseReport").isVisible(),false);
  await p.getByRole("link",{name:"现金流"}).click();
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await p.evaluate(el=>el===document.getElementById("expenseReport"),expenseNode),true);
  assert.equal(requests,firstRequestCount,"tab switching must not call Akahu again");
  assert.equal(await p.evaluate(()=>Boolean(window.__expenseHostToken)),true);
  await p.locator("#currency").selectOption("NZD");
  assert.equal(await p.locator('[data-fx-rate="AUD"]').innerText(),"0.80");
  assert.equal(await p.evaluate(()=>document.documentElement.dataset.theme),themeBefore);
  const beforeThemeTotals=await p.locator(".flow-kpis strong").allTextContents();
  const beforeThemeRequests=requests;
  assert.equal(await p.locator("#themeToggle,.pip-startup").count(),0);
  assert.equal(await p.locator("html").getAttribute("data-theme"),"wuxia");
  assert.equal(await p.evaluate(key=>JSON.parse(localStorage.getItem(key)).views.theme,settingsKey),"wuxia");
  assert.deepEqual(await p.locator(".flow-kpis strong").allTextContents(),beforeThemeTotals);
  assert.equal(requests,beforeThemeRequests,"Changing theme must not fetch bank records again");

  assert.match(await p.locator(".expense-nominal").innerText(),/不作通胀调整/);
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").textContent(),/45.00/);
  assert.equal(await p.locator(".expense-category").count(),3);
  assert.equal(await p.locator(".income-category").count(),2);
  // Income/expense category bars share markup, not semantic colors.
  const barColors=async selector=>p.locator(selector).evaluateAll(els=>els.map(el=>getComputedStyle(el).backgroundColor));
  assert.deepEqual(await barColors(".income-category .expense-share i"),["rgb(135, 220, 174)","rgb(135, 220, 174)"]);
  assert.deepEqual(await barColors(".expense-category .expense-share i"),["rgb(239, 136, 120)","rgb(239, 136, 120)"]);
  assert.equal(await p.locator(".expense-category summary").filter({hasText:"投资"}).locator(".expense-share").count(),0);
  assert.match(await p.locator(".income-category summary").first().innerText(),/1000|1,000/);
  await p.locator("#expenseSort").selectOption("amount-asc");
  assert.match(await p.locator(".income-category summary").first().innerText(),/150.00/);
  assert.deepEqual(await barColors(".income-category .expense-share i"),["rgb(135, 220, 174)","rgb(135, 220, 174)"]);
  await p.locator(".income-category summary").first().click();
  assert.match(await p.locator(".income-transaction").first().innerText(),/Mock tenant/);
  await p.locator("#expenseSort").selectOption("amount-desc");
  await p.locator(".income-category[open] summary").click();

  assert.doesNotMatch(await p.locator("#expenseFilter").innerText(),/已剔除/);
  assert.match(await p.locator(".expense-category summary").filter({hasText:"Mock food"}).innerText(),/55\.6%/);
  assert.match(await p.locator(".expense-category summary").filter({hasText:"Mock travel"}).innerText(),/44\.4%/);
  assert.doesNotMatch(await p.locator(".expense-category summary").filter({hasText:"投资"}).innerText(),/%/);
  assert.match(await p.locator("#expenseStatus").textContent(),/3 个账户/);
  assert.deepEqual((await p.locator(".flow-kpis strong").allTextContents()).map(value=>Number(value.replace(/[^0-9.]/g,""))),[1150,345,805]);
  assert.match(await p.locator(".cash-unresolved").innerText(),/333.00/);
  assert.match(await p.locator("#expenseStatus").textContent(),/本月已读取|历史存档/);
  assert.match(await p.locator("#expenseStatus").textContent(),/读取于/);
  assert.equal(await p.locator("#expenseDiagnosticPanel").getAttribute("open"),null);
  await p.locator("#expenseDiagnosticPanel summary").click();
  assert.match(await p.locator("#expenseDiagnostics").innerText(),/历史存档截至/);
  await p.locator("#expenseDiagnosticPanel summary").click();
  assert.match(await p.locator("#cardSpendTotal").innerText(),/全年.*45.00/);
  assert.equal(await p.locator("#cardSpendPanel").getAttribute("open"),null);
  await p.locator("#cardSpendPanel summary").click();
  const cardText=await p.locator("#cardSpend").innerText();
  assert.match(cardText,/1月[\s\S]*25.00[\s\S]*25.00/);
  assert.match(cardText,/2月[\s\S]*20.00[\s\S]*20.00/);
  assert.match(cardText,/全年[\s\S]*45.00/);
  await p.locator("#cardSpendPanel summary").click();
  assert.equal(await p.locator("#cardSpend").isVisible(),false);
  const originalTotals=await p.locator(".flow-kpis strong").allTextContents();
  await p.locator("#expenseFilter").selectOption("Mock food");
  assert.match(await p.locator("#expenseMatch").innerText(),/1 \/ 3/);
  assert.equal(await p.locator(".expense-category").count(),1);
  await p.locator("#expenseSort").selectOption("amount-asc");
  await p.locator(".expense-category summary").click();
  assert.match(await p.locator(".expense-transaction").first().innerText(),/Mock shop/);
  assert.equal(await p.locator(".expense-transaction").filter({hasText:"Mock refund"}).count(),0);
  await p.locator("#expenseSearch").fill("bus");
  assert.match(await p.locator("#expenseMatch").innerText(),/0 \/ 3/);
  await p.locator("#expenseFilter").selectOption("");
  assert.match(await p.locator("#expenseMatch").innerText(),/1 \/ 3/);
  assert.deepEqual(await p.locator(".flow-kpis strong").allTextContents(),originalTotals);
  await p.locator("#expenseSearch").fill("");
  await p.locator("#expenseSort").selectOption("date-desc");
  const opened=await p.locator(".expense-category[open] summary").count();
  if(opened)await p.locator(".expense-category[open] summary").click();
  const ring=p.getByRole("slider",{name:"现金流分布"});
  await ring.press("Home");assert.match(await ring.getAttribute("aria-valuetext"),/工资/);
  await ring.press("Escape");
  assert.match(await p.locator('[data-category="invest"]').innerText(),/投资.*300.00/s);
  if(process.env.WEALTH_AUDIT_SCREENSHOTS){
   await mkdir(process.env.WEALTH_AUDIT_SCREENSHOTS,{recursive:true});
   await p.locator("#cashFlowPie").screenshot({path:resolve(process.env.WEALTH_AUDIT_SCREENSHOTS,"cash-flow-pie.png"),animations:"disabled"});
   await p.screenshot({path:resolve(process.env.WEALTH_AUDIT_SCREENSHOTS,"cash-flow-page.png"),fullPage:true,animations:"disabled"});
  }
  await p.locator('[data-month="1"]').click();
  assert.match(await p.locator("#cashFlowPeriod").innerText(),/1月/);
  assert.match(await p.locator(".flow-kpis strong").last().innerText(),/675.00/);
  assert.equal(await p.locator('[data-category="rent"]').count(),0);
  assert.match(await p.locator("#expenseMonthTotal").textContent(),/25.00/);
  assert.match(await p.locator("#cardSpendTotal").innerText(),/1月.*25.00/);
  await p.locator(".expense-category summary").filter({hasText:"Mock food"}).click();
  await p.locator(".expense-transaction").first().waitFor({state:"visible"});
  assert.equal(await p.locator(".expense-transaction").count(),1);
  assert.equal(await p.locator(".expense-transaction script").count(),0);
  assert.ok((await p.locator(".expense-transaction").allTextContents()).join("").includes("Mock shop <script>"));
  assert.match(await p.locator(".expense-transaction").filter({hasText:"Mock shop"}).locator("b").innerText(),/NZD\s+25\.00/);
  assert.equal(await p.locator(".expense-transaction").filter({hasText:"Mock refund"}).count(),0);
  await p.locator("#currency").selectOption("AUD");
  assert.match(await p.locator("#expenseMonthTotal").textContent(),/20\.00/);
  assert.match(await p.locator(".expense-transaction").filter({hasText:"Mock shop"}).innerText(),/NZD 25\.00/);
  await p.locator("#currency").selectOption("NZD");
  const afterCurrency=await p.evaluate(key=>JSON.parse(localStorage.getItem(key)),settingsKey);
  assert.deepEqual(afterCurrency,{...simulatorSettings,views:{...simulatorSettings.views,currency:"NZD",fiCurrency:"NZD",theme:"wuxia"}});
  assert.equal(await p.evaluate(key=>localStorage.getItem(key),fxKey),simulatorFx);
  assert.match(await p.locator("#expenseMonthTotal").textContent(),/25.00/);
  assert.match(await p.locator("#cardSpendTotal").innerText(),/1月.*25.00/);
  const wide=await p.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+2);assert.equal(wide,true);
  const originalViewport=p.viewportSize();
  await p.setViewportSize({width:320,height:720});
  const small=await p.evaluate(()=>({reflow:document.documentElement.scrollWidth<=window.innerWidth+2,targets:[...document.querySelectorAll(".expense-month:not(:disabled)")].map(el=>el.getBoundingClientRect().width)}));
  assert.equal(small.reflow,true);assert.ok(small.targets.every(width=>width>=24));
  await p.setViewportSize(originalViewport??{width:1280,height:720});
  const stored=await p.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}));assert.ok(!stored.includes("Mock shop"));
  const oldYear=Number(await p.locator("#expenseYear").inputValue())-1;
  await p.locator("#expenseYear").selectOption(String(oldYear));
  await p.locator("#expensePeriod").filter({hasText:String(oldYear)}).waitFor({state:"visible"});
  assert.match(await p.locator("#expenseStatus").innerText(),/历史存档/);
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").innerText(),/45\.00/);
  assert.deepEqual((await p.locator(".flow-kpis strong").allTextContents()).map(value=>Number(value.replace(/[^0-9.]/g,""))),[1150,345,805]);
  assert.ok(requests>=2);
  fail=true;await p.locator("#expenseRefresh").click();
  await p.locator("#expenseStatus").filter({hasText:"暂不可用"}).waitFor();
  assert.equal(await p.locator("#expenseReport").isVisible(),false);assert.equal(forced,true);
  const refresh=p.locator("#expenseRefresh"),status=p.locator("#expenseStatus");
  for(const [response,reason] of [
   [[502,"text/html","gateway"],"服务暂不可用"],
   [[403,"text/html","denied"],"访问权限"],
   [[200,"application/json","synthetic-invalid-response"],"格式异常"],
   [[404,"text/html","missing"],"私网"]
  ]){
   fail=response;
   await refresh.click();
   await p.waitForFunction(text=>!document.querySelector("#expenseRefresh").disabled&&document.querySelector("#expenseStatus").textContent.includes(text),reason,{timeout:5000});
   assert.equal(await refresh.innerText(),"重试");
   assert.equal(await status.getAttribute("data-warning"),"true");
   assert.doesNotMatch(await status.innerText(),/gateway|denied|synthetic-invalid-response|missing/);
   assert.equal(await p.locator("#expenseReport").isVisible(),false);
   assert.equal(await p.locator("#expenseYear").inputValue(),String(oldYear));
  }
  // The setting changed in the cash-flow control must reach both simulated pages.
  fail=false;
  await p.locator("#currency").selectOption("RMB");
  await p.locator('nav a[href="#fi"]').click();await p.locator("#startup").waitFor({state:"hidden"});
  if(await animation.isVisible())await animation.click();
  assert.equal(await p.locator("#currency").inputValue(),"RMB");
  assert.equal(await p.locator("#real").isChecked(),true);
  // Conversely the other tabs update the canonical setting, not an independent one.
  await p.locator("#currency").selectOption("USD");
  assert.equal(await p.evaluate(key=>JSON.parse(localStorage.getItem(key)).views.currency,settingsKey),"USD");
  await p.getByRole("link",{name:"财务自由"}).click();
  // The retirement HTML initially contains NZD until its async module graph
  // has populated the input fields and synchronized the canonical settings.
  await p.locator("#fields [data-key]").first().waitFor({state:"attached"});
  await p.waitForFunction(()=>document.getElementById("currency")?.value==="USD");
  assert.equal(await p.locator("#currency").inputValue(),"USD");
  assert.equal(await p.locator("html").getAttribute("data-theme"),"wuxia");
  assert.equal(await p.locator("#real").isChecked(),true);
  await p.locator("#currency").selectOption("AUD");
  assert.equal(await p.evaluate(key=>JSON.parse(localStorage.getItem(key)).views.currency,settingsKey),"AUD");
  await p.getByRole("link",{name:"现金流"}).click();
  // The previous forced refresh failed; retry explicitly, not on switching tabs.
  await p.locator("#expenseRefresh").click();
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await refresh.innerText(),"刷新");
  assert.equal(await p.locator("#currency").inputValue(),"AUD");
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").innerText(),/AUD\s+36\.00/);
  assert.match(await p.locator("#cardSpendTotal").innerText(),/36\.00/);
  assert.deepEqual((await p.locator(".flow-kpis strong").allTextContents()).map(value=>Number(value.replace(/[^0-9.]/g,""))),[920,276,644]);
  assert.equal(await p.evaluate(key=>localStorage.getItem(key),fxKey),simulatorFx);
  // A new browser tab changing the setting updates the open expense tab in place.
  const otherPage=await c.newPage();
  await otherPage.goto("http://127.0.0.1:"+server.address().port+"/index.html");
  await otherPage.locator("#startup").waitFor({state:"hidden"});
  const otherAnimation=otherPage.locator(".pip-startup .pip-skip");
  if(await otherAnimation.isVisible())await otherAnimation.click();
  await otherPage.locator("#currency").selectOption("RMB");
  await p.waitForFunction(()=>document.getElementById("currency").value==="RMB");
  assert.match(await p.locator("#expenseAnnual").innerText(),/CNY\s+180\.00/);
  await otherPage.close();
  assert.equal(await p.evaluate(key=>JSON.parse(localStorage.getItem(key)).views.currency,settingsKey),"RMB");
  // Check history traversal before reload: browser reload history behavior
  // must not obscure which document is being restored.
  await p.goBack();
  await p.waitForURL(url=>url.hash==="#fi");
  await p.waitForFunction(()=>document.getElementById("currency")?.value==="RMB");
  assert.equal(await p.locator("#currency").inputValue(),"RMB");
  // Same-document history preserves the cashflow panel while its host currency changes.
  await p.locator("#currency").selectOption("USD");
  assert.equal(await p.evaluate(key=>JSON.parse(localStorage.getItem(key)).views.currency,settingsKey),"USD");
  const beforeReturn=requests;
  await p.goForward();
  await p.waitForURL(url=>url.hash==="#cash");
  await p.locator("#expenseReport").waitFor({state:"visible"});
  await p.waitForFunction(()=>document.getElementById("currency")?.value==="USD");
  assert.equal(await p.locator("#currency").inputValue(),"USD");
  assert.equal(requests,beforeReturn,"same-document history must not re-fetch bank data");
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").innerText(),/USD\s+22\.50/);
  await p.reload();
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await p.locator("#currency").inputValue(),"USD");
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").innerText(),/USD\s+22\.50/);
  assert.equal(await p.evaluate(()=>sessionStorage.getItem("expense-test-fx-count")),"1");
  const refreshedFx=JSON.parse(await p.evaluate(key=>localStorage.getItem(key),fxKey));
  const previousFx=JSON.parse(simulatorFx);
  for(const key of ["fx","rmbfx","usdfx"])assert.equal(refreshedFx[key],previousFx[key]);
  assert.equal(refreshedFx.date,previousFx.date);

  // With no stored rates and a failed FX fetch, preserve native records and do
  // not invent cross-currency values. The report remains online-only.
  const missing=await browser.newContext(process.env.WEALTH_MOBILE==="1"?iphone:{});
  await missing.route("https://**/*",route=>route.abort());
  await missing.addInitScript(()=>{const original=window.fetch.bind(window);window.fetch=(input,options)=>String(input).startsWith("https://")?Promise.reject(new Error("mock unavailable FX")):original(input,options);});
  const missingPage=await missing.newPage();
  await missingPage.goto("http://127.0.0.1:"+server.address().port+"/expenses.html");
  await missingPage.locator("#expenseReport").waitFor({state:"visible"});
  await missingPage.locator("#fxStatus").filter({hasText:"暂无完整汇率"}).waitFor();
  assert.equal(await missingPage.locator("#expenseCurrency").inputValue(),"NZD");
  await missingPage.locator("#expenseAll").click();
  assert.match(await missingPage.locator("#expenseAnnual").innerText(),/45\.00/);
  await missingPage.locator("#expenseCurrency").selectOption("AUD");
  assert.equal(await missingPage.locator("#expenseAnnual").innerText(),"—");
  assert.match(await missingPage.locator("#expenseStatus").innerText(),/缺失汇率/);
  await missing.close();
  // With classified and unclassified utilities, the requested rollup remains
  // a two-level disclosure, conserving every bill and all cash-flow totals.
  categorized=true;
  await p.locator("#currency").selectOption("NZD");
  await p.locator("#expenseRefresh").click();
  // A refresh intentionally keeps the previously rendered report visible.
  // Await completion, not the already-visible old report, before changing filters.
  await p.locator("#expenseRefresh:not([disabled])").waitFor({state:"visible"});
  await p.locator("#expenseAll").click();
  assert.match(await p.locator("#expenseAnnual").innerText(),/255\.00/);
  assert.match(await p.locator('[data-category="spend"]').innerText(),/255\.00/);
  assert.equal(await p.locator('[data-category="unknown_out"]').count(),0);
  const consumption=p.locator(".expense-consumption");
  assert.equal(await consumption.count(),1);
  assert.match(await consumption.locator(":scope > summary").innerText(),/住房固定开支.*200\.00/s);
  assert.equal(await p.locator('#expenseFilter option[value="消费"]').count(),0);
  assert.equal(await p.locator('#expenseFilter option[value="Local Government"]').count(),0);
  assert.equal(await consumption.locator(".expense-subcategory").count(),0);
  await consumption.locator(":scope > summary").click();
  await consumption.locator(".expense-subcategory").first().waitFor();
  const childNames=await consumption.locator(".expense-subcategory > summary > span").allTextContents();
  assert.deepEqual(childNames.sort(),["水费","电费","网费","地税","保险"].sort());
  const rates=consumption.locator('.expense-subcategory[data-detail-key="住房固定开支 / 地税"]');
  await rates.locator(":scope > summary").click();
  await rates.locator(".expense-transaction").first().waitFor();
  assert.match(await rates.locator(".expense-transaction").innerText(),/AUCKLAND COUNCIL.*50\.00/s);
  const unknown=p.locator('.expense-category[data-detail-key="未分类支出"]');
  assert.equal(await unknown.count(),1);
  assert.match(await unknown.locator(":scope > summary").innerText(),/未分类支出.*10\.00/s);
  assert.equal(await consumption.locator('[data-detail-key="住房固定开支 / 未分类支出"]').count(),0);
  const water=consumption.locator('.expense-subcategory[data-detail-key="住房固定开支 / 水费"]');
  await water.locator(":scope > summary").click();
  await water.locator(".expense-transaction").first().waitFor();
  assert.match(await water.locator(".expense-transaction").innerText(),/Watercare synthetic bill.*20\.00/s);
  await p.locator("#expenseSort").selectOption("amount-asc");
  await water.locator(".expense-transaction").first().waitFor();
  assert.equal(await consumption.getAttribute("open"),"");
  assert.equal(await water.getAttribute("open"),"");
  await p.locator("#expenseFilter").selectOption("住房固定开支");
  assert.match(await p.locator("#expenseMatch").innerText(),/5 \/ 9/);
  await p.locator("#expenseFilter").selectOption("未分类支出");
  assert.match(await p.locator("#expenseMatch").innerText(),/1 \/ 9/);
  assert.equal(await consumption.count(),0);
  await unknown.locator(":scope > summary").click();
  await unknown.locator(".expense-transaction").first().waitFor();
  assert.match(await unknown.locator(".expense-transaction").innerText(),/Unknown synthetic bill.*10\.00/s);
  await p.locator("#expenseFilter").selectOption("网费");
  assert.match(await p.locator("#expenseMatch").innerText(),/1 \/ 9/);
  assert.match(await consumption.locator(":scope > summary").innerText(),/40\.00/);
  await p.locator("#expenseFilter").selectOption("");
  await p.locator("#expenseSearch").fill("Powershop");
  assert.match(await p.locator("#expenseMatch").innerText(),/1 \/ 9/);
  assert.match(await consumption.locator(":scope > summary").innerText(),/30\.00/);
  assert.match(await p.locator("#expenseAnnual").innerText(),/255\.00/);
  assert.deepEqual((await p.locator(".flow-kpis strong").allTextContents()).map(value=>Number(value.replace(/[^0-9.]/g,""))),[1150,555,595]);
  // A backend-normalized dining purchase and an existing dining category
  // share one detail group without absorbing unknown or household rows.
  diningCategorized=true;
  await p.locator("#expenseSearch").fill("");
  await p.locator("#expenseRefresh").click();
  const dining=p.locator('.expense-category[data-detail-key="餐饮外卖"]');
  await dining.waitFor();
  assert.match(await dining.locator(":scope > summary").innerText(),/餐饮外卖.*70\.00/s);
  await p.locator("#expenseFilter").selectOption("餐饮外卖");
  assert.match(await p.locator("#expenseMatch").innerText(),/2 \/ 11/);
  await dining.locator(":scope > summary").click();
  await dining.locator(".expense-transaction").first().waitFor();
  assert.match(await dining.innerText(),/DOORDASH mock order/);
  assert.match(await dining.innerText(),/Mock restaurant purchase/);
  assert.match(await p.locator("#expenseAnnual").innerText(),/325\.00/);
  assert.match(await p.locator('[data-category="spend"]').innerText(),/325\.00/);
  // A backend-corrected grocery purchase and a synonymous source category
  // use the same existing group and selector, with the statement text intact.
  groceryCategorized=true;
  await p.locator("#expenseFilter").selectOption("");
  await p.locator("#expenseRefresh").click();
  const groceries=p.locator('.expense-category[data-detail-key="Groceries"]');
  await groceries.waitFor();
  assert.match(await groceries.locator(":scope > summary").innerText(),/Groceries.*35\.00/s);
  assert.equal(await p.locator('#expenseFilter option[value="Supermarkets and grocery stores"]').count(),0);
  await p.locator("#expenseFilter").selectOption("Groceries");
  assert.match(await p.locator("#expenseMatch").innerText(),/2 \/ 13/);
  await groceries.locator(":scope > summary").click();
  await groceries.locator(".expense-transaction").first().waitFor();
  assert.match(await groceries.innerText(),/WINDCAVE\*EXAMPLE SUPERMARKET/);
  assert.match(await groceries.innerText(),/Example Asian market/);
  assert.match(await p.locator("#expenseAnnual").innerText(),/360\.00/);
  assert.match(await p.locator('[data-category="spend"]').innerText(),/360\.00/);
  mergedCategorized=true;
  await p.locator("#expenseFilter").selectOption("");
  await p.locator("#expenseRefresh").click();
  const repairs=p.locator('.expense-category[data-detail-key="房屋维修"]');
  await repairs.waitFor();
  assert.match(await repairs.locator(":scope > summary").innerText(),/30\.00/);
  assert.equal(await p.locator('#expenseFilter option[value="Building and carpentry services"]').count(),0);
  await p.locator("#expenseFilter").selectOption("公共交通");
  const transit=p.locator('.expense-category[data-detail-key="公共交通"]');
  assert.match(await transit.locator(":scope > summary").innerText(),/20\.00/);
  await transit.locator(":scope > summary").click();
  await transit.locator(".expense-transaction").first().waitFor();
  assert.match(await transit.innerText(),/Synthetic train/);
  assert.match(await transit.innerText(),/Synthetic bus trip/);
  assert.match(await p.locator("#expenseAnnual").innerText(),/410\.00/);
  assert.match(await p.locator('[data-category="spend"]').innerText(),/410\.00/);

 }finally{await browser.close();await new Promise(r=>server.close(r));}
});


test("retained old expense shell initializes after new deployment, then opens latest no-store shell", {timeout:60000},async()=>{
 const work=await mkdtemp(resolve(tmpdir(),"wealth-static-")),releases=resolve(work,"releases");
 const version=JSON.parse(await readFile(resolve(root,"release.json"),"utf8")).version;
 const old=version==="aaaaaaaaaaaa"?"bbbbbbbbbbbb":"aaaaaaaaaaaa";
 const current=resolve(releases,version),previous=resolve(releases,old);
 let server,browser;
 try{
  await mkdir(releases,{recursive:true});
  await cp(root,current,{recursive:true});
  await mkdir(resolve(previous,"assets"),{recursive:true});
  await cp(resolve(current,"assets",version),resolve(previous,"assets",old),{recursive:true});
  const latestHTML=await readFile(resolve(current,"expenses.html"),"utf8");
  const cachedHTML=latestHTML.replaceAll(version,old).replace("全局币种","显示币种（旧版）");
  await writeFile(resolve(previous,"expenses.html"),cachedHTML);
  // Start the actual production static/API HTTP handler, not a duplicate of
  // its asset resolution logic in the test server. Only synthetic records.
  const source=`
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from expense_service import handler_for, normalized_expenses, project_transaction
class Report:
    def year(self,year,force=False):
        if force:
            account={"_id":"sample","balance":{"currency":"NZD"},"connection":{"name":"Westpac"},"attributes":["TRANSACTIONS"]}
            base={"_account":"sample","date":f"{year}-01-01T12:00:00+13:00","type":"PAYMENT",
                  "category":{"name":"Internet","groups":{"personal_finance":{"name":"Utilities"}}}}
            rows=[dict(base,_id="a",amount=-12,description="AB Plumbing WBC INTERNET BILL PAYMENT"),
                  dict(base,_id="b",amount=-28,description="WBC BILL PAYMENT",meta={"payee":"Example Plumbing Ltd"})]
            return dict(normalized_expenses([account],list(map(project_transaction,rows)),year),year=year)
        return {"year":year,"accounts":1,"transactionAccounts":1,"excludedTransfers":0,"firstDate":f"{year}-01-01","items":[{"date":f"{year}-01-01","category":"Mock food","merchant":"Mock","amount":40,"currency":"NZD"}],"cashFlows":[{"date":f"{year}-01-01","category":"spend","amount":-40,"currency":"NZD"}]}
server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(Report(),Path(sys.argv[2]),"https://private.example"))
print(server.server_port,flush=True)
server.serve_forever()
`;
  server=spawn("python3",["-u","-c",source,resolve("tools/wealth-calculator/akahu-service"),current],{stdio:["ignore","pipe","pipe"]});
  const port=await Promise.race([
   once(server.stdout,"data").then(([data])=>Number(String(data).trim())),
   once(server,"exit").then(()=>{throw Error("static fixture exited");})]);
  assert.ok(Number.isInteger(port)&&port>0);
  browser=await browserType.launch(launch);
  const c=await browser.newContext({...process.env.WEALTH_MOBILE==="1"?iphone:{},serviceWorkers:"block"});
  await c.route("https://**/*",route=>route.abort());
  await c.addInitScript(()=>{const original=window.fetch.bind(window);window.fetch=(input,options)=>String(input).startsWith("https://")?Promise.reject(new Error("offline FX fixture")):original(input,options);});
  const p=await c.newPage(),url="http://127.0.0.1:"+port+"/expenses.html";
  // Simulate an already cached older document just after the site symlink
  // changed. All its old dependency URLs go to the real new HTTP server.
  await p.route(url,route=>route.fulfill({contentType:"text/html",body:cachedHTML}),{times:1});
  await p.goto(url);
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await p.locator('meta[name="release"]').getAttribute("content"),old);
  assert.match(await p.locator("#expenseAnnual").innerText(),/NZD\s+40\.00/);
  assert.equal(await p.locator(".expense-kpis").evaluate(el=>getComputedStyle(el).display),"grid");
  assert.ok(await p.locator("#expenseYear option").count()>0);
  // Cold refresh must return the current shell with a complete graph.
  const fresh=await p.reload();
  assert.match(fresh.headers()["cache-control"],/no-store/);
  await p.locator("#expenseReport").waitFor({state:"visible"});
  assert.equal(await p.locator('meta[name="release"]').getAttribute("content"),version);
  assert.match(await p.locator(".expense-display").innerText(),/全局币种/);
  assert.match(await p.locator("#expenseAnnual").innerText(),/NZD\s+40\.00/);
  assert.equal(await p.locator(".expense-kpis").evaluate(el=>getComputedStyle(el).display),"grid");
  await p.locator("#expenseRefresh").click();
  await p.locator('#expenseFilter option[value="房屋维修"]').waitFor({state:"attached",timeout:5000});
  await p.locator("#expenseAll").click();
  await p.locator("#expenseFilter").selectOption("房屋维修");
  assert.equal(await p.locator('#expenseFilter option[value="住房固定开支"]').count(),0);
  const repair=p.locator('.expense-category[data-detail-key="房屋维修"]');
  assert.match(await repair.locator(":scope > summary").innerText(),/40\.00/);
  await repair.locator(":scope > summary").click();
  await repair.locator(".expense-transaction").first().waitFor();
  assert.equal(await repair.locator(".expense-transaction").count(),2);
  assert.match(await repair.innerText(),/AB Plumbing WBC INTERNET BILL PAYMENT/);
  assert.match(await p.locator("#expenseAnnual").innerText(),/NZD\s+40\.00/);
  assert.match(await p.locator('[data-category="spend"]').innerText(),/40\.00/);
 }finally{
  if(browser)await browser.close();
  if(server&&server.exitCode===null){server.kill();await once(server,"exit");}
  await rm(work,{recursive:true,force:true});
 }
});
