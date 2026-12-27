import {testParameters} from "./test-fixtures.mjs";
import {simple} from "./financial.mock.mjs";
import {automaticParameters} from "./site/parameters.mjs";
import {simulateRetirement,routeDefs as investmentRoutes} from "./site/model.mjs";
import {calculationReadiness as investmentReadiness} from "./site/parameters.mjs";
import {test} from "node:test";
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile,mkdtemp,cp,mkdir,appendFile,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {execFileSync} from "node:child_process";
import {resolve,extname,sep} from "node:path";
import {chromium,webkit,devices} from "playwright";
const browserType=process.env.WEALTH_BROWSER==="webkit"?webkit:chromium;
const {defaultBrowserType:ignoredBrowserType,...iphone}=devices["iPhone 13"];
const mobile=process.env.WEALTH_MOBILE==="1"?iphone:{};

const key="ai-time-management:wealth-calculator:parameters";
const root=resolve("dist/wealth-calculator");
const launchOptions={headless:true,...(browserType===chromium&&process.env.WEALTH_CHROMIUM_EXECUTABLE?{executablePath:process.env.WEALTH_CHROMIUM_EXECUTABLE,args:["--no-sandbox","--disable-dev-shm-usage"]}:{})};
const mime={".html":"text/html; charset=utf-8",".js":"text/javascript; charset=utf-8",".mjs":"text/javascript; charset=utf-8",".css":"text/css; charset=utf-8",".json":"application/json"};
const saved=page=>page.evaluate(k=>JSON.parse(localStorage.getItem(k)),key);
const waitSaved=(page,field,value)=>page.waitForFunction(([key,field,value])=>JSON.parse(localStorage.getItem(key))?.views?.[field]===value,[key,field,value]);
const dismissBoot=async page=>{assert.equal(await page.locator(".pip-startup,#pipReplay,#themeToggle").count(),0);};
const ready=async page=>{await page.locator("#startup").waitFor({state:"hidden"});await dismissBoot(page);};
const selectView=async(page,view)=>{
 await page.locator(`nav [data-view="${view}"]`).click();
 const panel=view==="compare"?"#parameters":view==="annual"?"#annual":view==="goal"?"#roadmap":"#actualExpenses";
 await page.locator(panel).waitFor({state:"visible"});
 assert.equal(await page.locator(`nav [data-view="${view}"]`).getAttribute("aria-current"),"page");
 for(const other of ["#parameters","#annual","#roadmap","#actualExpenses"].filter(v=>v!==panel))assert.equal(await page.locator(other).isVisible(),false);
};
async function slideTo(slider,year){
 await slider.press("Home");for(let i=0;i<year;i++)await slider.press("ArrowRight");
 assert.equal(await slider.inputValue(),String(year));
}
async function rememberChartNodes(page, container) {
 const nodes=await page.locator(container).locator("svg, polyline, .kpi").elementHandles();
 assert.ok(nodes.length>0,"Expected rendered chart nodes");
 return async()=>{
  for(const node of nodes){const result=await node.evaluate(element=>({connected:element.isConnected,tag:element.tagName,cls:element.getAttribute("class"),label:element.getAttribute("aria-label")}));assert.equal(result.connected,true,"Changing the year must preserve existing chart node: "+JSON.stringify(result));}
 };
}
async function checkLineColors(locator){
 const report=await locator.evaluate(svg=>{
  const plot=svg.parentElement,data=JSON.parse(plot.dataset.scrub),curves=[...svg.querySelectorAll("polyline")];
  const legend=plot.nextElementSibling??plot.parentElement.nextElementSibling;
  const keys=legend.querySelectorAll("i[data-line]");
  const labels=[...svg.querySelectorAll("text[font-weight]")].map(t=>t.textContent);
  const matches=curves.every((line,j)=>{
   const color=line.getAttribute("stroke");
   return keys[j].dataset.line===line.dataset.pattern
    && data.colors.every(row=>row[j]===color)
    && getComputedStyle(keys[j]).backgroundColor===getComputedStyle(line).stroke;
  });
  const solid=curves.filter(line=>!line.hasAttribute("stroke-dasharray"));
  return {matches,distinct:new Set(curves.map(line=>getComputedStyle(line).stroke)).size,
   labels:labels.join("/").split("/").sort(),patterns:new Set(curves.map(line=>line.getAttribute("stroke-dasharray"))).size,
   selected:solid.length===1&&curves.every(line=>line===solid[0]||Number(line.getAttribute("stroke-width"))<Number(solid[0].getAttribute("stroke-width")))};
 });
 assert.deepEqual(report,{matches:true,distinct:4,labels:["A","B","C","D"],patterns:4,selected:true});
}

const upload=async(page,value)=>{
 await selectView(page,"compare");
 const file=page.locator("#load");
 await file.setInputFiles({name:"settings.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(value))});
 // File.text is asynchronous, particularly in mobile WebKit. The real handler
 // clears the input after import/validation; wait for it before reading state.
 await page.waitForFunction(()=>document.querySelector("#load").files.length===0);
};
const offlineFx=()=>{const original=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("synthetic FX fixture")):original(url,...args);};
async function fixture(fn,{mobileContext=mobile}={}){
 const server=createServer(async(req,res)=>{
  try{const url=new URL(req.url,"http://localhost"),path=resolve(root,"."+(url.pathname==="/" ? "/index.html":url.pathname));
   if(!path.startsWith(root+sep))throw Error("path");
   const body=await readFile(path);res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"}).end(body);
  }catch{res.writeHead(404).end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 const browser=await browserType.launch(launchOptions);
 try{
  const context=await browser.newContext({...mobileContext,acceptDownloads:true});await context.addInitScript(offlineFx);
  const page=await context.newPage(),errors=[];page.on("pageerror",e=>errors.push(e.message));
  const base="http://127.0.0.1:"+server.address().port+"/";
  await page.goto(base);await ready(page);
  await fn({page,context,base,server,errors});assert.deepEqual(errors,[]);
 }finally{await browser.close();if(server.listening){server.closeAllConnections();await new Promise(r=>server.close(r));}}
}
async function openField(page,field){
 const input=page.locator(`[data-key="${field}"]`);const group=input.locator("xpath=ancestor::details[1]");
 if(!await group.evaluate(el=>el.open))await group.locator("summary").first().click();
 return input;
}

test("automatic assumptions and unified financial-freedom details survive editing, legacy import, navigation and reload",{timeout:120000},async()=>fixture(async({page})=>{
 assert.deepEqual(await page.locator("nav.page-tabs a").allTextContents(),["目标","财务自由","现金流","参数修改"]);
 assert.equal(await page.locator("#annual").isVisible(),false);assert.equal(await page.locator("#roadmap").isVisible(),true);assert.equal(await page.locator("nav [data-view=goal]").getAttribute("aria-current"),"page");
 assert.equal(await page.locator("html").getAttribute("data-theme"),"wuxia");
 assert.equal(await page.locator(".ios-status-edge").getAttribute("aria-hidden"),"true");
 assert.equal(await page.locator("#taxComparison svg").count(),0);
 const legacy={...testParameters,start:2025,years:6,fiWorkYears:2,fiYears:4,aptPrice:1,officialTax:0,investmentTax:0,auCitizenshipMonths:1200};
 for(const k of ["aptOC","aptHolding","auContribTax","hospitalCover","auCap"])delete legacy[k];
 await upload(page,legacy);
 const state=await saved(page);for(const [k,v] of Object.entries(automaticParameters))assert.equal(state.parameters[k],v);
 assert.equal(state.parameters.start,2025);
 assert.equal(await page.locator('[data-key="start"]').inputValue(),"2025");
 await selectView(page,"annual");await page.locator("#assetVisuals svg").first().waitFor();
 assert.equal(await page.locator("#kpis .kpi").count(),4);assert.equal(await page.locator(".roadmap-point").count(),7);
 assert.equal(await page.locator("#snapshotYear").inputValue(),"6");
 const testState=investmentReadiness((await saved(page)).parameters,{retirement:true}).parameters;
 const totals=investmentRoutes.map((_,i)=>simulateRetirement({...testState,fiRoute:i}).fullAnnual.at(-1).total);
 for(let i=0;i<4;i++)assert.ok(Math.abs(Number((await page.locator("#kpis .kpi strong").nth(i).innerText()).replaceAll(",",""))-totals[i]/10000)<=.051);
 const taxChart=page.locator('[aria-label="税务负担对比"]');
 const taxTrend=taxChart.locator('svg[aria-label="累计投资税走势"]');
 await taxTrend.scrollIntoViewIfNeeded();
 await checkLineColors(page.locator("#summaryChart svg"));await checkLineColors(taxTrend);
  // The same plot readout is available by keyboard, mouse and a moving touch pointer.
  await taxTrend.press("Home");
  assert.match(await taxTrend.getAttribute("aria-valuetext"),/0年.*A.*B.*C.*D/);
  await taxTrend.press("ArrowRight");
  assert.match(await taxTrend.getAttribute("aria-valuetext"),/1年/);
  const tooltip=taxTrend.locator("..").locator(".plot-scrub-tip");
  assert.equal(await tooltip.isVisible(),true);
  await taxTrend.press("Escape");
  assert.equal(await tooltip.isVisible(),false);
  await taxTrend.evaluate(svg=>{
   const bounds=svg.getBoundingClientRect(),send=(name,f)=>svg.dispatchEvent(new PointerEvent(name,{
    bubbles:true,pointerType:"touch",pointerId:4,clientX:bounds.left+bounds.width*f,clientY:bounds.top+bounds.height/2
   }));
   send("pointerdown",.15);send("pointermove",.99);send("pointerup",.99);
  });
  assert.match(await taxTrend.getAttribute("aria-valuetext"),/6年.*A.*B.*C.*D/);
  assert.equal(await taxTrend.locator(".plot-scrub-marker").getAttribute("visibility"),"visible");
  assert.equal(await tooltip.getAttribute("data-side"),"left");
  // The revised readout is a translucent, color-keyed panel, not a wall of
  // repeated units painted over the graph. All four values remain exact.
  const tipData=await tooltip.evaluate(el=>{
   const rect=el.getBoundingClientRect(),values=[...el.querySelectorAll(".plot-tip-row b")].map(n=>n.textContent);
   const expected=JSON.parse(el.parentElement.dataset.scrub).points.at(-1)[2].map(([,n])=>new Intl.NumberFormat("en-NZ",{minimumFractionDigits:1,maximumFractionDigits:1}).format(n));
   return {values,expected,inside:rect.left>=0&&rect.right<=innerWidth+1&&rect.top>=0&&rect.bottom<=innerHeight+1,
    colors:el.querySelectorAll(".plot-tip-name i").length,units:el.querySelectorAll("small").length};
  });
  assert.deepEqual(tipData.values,tipData.expected);
  assert.equal(tipData.inside,true);assert.equal(tipData.colors,4);assert.equal(tipData.units,1);
  // WebKit may emit the previous keyboard/viewport scroll after a touch
  // selection. Scrolling while the chart remains visible must not erase it.
  await taxTrend.evaluate(()=>{window.dispatchEvent(new Event("scroll"));window.dispatchEvent(new Event("resize"));});
  assert.equal(await tooltip.isVisible(),true);
  assert.equal(await taxTrend.locator(".plot-scrub-dots circle").count(),4);
  assert.equal(await taxTrend.locator(".plot-scrub-dots").getAttribute("visibility"),"visible");
  const tap = locator => locator.evaluate(el=>el.dispatchEvent(new PointerEvent("pointerdown",{bubbles:true,pointerType:"touch",pointerId:5})));
  await tap(taxChart.getByRole("heading",{name:/税费对比/}));
  assert.equal(await tooltip.isVisible(),false);
  assert.equal(await taxTrend.locator(".plot-scrub-marker").getAttribute("visibility"),"hidden");
  assert.equal(await taxTrend.locator(".plot-scrub-dots").getAttribute("visibility"),"hidden");
  await taxTrend.press("Home");
  assert.equal(await tooltip.isVisible(),true);
  const breakdown=taxChart.getByRole("slider",{name:"各路径累计税费"});
  await breakdown.press("End");
  assert.equal(await tooltip.isVisible(),false);
  assert.match(await breakdown.getAttribute("aria-valuetext"),/^D.*股票投资税/);
  const breakdownTip=breakdown.locator("..").locator(".plot-scrub-tip");
  assert.equal(await breakdownTip.locator(".plot-tip-row").count(),7);
  assert.equal(await breakdownTip.locator(".plot-tip-name i").count(),7);
  await breakdown.scrollIntoViewIfNeeded();
  await breakdown.press("End");
  await breakdownTip.waitFor({state:"visible"});
  assert.equal(await breakdownTip.evaluate(el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeight+1;}),true);
  if(process.env.WEALTH_AUDIT_SCREENSHOTS)await page.screenshot({path:process.env.WEALTH_AUDIT_SCREENSHOTS+"/tax-chart-touch.png"});
  await breakdown.press("Escape");

  const ring=page.locator("#assetVisuals").getByRole("slider",{name:"正资产配置比例"});
  await ring.press("Home");
  assert.match(await ring.getAttribute("aria-valuetext"),/金额.*占比/);
  const ringTip=ring.locator("..").locator(".plot-scrub-tip");
  assert.equal(await ringTip.locator(".plot-tip-name i").count(),1);
  // Exercise every currently visible chart type with a real pointer/touch,
  // including the narrow KPI sparkline and D3 stacked area.
  for(const chart of [page.locator("#summaryChart svg"),page.locator("#kpis .sparkline").first(),page.locator("#assetVisuals").getByRole("slider",{name:"年度正资产构成"}),ring]){
    await chart.scrollIntoViewIfNeeded();
    if(process.env.WEALTH_MOBILE==="1")await chart.tap();else await chart.click();
    const readout=chart.locator("..").locator(".plot-scrub-tip");
    await readout.waitFor({state:"visible"});
    const plotted=await chart.locator("..").evaluate(el=>{
      const selected=Number(el.querySelector("svg").getAttribute("aria-valuenow"));
      return JSON.parse(el.dataset.scrub).points[selected][2].map(([,value])=>typeof value==="number"?new Intl.NumberFormat("en-NZ",{minimumFractionDigits:1,maximumFractionDigits:1}).format(value):value);
    });
    assert.deepEqual(await readout.locator(".plot-tip-row b").allTextContents(),plotted);
    assert.equal(await chart.evaluate(el=>getComputedStyle(el).outlineStyle),"none","Pointer selection has no intrusive keyboard focus ring");
    if(await chart.locator("[data-snapshot-marker]").count())assert.equal(await chart.locator("[data-snapshot-marker]").first().evaluate(el=>getComputedStyle(el).visibility),"hidden","Only the active scrub cursor is visible");
    assert.equal(await readout.evaluate(el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeight+1;}),true);
    await chart.press("Escape");assert.equal(await readout.isVisible(),false);
    if(await chart.locator("[data-snapshot-marker]").count())assert.equal(await chart.locator("[data-snapshot-marker]").first().evaluate(el=>getComputedStyle(el).visibility),"visible","Snapshot indicator returns after dismissal");
  }


 const chart=page.locator("#summaryChart svg");assert.equal(await chart.count(),1);
 const preserve=await rememberChartNodes(page,"#summaryChart,#kpis,#taxComparison");
 await slideTo(page.locator("#snapshotYear"),2);await preserve();assert.match(await page.locator("#horizon").innerText(),/2027/);
 await page.locator("#detailRoute").selectOption("0");assert.equal((await saved(page)).parameters.fiRoute,0);
 assert.equal(await page.locator("#kpis .kpi[data-selected-route] .route-code").innerText(),"A");
 // Responsive chart/card layout, keyboard hover and the live display currency.
 await page.setViewportSize({width:320,height:730});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
 await selectDisplayCurrency(page,"AUD");assert.match(await page.locator("#summaryUnit").innerText(),/AUD/);
 const plot=page.locator('#assetVisuals [role="slider"]').first();await plot.press("Home");assert.ok(await plot.getAttribute("aria-valuetext"));await plot.press("Escape");
 const download=page.waitForEvent("download");await page.locator("#exportCsv").click();assert.match((await download).suggestedFilename(),/wealth_monthly_AUD_nominal.csv/);
 await selectView(page,"compare");
 for(const key of Object.keys(automaticParameters))assert.equal(await page.locator(`[data-key="${key}"]`).count(),0,key);
 const loan=await openField(page,"loan");const pay=await openField(page,"pay");
 await loan.fill("0");assert.equal(await pay.isVisible(),false);
 await loan.fill(String(testParameters.loan));assert.equal(await pay.inputValue(),String(testParameters.pay));
 const superYield=await openField(page,"superDividendYield");
 await superYield.fill("0");assert.equal((await saved(page)).parameters.superDividendYield,0);
 await superYield.fill("31");assert.equal(await superYield.getAttribute("aria-invalid"),"true");
 assert.equal((await saved(page)).parameters.superDividendYield,0);
 await superYield.fill("");assert.equal((await saved(page)).parameters.superDividendYield,null);
 const bonus=await openField(page,"bonus");await bonus.fill("300");assert.equal((await saved(page)).parameters.nzBonusBasis,100);
 const start=await openField(page,"start");await start.fill("2024");
 await selectView(page,"goal");assert.equal(await page.locator(".roadmap-point").first().getAttribute("data-year"),"2024");
 await page.reload();await ready(page);assert.equal((await saved(page)).parameters.start,2024);
}));

test("staged UI: cross-tab state, complete JSON export/import, personal defaults and invalid import",{timeout:120000},async()=>fixture(async({page,context,base})=>{
 await upload(page,{...testParameters,fiWorkYears:2,fiYears:3});
 await page.locator("#makeBaseline").click();
 await selectView(page,"annual");await selectDisplayCurrency(page,"RMB");await page.locator("#real").check();await slideTo(page.locator("#snapshotYear"),1);
 const before=await saved(page);
 await selectView(page,"compare");const download=page.waitForEvent("download");await page.locator("#saveParameters").click();const d=await download;
 const backup=JSON.parse(await readFile(await d.path(),"utf8"));assert.equal(backup.parameters.start,before.parameters.start);assert.deepEqual(backup.views,before.views);
 const stock=await openField(page,"stock");await stock.fill("12345");
 await page.locator("#reset").click();assert.equal((await saved(page)).parameters.stock,before.parameters.stock);
 await upload(page,backup);assert.deepEqual((await saved(page)).parameters,before.parameters);
 const other=await context.newPage();await other.goto(base+"retirement.html");await ready(other);
 assert.deepEqual(await other.locator("nav.page-tabs a").allTextContents(),["目标","财务自由","现金流","参数修改"]);
 await other.locator("#currency").selectOption("USD");
 await page.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.views?.currency==="USD",key);
 await selectView(page,"annual");assert.equal(await page.locator("#currency").inputValue(),"USD");
 await other.close();await selectView(page,"compare");
 const principal=await openField(page,"stock");const initial=await principal.inputValue();
 await page.locator("#baseCurrency").selectOption("AUD");
 assert.equal(await principal.inputValue(),initial,"base currency locks input digits");
 await page.locator("#baseCurrency").selectOption("NZD");
 assert.equal(await principal.inputValue(),initial);
 await upload(page,backup);await selectDisplayCurrency(page,"USD");await selectView(page,"compare");
 await page.locator("#load").setInputFiles({name:"invalid.json",mimeType:"application/json",buffer:Buffer.from('{"kind":"wealth-calculator-backup","version":999}')});
 await page.locator("#inputStatus").filter({hasText:"导入失败"}).waitFor();
 assert.deepEqual((await saved(page)).parameters,before.parameters);
 await page.reload();await ready(page);assert.equal(await page.locator("#parameters").isVisible(),true);
 assert.equal((await saved(page)).views.currency,"USD");
}));

test("offline: first online visit caches the unified FI page and parameter editing; legacy URLs work without the origin",{timeout:120000},async()=>fixture(async({page,context,base,server})=>{
 await upload(page,{...testParameters,fiWorkYears:2,fiYears:3});
 await selectView(page,"annual");await selectDisplayCurrency(page,"USD");
 await page.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:25000});
 const state=await saved(page);const first=await page.locator("#kpis .kpi strong").first().innerText();
 // WebKit's offline flag cannot simulate document navigation: physically stop origin.
 server.closeAllConnections();await new Promise(r=>server.close(r));
 if(browserType===chromium)await context.setOffline(true);
 await page.reload();await ready(page);
 assert.equal(await page.locator("#kpis .kpi strong").first().innerText(),first);
 assert.equal(await page.locator("#currency").inputValue(),"USD");
 await selectView(page,"compare");const f=await openField(page,"start");await f.fill("2025");
 await selectView(page,"goal");assert.equal(await page.locator(".roadmap-point").first().getAttribute("data-year"),"2025");
 await page.goBack();await page.locator("#parameters").waitFor();await page.goForward();await page.locator("#roadmap").waitFor();
 const reopened=await context.newPage();await reopened.goto(base+"retirement.html");await ready(reopened);
 assert.equal(await reopened.locator("#currency").inputValue(),"USD");
 assert.equal((await saved(reopened)).parameters.start,2025);assert.equal((await saved(reopened)).parameters.stock,state.parameters.stock);
 await selectView(reopened,"compare");
 const now=new Intl.DateTimeFormat("en",{year:"numeric",timeZone:"Pacific/Auckland"}).format(new Date());
 await (await openField(reopened,"start")).fill(now);
 await selectView(reopened,"goal");
 await reopened.locator("#targetPlan").filter({hasText:/\d/}).waitFor({timeout:8000});
 assert.equal(await reopened.locator("#targetActual").innerText(),"—");
 assert.match(await reopened.locator("#targetGap").innerText(),/待核对|无需定投/);
 assert.equal(await reopened.locator("#targetUnit").innerText(),"USD");
 await reopened.close();
}));

test("automatic update popup defers safely and upgrades after approval without controllerchange", {timeout:120000},async()=>{
 const temp=await mkdtemp(resolve(tmpdir(),"wealth-update-"));
 const project=resolve(temp,"project"),oldRoot=resolve(temp,"old");
 let served=oldRoot,browser;
 const server=createServer(async(req,res)=>{
  try{
   const url=new URL(req.url,"http://localhost");
   const path=resolve(served,"."+(url.pathname==="/"?"/index.html":url.pathname));
   if(!path.startsWith(served+sep)){res.writeHead(403);res.end();return;}
   const body=await readFile(path);
    res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"});res.end(body);
  }catch{res.writeHead(404);res.end();}
 });
 try{
  await mkdir(resolve(project,"scripts"),{recursive:true});
  await cp(resolve("tools/wealth-calculator/site"),resolve(project,"site"),{recursive:true});
  await cp(resolve("tools/wealth-calculator/scripts/stage.py"),resolve(project,"scripts/stage.py"));
  await appendFile(resolve(project,"site/styles.css"),"\n/* synthetic previous release */\n");
  execFileSync(process.env.WEALTH_PYTHON||"python3",[resolve(project,"scripts/stage.py"),oldRoot]);
  const old=JSON.parse(await readFile(resolve(oldRoot,"release.json"),"utf8")).version;
  const next=JSON.parse(await readFile(resolve(root,"release.json"),"utf8")).version;
  assert.notEqual(old,next);
  await new Promise(r=>server.listen(0,"127.0.0.1",r));
  browser=await browserType.launch(launchOptions);
  const context=await browser.newContext({...mobile});
  // Suppress controllerchange delivery to the application, not the actual worker.
  // This reproduces a delayed event in a home-screen Web App.
  await context.addInitScript(()=>{
    const original=window.fetch;
    window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(new Error("FX fixture")):original(url,...args);
    if(navigator.serviceWorker){
      const add=navigator.serviceWorker.addEventListener.bind(navigator.serviceWorker);
      navigator.serviceWorker.addEventListener=(type,...args)=>{if(type!=="controllerchange")return add(type,...args);};
    }
  });
  const page=await context.newPage(),errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.goto("http://127.0.0.1:"+server.address().port+"/");await ready(page);
  await page.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:25000});
  await upload(page,testParameters);
  await selectDisplayCurrency(page,"USD");
  const before=await saved(page);
  assert.equal(await page.locator('meta[name="release"]').getAttribute("content"),old);
  const approvalPage=await context.newPage();
  approvalPage.on("pageerror",e=>errors.push(e.message));
  await approvalPage.goto("http://127.0.0.1:"+server.address().port+"/");await ready(approvalPage);
  assert.equal(await approvalPage.locator('meta[name="release"]').getAttribute("content"),old);
  await approvalPage.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:25000});
  await page.bringToFront();
  served=root;
  assert.equal(await page.locator("#checkUpdate,#releaseStatus").count(),0);
  await page.evaluate(()=>window.dispatchEvent(new Event("online")));
  await page.locator("#updatePopup").waitFor({state:"visible"});
  assert.match(await page.locator("#updatePopup").innerText(),/有新版本可用/);
  assert.ok(!(await page.locator("#updatePopup").innerText()).includes(old));
  assert.ok(!(await page.locator("#updatePopup").innerText()).includes(next));
  await page.locator("#updateLater").click();
  assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem("wealth-calculator:pending-release:/"))?.version),next);
  assert.equal(await page.locator("#updatePopup").isVisible(),false);
  assert.equal(await page.locator('meta[name="release"]').getAttribute("content"),old);
  assert.ok((await page.evaluate(()=>navigator.serviceWorker.controller.scriptURL)).includes(old));
  // Deferring must not install a worker or discard the current cache. It also
  // suppresses the same prompt across internal pages in this session.
  await selectView(page,"annual");await page.locator("#assetVisuals svg").first().waitFor();
  await page.evaluate(()=>window.dispatchEvent(new Event("online")));
  await page.waitForFunction(()=>!!document.querySelector("#updatePopup"));
  assert.equal(await page.locator("#updatePopup").isVisible(),false);
  assert.equal(await page.locator('meta[name="release"]').getAttribute("content"),old);
  await page.locator('nav a[href="#fi"]').click();await ready(page);
  // Closing/reopening may load the new network document directly.
  // An old document must offer the deferred update again; a current one must not.
  await page.close();
  const reopened=await context.newPage();reopened.on("pageerror",e=>errors.push(e.message));
  await reopened.goto("http://127.0.0.1:"+server.address().port+"/");await ready(reopened);
  await reopened.bringToFront();
  const reopenedVersion=await reopened.locator('meta[name="release"]').getAttribute("content");
  assert.ok([old,next].includes(reopenedVersion),"Unexpected release "+reopenedVersion);
  if(reopenedVersion===old){
    await reopened.locator("#updatePopup").waitFor({state:"visible",timeout:30000});
  }else{
    await reopened.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:25000});
    assert.equal(await reopened.locator("#updatePopup").isVisible(),false);
  }
  assert.deepEqual(await saved(reopened),before);
  // Always test a real update click on the independent, still-open OLD page.
  // This does not depend on whether cold navigation used cache or network.
  const nextPage=approvalPage;
  await nextPage.bringToFront();
  assert.equal(await nextPage.locator('meta[name="release"]').getAttribute("content"),old);
  await nextPage.evaluate(()=>window.dispatchEvent(new Event("online")));
  await nextPage.locator("#updatePopup").waitFor({state:"visible",timeout:30000});
  await nextPage.locator("#updateNow").click();
  await nextPage.waitForFunction(v=>document.querySelector('meta[name="release"]')?.content===v,next,{timeout:35000});
  await ready(nextPage);
  await nextPage.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:25000});
  assert.equal(await nextPage.locator("#currency").inputValue(),"USD");
  assert.deepEqual(await saved(nextPage),before);
  assert.equal(await nextPage.locator(".pip-startup").count(),0);
  assert.equal(await nextPage.locator("#updatePopup").isVisible(),false);
  await reopened.close();
  assert.equal(await nextPage.locator("#inputCurrency").count(),0);
  assert.equal(await nextPage.locator("#parameters #baseCurrency").count(),1);
  assert.equal(await nextPage.locator(".controls #baseCurrency").count(),0);
  assert.equal(await nextPage.locator("#currency").count(),1);
  await selectView(nextPage,"annual");assert.equal(await nextPage.locator("#currency").count(),1);assert.equal(await nextPage.locator("#baseCurrency").isVisible(),false);
  await selectView(nextPage,"goal");await nextPage.locator("#roadmapList .roadmap-point").first().waitFor();
  assert.equal(await nextPage.locator("#currency").count(),1);
  assert.equal(await nextPage.locator("#baseCurrency").isVisible(),false);
  assert.deepEqual(errors,[]);
 }finally{
  await browser?.close();
  if(server.listening){server.closeAllConnections();await new Promise(r=>server.close(r));}
  await rm(temp,{recursive:true,force:true});
 }
});

// Display settings are only actionable on result tabs, not parameter editing.
async function selectDisplayCurrency(page,currency){
  const hidden=!(await page.locator("#currency").isVisible());
  if(hidden){
    assert.equal(await page.locator("#parameters").isVisible(),true);
    assert.equal(await page.locator(".fx-panel").isVisible(),false);
    assert.equal(await page.locator("#real").isVisible(),false);
    await selectView(page,"annual");
  }
  await page.locator("#currency").selectOption(currency);
  if(hidden)await selectView(page,"compare");
}
async function setRealDisplay(page){
  const hidden=!(await page.locator("#real").isVisible());
  if(hidden)await selectView(page,"annual");
  await page.locator("#real").check();
  if(hidden)await selectView(page,"compare");
}

test("signed NZ house growth can be typed, rejects invalid drafts, and survives reload", {timeout:120000}, async()=>{
 const server=createServer(async(req,res)=>{
  try {
   const url=new URL(req.url,"http://localhost"),path=resolve(root,"."+(url.pathname==="/"?"/index.html":url.pathname));
   if(!path.startsWith(root+sep)){res.writeHead(403).end();return;}
   const body=await readFile(path);
   res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"}).end(body);
  }catch{res.writeHead(404).end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser;
 try {
  browser=await browserType.launch(launchOptions);
  const context=await browser.newContext({...mobile});
  await context.addInitScript(()=>{const original=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("FX offline regression")):original(url,...args);});
  const page=await context.newPage();
  await page.goto("http://127.0.0.1:"+server.address().port+"/");await ready(page);
  await upload(page,{...testParameters,years:2,fiWorkYears:2,fiYears:2});
  await page.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.parameters?.years===2,key);
  const field=page.locator('[data-key="housegrowth"]');
  await field.locator("xpath=ancestor::details[1]/summary").click();
  assert.equal(await field.getAttribute("inputmode"),"text");
  await field.fill("-");
  assert.equal(await field.getAttribute("aria-invalid"),"true");
  assert.equal((await saved(page)).parameters.housegrowth,testParameters.housegrowth);
  await field.pressSequentially("5.5");
  assert.equal(await field.inputValue(),"-5.5");
  assert.equal((await saved(page)).parameters.housegrowth,-5.5);
  assert.equal(await field.getAttribute("aria-invalid"),null);
  await field.fill("-31");
  assert.equal(await field.getAttribute("aria-invalid"),"true");
  assert.equal((await saved(page)).parameters.housegrowth,-5.5);
  await field.fill("-5.5");
  await selectView(page,"annual");
  await selectDisplayCurrency(page,"NZD");
  if(await page.locator("#real").isChecked())await page.locator("#real").uncheck();
  await page.locator("#detailRoute").selectOption("0");
  await slideTo(page.locator("#snapshotYear"),1);
  const house=page.locator("#assetVisuals .allocation .analytics-legend span").filter({hasText:"当地房产"}).locator("b");
  assert.equal(Number((await house.textContent()).split(" · ")[0].replaceAll(",","")),Math.round(testParameters.home*.945/1000)/10);
  await selectView(page,"compare");
  await page.reload();await ready(page);
  assert.equal(await field.inputValue(),"-5.5");
  assert.equal((await saved(page)).parameters.housegrowth,-5.5);
 }finally{
  await browser?.close();
  await new Promise(r=>server.close(r));
 }
});



test("editable CPI and streamlined retirement controls",{timeout:90000},async()=>fixture(async({page})=>{
 await upload(page,{...simple,start:2025,home:100000,stock:10000,housegrowth:0,fiRoute:0,move:8,sellNZ:4,sellAU:8,fiWorkYears:1,fiYears:3,fiLife:500,inflation:null});
 const input=await openField(page,"inflation");assert.equal(await input.getAttribute("placeholder"),"2");
 await input.fill("5");await input.blur();assert.equal((await saved(page)).parameters.inflation,5);
 await selectView(page,"annual");await page.locator("#real").check();assert.match(await page.locator("#inflationLabel").textContent(),/5%/);
 const model=investmentReadiness((await saved(page)).parameters,{retirement:true}).parameters;
 const expected=simulateRetirement(model).fullAnnual.at(-1).total/10000/1.05**4;
 assert.ok(Math.abs(Number((await page.locator("#kpis .kpi strong").first().innerText()).replaceAll(",",""))-expected)<=.051);
 const before=await page.locator("#kpis .kpi strong").first().innerText();
 assert.match(await page.locator("#fiPeriod").innerText(),/2027 年1月辞职/);
 await selectView(page,"compare");const life=await openField(page,"fiLife");await life.fill("600");
 await selectView(page,"annual");assert.notEqual(await page.locator("#kpis .kpi strong").first().innerText(),before);
 assert.equal(await page.locator("#fiVisuals,#fiCards,#decision-analysis").count(),0);
 await page.reload();await ready(page);await selectView(page,"compare");
 assert.equal(await (await openField(page,"fiLife")).inputValue(),"600");
}));

test("device diagnostics retain fixed error counters across refresh without storing raw errors",{timeout:90000},async()=>fixture(async({page})=>{
 const name='wealth-diagnostics-v1';
 await page.waitForFunction(()=>typeof window.wealthDiagnostic==='function');
 await page.evaluate(name=>{
   localStorage.removeItem(name);
   window.dispatchEvent(new ErrorEvent('error',{message:'SYNTHETIC_PRIVATE'}));
   window.dispatchEvent(new Event('unhandledrejection'));
   const img=document.createElement('img');document.body.append(img);img.dispatchEvent(new Event('error'));img.remove();
   window.wealthDiagnostic('SYNTHETIC_PRIVATE');
 },name);
 const check=async()=>{const raw=await page.evaluate(n=>localStorage.getItem(n),name);assert.ok(raw&&!raw.includes('SYNTHETIC_PRIVATE'));const events=Object.values(JSON.parse(raw)).flatMap(day=>Object.entries(day));for(const code of ['error','rejection','resource'])assert.ok(events.some(([k,v])=>k===code&&v.count>=1));};
 await check();await page.reload();await ready(page);await check();
}));
