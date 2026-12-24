import {testParameters} from "./test-fixtures.mjs";
import {simple} from "./financial.mock.mjs";
import {automaticParameters} from "./site/parameters.mjs";
import {simulate as investmentSimulation,routeDefs as investmentRoutes} from "./site/model.mjs";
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
async function dismissBoot(page){
 const panel=page.locator(".pip-startup");await panel.waitFor({state:"attached"});
 if(await panel.isVisible())await panel.locator(".pip-skip").click();
}
const ready=async page=>{await page.locator("#startup").waitFor({state:"hidden"});await dismissBoot(page);};
const selectView=async(page,view)=>{if(view==="sensitivity"||view==="cash"){assert.equal(await page.locator(`nav [data-view="${view}"]`).count(),0);await page.evaluate(v=>{location.hash=v==="cash"?"model-cash":v;},view);}else await page.locator(`nav [data-view="${view}"]`).click();const panel=view==="compare"?"#parameters":"#"+view;await page.locator(panel).waitFor({state:"visible"});if(view!=="sensitivity"&&view!=="cash")assert.equal(await page.locator(`nav [data-view="${view}"]`).getAttribute("aria-current"),"page");for(const other of ["compare","cash","annual","sensitivity"].filter(v=>v!==view))assert.equal(await page.locator(other==="compare"?"#parameters":"#"+other).isVisible(),false);};
async function slideTo(slider, year) {
 const current=Number(await slider.inputValue());
 const key=year>current?"ArrowRight":"ArrowLeft";
 for(let step=0;step<Math.abs(year-current);step++)await slider.press(key);
 assert.equal(await slider.inputValue(),String(year));
}
async function rememberChartNodes(page, container) {
 const nodes=await page.locator(container).locator("svg, polyline, .kpi").elementHandles();
 assert.ok(nodes.length>0,"Expected rendered chart nodes");
 return async()=>{
  for(const node of nodes)assert.equal(await node.evaluate(element=>element.isConnected),true,"Changing the year must preserve existing charts");
 };
}
async function checkHeatmapContrast(page) {
 const themes=new Set();
 for(let cycle=0;cycle<2;cycle++){
  await page.locator("#themeToggle").click();
  const theme=await page.locator("html").getAttribute("data-theme");
  themes.add(theme);
  const minimum=await page.locator("#sensitivityResults .heat-cell").evaluateAll(cells=>{
   // Read the final foreground and background, including color-mix and striped rows.
   const ctx=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
   function luminance(color){
    ctx.fillStyle=color;
    ctx.fillRect(0,0,1,1);
    const [r,g,b]=ctx.getImageData(0,0,1,1).data;
    const linear=c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4;
    return .2126*linear(r/255)+.7152*linear(g/255)+.0722*linear(b/255);
   }
   return Math.min(...cells.map(cell=>{
    const style=getComputedStyle(cell);
    const ratio=(luminance(style.color)+.05)/(luminance(style.backgroundColor)+.05);
    return Math.max(ratio,1/ratio);
   }));
  });
  assert.ok(Number.isFinite(minimum)&&minimum>=4.5,`${theme} heatmap text contrast is ${minimum}:1`);
 }
 assert.deepEqual([...themes].sort(),["dark","wuxia"]);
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

const cashPoints=(page,index=0)=>page.locator("#cashVisuals [data-scrub]").nth(index).evaluate(el=>JSON.parse(el.dataset.scrub).points);
async function verifyCashYear(page){
 const state=await saved(page),p=investmentReadiness(state.parameters).parameters,views=state.views;
 const rows=views.cashYear?investmentSimulation(p,investmentRoutes[views.detailRoute]).months.slice((views.cashYear-1)*12,views.cashYear*12):[];
 const total=fn=>rows.reduce((n,m)=>n+fn(m)*({NZD:1,AUD:1/p.fx,RMB:p.rmbfx,USD:p.usdfx})[views.currency]/(views.real?(1+(p.inflation??2)/100)**m.year:1),0);
 const annual=Object.fromEntries((await cashPoints(page)).map(([,name,entries])=>[name,entries[0][1]]));
 const monthly=Object.fromEntries((await cashPoints(page,1)).map(([,name,entries])=>[name,entries[0][1]]));
 const close=(a,b,label)=>assert.ok(Math.abs(a-b)<1e-7*Math.max(1,Math.abs(b)),label+" "+a+" vs "+b);
 for(const [name,value] of [["税前工资（含奖金）",total(m=>m.gross)],["父母资助",total(m=>m.gift)],["IBKR 定投",total(m=>Math.max(0,m.dca))],["KiwiSaver 供款",total(m=>m.kiwiIn)],["AU Super 税后供款（NCC）",total(m=>m.ncc??0)]]){
  close(annual[name],value,name);
 }
 for(const [name,value] of Object.entries(annual))close(monthly[name],value/12,name+" monthly");
 const net=total(m=>m.dca+m.kiwiIn-m.kiwiPension+m.auIn-m.superPension);
 for(const [index,factor] of [[0,1],[1,12]]){
  const vals=await page.locator("#cashVisuals .cash-summary").nth(index).locator("strong").allTextContents();
  const [income,expense,difference,investment]=vals.map(v=>Number(v.replaceAll(",","")));
  assert.ok(Math.abs(investment-net/factor)<=.0500001);
  assert.ok(Math.abs(income-expense-difference)<=.150001);
 }
 return annual;
}
const upload=async(page,value)=>{await selectView(page,"compare");await page.locator("#load").setInputFiles({name:"settings.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(value))});};

test("automatic assumptions and visible cash flow/details survive editing, legacy import, navigation and reload",{timeout:120000},async()=>{
 const server=createServer(async(req,res)=>{
  try{
   const url=new URL(req.url,"http://localhost"),path=resolve(root,"."+(url.pathname==="/"?"/index.html":url.pathname));
   if(!path.startsWith(root+sep)){res.writeHead(403).end();return;}
   const body=await readFile(path);
   res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"});res.end(body);
  }catch{res.writeHead(404).end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser;
 try{
  browser=await browserType.launch(launchOptions);
  const context=await browser.newContext({...mobile,acceptDownloads:true});
  await context.addInitScript(()=>{const fetchOriginal=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("FX offline regression")):fetchOriginal(url,...args);});
  const page=await context.newPage(),errors=[];page.on("pageerror",e=>errors.push(e.message));
  const base="http://127.0.0.1:"+server.address().port+"/";
  await page.goto(base);await ready(page);
  const edge=page.locator(".ios-status-edge");
  assert.equal(await edge.count(),1);assert.equal(await edge.getAttribute("aria-hidden"),"true");
  assert.equal(await edge.isVisible(),false);
  const restoring=await page.evaluate(()=>{
   function search(rules){for(const r of rules){if(r.selectorText===".ios-status-edge"&&r.style.position==="fixed")return r.cssText;if(r.cssRules){const found=search(r.cssRules);if(found)return found;}}}
   const sheet=[...document.styleSheets].find(x=>x.href?.endsWith("/styles.css"));
   const rule=search(sheet.cssRules);if(!rule)throw Error("Missing installed WebKit status edge");
   return sheet.insertRule(rule,sheet.cssRules.length);
  });
  assert.equal(await edge.evaluate(el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.top===0&&r.left===0&&Math.abs(r.width-innerWidth)<2&&r.height===12&&el.childNodes.length===0&&s.pointerEvents==="none"&&s.backgroundClip==="text"&&document.elementFromPoint(innerWidth/2,4)!==el}),true);
  await page.evaluate(index=>[...document.styleSheets].find(x=>x.href?.endsWith("/styles.css")).deleteRule(index),restoring);
   assert.equal(await page.locator('[aria-label="税务负担对比"]').count(),0);
   assert.equal(await page.locator("nav [data-view]").first().getAttribute("data-view"),"annual");
   assert.deepEqual(await page.locator("nav.page-tabs a").allTextContents(),["年度资产构成","现金流","财务自由","参数修改"]);
   assert.equal(await page.locator('nav a[href$="#sensitivity"]').count(),0);
   assert.equal(await page.locator("#annual").isVisible(),true);
   assert.equal(await page.locator("#parameters").isVisible(),false);
   assert.match(await page.locator("#cashVisuals").innerText(),/填写/);
  assert.equal(await page.locator("#details").count(),0);
  const legacy={...testParameters,years:6,home:1400000,aptPrice:1,aptDeposit:10,aptWait:120,officialTax:0,investmentTax:0,auCitizenshipMonths:1200};
  // Old records missing whole blocks must not strand the result tables in draft state.
  for(const k of ["aptOC","aptHolding","auContribTax","hospitalCover","auCap"])delete legacy[k];
  await upload(page,legacy);await page.locator("#cashVisuals svg").first().waitFor({state:"attached"});
  await selectView(page,"annual");
  // The annual charts use RadTrader's clean card palette in both themes.
  const annualStyle=async()=>page.locator("#assetVisuals .analytic-card").first().evaluate(card=>{
    const style=getComputedStyle(card),legend=card.querySelector(".allocation .analytics-legend");
    const bounds=el=>el.getBoundingClientRect();
    const fits=[...legend.querySelectorAll("span,b")].every(el=>bounds(el).right<=bounds(card).right+1&&el.scrollWidth<=el.clientWidth+1);
    return {background:style.backgroundColor,radius:style.borderTopLeftRadius,fonts:style.fontFamily,fits};
  });
  for(let i=0;i<2;i++){
    const theme=await page.locator("html").getAttribute("data-theme");
    const style=await annualStyle();
    assert.equal(style.background,theme==="wuxia"?"rgb(21, 28, 39)":"rgb(20, 32, 25)");
    assert.equal(style.radius,theme==="wuxia"?"3px":"16px");assert.doesNotMatch(style.fonts,/monospace/);
    assert.ok(style.fits,"Allocation labels and financial values must fit the card");
    assert.equal(await page.locator(".masthead-top").evaluate(row=>{
     const brand=row.querySelector(".terminal-brand"),button=row.querySelector("#themeToggle"),a=brand.getBoundingClientRect(),b=button.getBoundingClientRect();
     return b.height>=44&&a.right<=b.left+1&&b.right<=innerWidth&&getComputedStyle(button).position!=="absolute";
    }),true,"Brand and theme control must not overlap in the status-area header");
    const wuxia=await page.locator("html").getAttribute("data-theme")==="wuxia";
    assert.equal(await page.locator(".wuxia-brand").isVisible(),wuxia);
    assert.equal(await page.locator(".fallout-brand").isVisible(),!wuxia);
    if(wuxia){
     assert.equal(await page.locator("meta[name=theme-color]").getAttribute("content"),"#161b24");
     assert.equal(await page.locator(".masthead").evaluate(el=>getComputedStyle(el,"::after").animationName),"none");
    }

    await page.locator("#themeToggle").click();
  }
  const taxChart=page.locator('[aria-label="税务负担对比"]');
  await taxChart.waitFor({state:"visible"});
  const taxTrend=taxChart.locator('svg[aria-label="累计投资税走势"]');
  await taxTrend.waitFor({state:"visible"});
  assert.equal(await taxTrend.locator("polyline").count(),4);
  assert.equal(await taxChart.locator("xpath=ancestor::details").count(),0);
  const originalSize=page.viewportSize();
  await page.setViewportSize({width:320,height:730});
  const fit=await taxChart.evaluate(section=>{
   const chart=section.querySelector('svg[aria-label="累计投资税走势"]');
   const table=section.querySelector('.tax-table');
   const bounds=element=>element.getBoundingClientRect();
   return {pageFits:document.documentElement.scrollWidth<=document.documentElement.clientWidth+1,
    chartFits:bounds(chart).right<=bounds(section).right+1,
    tableRemoved:table===null};
  });
  assert.deepEqual(fit,{pageFits:true,chartFits:true,tableRemoved:true});
  if(originalSize)await page.setViewportSize(originalSize);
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
  await tap(taxChart.getByRole("heading",{name:/^税费对比/}));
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

  await taxTrend.press("End");
  const inheritedTax=await taxTrend.getAttribute("aria-valuetext");
  await selectView(page,"compare");
  await page.locator('[data-key="superDividendYield"]').evaluate(el=>el.closest("details").open=true);
  await page.locator('[data-key="superDividendYield"]').fill("0");
  await selectView(page,"annual");
  await taxTrend.press("End");
  assert.notEqual(await taxTrend.getAttribute("aria-valuetext"),inheritedTax);
  await selectView(page,"compare");
  await page.locator('[data-key="superDividendYield"]').fill("");
  await selectView(page,"annual");
  await taxTrend.press("End");
  assert.equal(await taxTrend.getAttribute("aria-valuetext"),inheritedTax);

  const checkTaxCharts=await rememberChartNodes(page,'[aria-label="税务负担对比"]');
  await selectView(page,"compare");
  for(const key of Object.keys(automaticParameters))assert.equal(await page.locator(`[data-key="${key}"]`).count(),0,key);
  for(const name of ["apartmentNote","automaticTaxNote"])await page.locator("#"+name+" summary").click();
  assert.match(await page.locator("#apartmentNote").innerText(),/390,000/);
  assert.match(await page.locator("#apartmentNote").innerText(),/无澳洲房贷/);
  assert.match(await page.locator("#automaticTaxNote").innerText(),/实际须审批并完成宣誓/);
  const checkTables=async(years=6)=>{
   await selectView(page,"cash");assert.equal(await page.locator("#cashVisuals svg").first().isVisible(),true);assert.equal(await page.locator("#cashVisuals svg").count(),2);assert.doesNotMatch(await page.locator("#cashVisuals").innerHTML(),/NaN|Infinity|undefined/);assert.equal(await page.locator("#fxHeading").isVisible(),true);assert.equal(await page.locator("#currency").isVisible(),true);
   await selectView(page,"annual");assert.equal(await page.getByRole("heading",{name:"逐年资产明细",exact:true}).count(),0);assert.equal(await page.locator("#assetVisuals svg").count(),4);
   assert.deepEqual(await page.locator("#assetVisuals .analytic-card h3").allTextContents(),["所选年份资产配置","年度正资产构成","净资产与可动用金融资产","累计投资税及税后 Super 供款"]);
   for(const name of ["退休金账户余额","负债及未融资缺口","房产、房贷及资金缺口"])assert.equal(await page.getByRole("heading",{name,exact:true}).count(),0);
   const allocation=page.locator("#assetVisuals .allocation .analytics-legend");
   assert.equal(await allocation.locator("span").filter({hasText:"KiwiSaver"}).count(),1);
   assert.equal(await allocation.locator("span").filter({hasText:"AU Super"}).count(),1);assert.doesNotMatch(await page.locator("#assetVisuals").innerHTML(),/NaN|Infinity|undefined/);assert.equal(await page.locator("#fxHeading").isVisible(),true);assert.equal(await page.locator("#currency").isVisible(),true);
   assert.equal((await page.locator("#assetVisuals svg polyline").first().getAttribute("points")).split(" ").length,years+1);
   assert.deepEqual(await page.locator("#cashRoute option").evaluateAll(xs=>xs.map(x=>x.textContent[0])),["A","B","C","D"]);assert.equal(await page.locator("#cashVisuals [data-axis=flow]").count(),2);assert.ok((await cashPoints(page,1)).length>=14);assert.equal(await page.locator("#cash table").count(),0);
   assert.ok(!/NaN|undefined|Infinity/.test(await page.locator("#cashVisuals").innerText()+await page.locator("#assetVisuals").innerText()));
   await selectView(page,"compare");
  };
  await checkTables();
   await selectView(page,"annual");
   assert.equal(await page.locator("#snapshotYearControl").isVisible(),true);
   assert.equal(await page.locator("#kpis").isVisible(),true);
   assert.equal(await page.locator("#summaryChart").isVisible(),true);
   const bounds=await page.evaluate(()=>["snapshotYearControl","kpis","summaryChart"].map(id=>{const r=document.getElementById(id).getBoundingClientRect();return {top:r.top,bottom:r.bottom};}));
   assert.ok(bounds[0].bottom<=bounds[1].top&&bounds[1].bottom<=bounds[2].top,"slider, snapshots, chart must appear in order");
   const yearSlider=page.getByRole("slider",{name:"对比年份"});
  assert.equal(await yearSlider.getAttribute("min"),"0");
  assert.equal(await yearSlider.getAttribute("max"),"6");
  assert.equal(await yearSlider.getAttribute("step"),"1");
  await yearSlider.press("Home");
  assert.match(await yearSlider.getAttribute("aria-valuetext"),/第 0 年/);
  assert.match(await page.locator("#horizon").innerText(),/当前/);
  await yearSlider.scrollIntoViewIfNeeded();
  const assertComparisonCharts=await rememberChartNodes(page,"#summaryChart, #kpis");
  const initialCurve=await page.locator("#summaryChart polyline").first().getAttribute("points");
  const routeStyle=async locator=>locator.evaluateAll(lines=>lines.map(line=>[line.getAttribute("stroke"),line.getAttribute("stroke-dasharray")]));
  const summaryStyle=await routeStyle(page.locator("#summaryChart polyline"));
  assert.equal(new Set(summaryStyle.map(v=>v[0])).size,4);
  assert.equal(new Set(summaryStyle.map(v=>v[1])).size,4);
  const taxStyle=await routeStyle(taxTrend.locator("polyline"));
  assert.equal(new Set(taxStyle.map(v=>v[0])).size,4);
  assert.deepEqual(taxStyle,summaryStyle,"route colours and patterns stay consistent between net worth and tax");
  await checkLineColors(page.locator("#summaryChart svg"));
  await checkLineColors(taxTrend);
  assert.equal(await breakdown.evaluate(svg=>{
    const marks=[...svg.querySelectorAll("rect")],keys=[...svg.closest("article").querySelectorAll(".analytics-legend i")];
    return marks.length===28&&keys.length===7&&new Set(keys.map(key=>getComputedStyle(key).backgroundColor)).size===7&&marks.every((mark,i)=>
      getComputedStyle(mark).fill===getComputedStyle(keys[i%7]).backgroundColor);
  }),true,"tax key represents each individual route and category");

  const initialMarker=await page.locator("#summaryChart circle").first().getAttribute("cx");
  const track=await yearSlider.boundingBox();
  assert.ok(track.height>=44 && track.width>=200);
  await page.mouse.move(track.x+8,track.y+track.height/2);
  await page.mouse.down();
  await page.mouse.move(track.x+track.width/2,track.y+track.height/2,{steps:5});
  await page.getByRole("heading",{name:/第 3 年净资产/}).waitFor();
  assert.match(await yearSlider.getAttribute("aria-valuetext"),/第 3 年/);
  await assertComparisonCharts();
  assert.equal(await page.locator("#summaryChart polyline").first().getAttribute("points"),initialCurve);
  assert.notEqual(await page.locator("#summaryChart circle").first().getAttribute("cx"),initialMarker);
  await page.mouse.up();
  await assertComparisonCharts();
  await checkTaxCharts();
  await waitSaved(page,"snapshotYear",3);
  await selectView(page,"annual");
  assert.equal(await yearSlider.inputValue(),"3");
  await selectView(page,"cash");assert.equal(new URL(page.url()).hash,"#model-cash");
  const cashSlider=page.getByRole("slider",{name:"现金流年份"});
  assert.equal(await page.locator("#cashYearControl input[type=range]:visible").count(),1);
  assert.equal(await page.locator("#cashVisuals").getByRole("slider").count(),2);
  const assertCashCharts=await rememberChartNodes(page,"#cashVisuals");
  const inflation=page.locator('#cashInflationSlot [data-key="inflation"]');
  assert.equal(await inflation.isVisible(),true);
  assert.equal(await page.locator('#fxHeading').isVisible(),true);
  assert.equal(await page.locator("#cashInflationSlot").evaluate(el=>el.getBoundingClientRect().bottom<document.querySelector("#cashVisuals").getBoundingClientRect().top),true);
  const previousInflation=await inflation.inputValue();
  await inflation.fill("3");assert.equal((await saved(page)).parameters.inflation,3);
  assert.match(await page.locator("#inflationLabel").innerText(),/3%/);
  await inflation.fill("21");assert.equal(await inflation.getAttribute("aria-invalid"),"true");
  assert.equal((await saved(page)).parameters.inflation,3);
  await inflation.fill(previousInflation);
  assert.equal(await page.locator("#cashMonth").count(),0);
  const firstCash=page.locator("#cashVisuals svg").first(),focusedCash=page.locator("#cashVisuals svg").nth(1);
  await verifyCashYear(page);
  for(const plot of [firstCash,focusedCash]){
   const expected=await plot.locator("..").evaluate(el=>JSON.parse(el.dataset.scrub).points.at(-1)[1]);
   await plot.press("End");assert.ok((await plot.getAttribute("aria-valuetext")).startsWith(expected));
   const tip=plot.locator("..").locator(".plot-scrub-tip");
   assert.equal(await tip.isVisible(),true);
   assert.equal(await tip.locator(".plot-tip-row").count(),1);
   await plot.evaluate(svg=>{window.scrollBy(0,8);window.dispatchEvent(new Event("scroll"));svg.dispatchEvent(new PointerEvent("pointerout",{bubbles:true,pointerType:"mouse",relatedTarget:document.body}));});
   assert.equal(await tip.isVisible(),true);
   assert.equal(await tip.evaluate(el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeight+1;}),true);
   await plot.press("Escape");assert.equal(await tip.isVisible(),false);
   await plot.press("End");await cashSlider.focus();assert.equal(await tip.isVisible(),false);
  }
  assert.equal(await page.locator("#cashVisuals").evaluate(el=>document.documentElement.scrollWidth<=innerWidth+1&&[...el.querySelectorAll("svg")].every(svg=>svg.getBoundingClientRect().right<=el.getBoundingClientRect().right+1)),true);
  if(process.env.WEALTH_AUDIT_SCREENSHOTS)await page.screenshot({path:process.env.WEALTH_AUDIT_SCREENSHOTS+"/cash-chart-touch.png"});

  // Use the theme control, including the switch back to the original preference.
  const themes=new Set();
  for(let cycle=0;cycle<2;cycle++){
   await page.locator("#themeToggle").click();
   themes.add(await page.locator("html").getAttribute("data-theme"));
   assert.equal(await focusedCash.evaluate(svg=>{
     const data=JSON.parse(svg.parentElement.dataset.scrub),nodes=[...svg.querySelectorAll("g[data-flow-index] .cash-node")],ribbons=[...svg.querySelectorAll("path.cash-ribbon")];
     return nodes.length===data.points.length&&nodes.every((node,j)=>node.getAttribute("fill")===data.colors[j][0])&&ribbons.length>0&&ribbons.every(path=>path.getAttribute("fill")===data.colors[Number(path.dataset.flowIndex)][0]);
   }),true,"cash flow nodes and ribbons retain consistent category colours");
  }
  assert.deepEqual([...themes].sort(),["dark","wuxia"]);

  await cashSlider.press("Home");
  assert.match(await page.locator("#cashVisuals").innerText(),/第 0 年/);assert.ok((await cashPoints(page)).every(p=>p[2].every(([,v])=>v===0)));
  await waitSaved(page,"cashYear",0);assert.equal(await page.locator("#cashMonth").count(),0);
  await cashSlider.press("End");
  assert.equal(await cashSlider.inputValue(),"6");
  assert.equal(await page.locator("#cashVisuals svg").first().isVisible(),true);
  await slideTo(cashSlider,2);
  await page.locator("#cashRoute").selectOption("1");
  await waitSaved(page,"detailRoute",1);
  assert.match(await page.locator("#cashVisuals .analytic-card h3").first().innerText(),/· B · 第 2 年/);
  await verifyCashYear(page);
  assert.match(await page.locator("#cashVisuals .analytic-card h3").nth(1).innerText(),/月均现金流 · B · 第 2 年/);
  const cashTrend=page.locator("#cashVisuals svg").nth(1);
  await cashTrend.press("Home");assert.match(await cashTrend.getAttribute("aria-valuetext"),/^税前工资/);
  await cashTrend.evaluate(svg=>{
   const data=JSON.parse(svg.parentElement.dataset.scrub),matrix=svg.getScreenCTM();
   for(const [type,index] of [["pointerdown",0],["pointermove",data.points.length-1],["pointerup",data.points.length-1]]){
    const p=data.points[index],point=new DOMPoint(p[3],p[0]).matrixTransform(matrix);
    svg.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerType:"touch",pointerId:25,clientX:point.x,clientY:point.y}));
   }
  });
  const lastLabel=(await cashPoints(page,1)).at(-1)[1];assert.ok((await cashTrend.getAttribute("aria-valuetext")).startsWith(lastLabel));
  await cashTrend.press("Escape");
  const incomeNode=cashTrend.locator('g[data-flow-index="0"] .cash-hit');
  await incomeNode.click();assert.match(await cashTrend.getAttribute("aria-valuetext"),/^税前工资/);
  await cashTrend.press("Escape");
  assert.equal(await cashTrend.evaluate(svg=>[...svg.querySelectorAll("g[data-flow-index] text")].every(t=>{const b=t.getBBox();return b.x>=-1&&b.x+b.width<=svg.viewBox.baseVal.width+1;})),true,"direct flow labels fit mobile graph");
  await page.locator("#cashRoute").selectOption("0");
  await assertCashCharts();
  await selectView(page,"annual");await page.locator("#detailRoute").selectOption("3");
  for(const currency of ["AUD","USD","RMB","NZD"]){
   await selectDisplayCurrency(page,currency);await checkTables();
   assert.match(await page.locator("#cashVisuals small").first().innerText(),new RegExp(currency));assert.match(await page.locator("#cashVisuals .analytic-card").first().textContent(),new RegExp(currency));assert.match(await page.locator("#assetVisuals .analytic-card").first().textContent(),new RegExp(currency));
   await selectView(page,"cash");
   const factor={NZD:1,AUD:1/testParameters.fx,USD:testParameters.usdfx,RMB:testParameters.rmbfx}[currency];
   assert.equal(await page.locator("#cashRoute").inputValue(),"3");await page.locator("#cashRoute").selectOption("0");
   await verifyCashYear(page);
   assert.match(await page.locator("#cashVisuals .analytic-card").first().innerText(),/净投资合计/);
   await page.locator("#cashRoute").selectOption("3");
   assert.match(await page.locator("#cashVisuals .analytic-card h3").nth(1).innerText(),/· D · 第 2 年/);
  }
  await selectView(page,"annual");
  const assertAssetCharts=await rememberChartNodes(page,"#assetVisuals");
  await slideTo(page.locator("#snapshotYear"),0);const assetsBefore=await page.locator("#assetVisuals").innerHTML();await slideTo(page.locator("#snapshotYear"),5);assert.notEqual(await page.locator("#assetVisuals").innerHTML(),assetsBefore);await assertAssetCharts();await setRealDisplay(page);await checkTables();
  await page.reload();await ready(page);await checkTables();
  assert.equal(await page.locator("#cashYear").inputValue(),"2");assert.equal(await page.locator("#cashMonth").count(),0);assert.equal(await page.locator("#detailRoute").inputValue(),"3");
  await selectView(page,"compare");assert.equal(await page.locator('nav a[href="./overview.html"]').count(),0);
  assert.equal(await page.locator("#summaryChart").isVisible(),false);assert.equal(await page.locator("#kpis").isVisible(),false);assert.equal(await page.locator("#snapshotYear").isVisible(),false);assert.equal(await page.locator("#parameters").isVisible(),true);await selectView(page,"annual");assert.equal(await page.locator("#summaryChart svg").count(),1);assert.equal(await page.locator("#kpis .sparkline").count(),4);assert.equal(await page.locator("#sensitivity").isVisible(),false);assert.equal(await page.locator("#metric,#crossRouteAnalysis,#comparison").count(),0);const beforeStress=await saved(page);await selectView(page,"sensitivity");assert.equal(await page.locator("#parameters").isVisible(),false);assert.equal(await page.locator("#fxHeading").isVisible(),true);assert.equal(await page.locator("#snapshotYear").isVisible(),true);await page.locator("#sensitivityResults .heat-cell").first().waitFor();
  await checkHeatmapContrast(page);
  assert.equal(await page.locator("#sensitivityResults .sensitivity-factor").count(),5);assert.equal(await page.locator(".stress-charts svg").count(),8);assert.equal(await page.locator("#sensitivityResults > .table-scroll").count(),3);assert.doesNotMatch(await page.locator(".stress-charts").innerHTML(),/NaN|Infinity|undefined/);await page.locator("#abComparison").locator("..").locator("summary").click();assert.equal(await page.locator("#abComparison svg").isVisible(),true);assert.deepEqual((await saved(page)).parameters,beforeStress.parameters);await page.locator("#sensitivityResults .sensitivity-factor summary").first().click();assert.equal(await page.locator("#sensitivityResults .sensitivity-factor table").first().isVisible(),true);await selectDisplayCurrency(page,"AUD");assert.match(await page.locator("#sensitivityResults").innerText(),/AUD/);await selectDisplayCurrency(page,beforeStress.views.currency);const assertStressCharts=await rememberChartNodes(page,"#sensitivityResults, #abComparison");await slideTo(page.locator("#snapshotYear"),0);assert.match(await page.locator("#sensitivityResults").innerText(),/第 0 年/);assert.equal(await page.locator("#sensitivityResults .sensitivity-factor table").first().isVisible(),true);await slideTo(page.locator("#snapshotYear"),5);await assertStressCharts();await page.reload();await ready(page);assert.equal(await page.locator("#sensitivity").isVisible(),true);await page.locator("#sensitivityResults .heat-cell").first().waitFor();await selectView(page,"compare");
  await page.locator('nav a[href="./index.html"]').click();await ready(page);await checkTables();
  const salary=page.locator('[data-key="base"]');await salary.evaluate(el=>el.closest("details").open=true);
  await salary.fill("");assert.equal(await page.locator("#cashVisuals svg,#assetVisuals svg").count(),0);assert.equal(await page.locator("#cash table").count(),0);assert.equal(await page.locator("#details").count(),0);
  await salary.fill(String(testParameters.base));await checkTables();
  await page.locator('[data-key="years"]').fill("1");await checkTables(1);
  assert.equal(await page.locator("#cashYear").inputValue(),"1");
  await selectView(page,"annual");
   assert.equal(await yearSlider.getAttribute("max"),"1");
   await yearSlider.press("Home");
   await yearSlider.press("End");await waitSaved(page,"snapshotYear",null);
   await selectView(page,"compare");await page.locator('[data-key="years"]').fill("30");await checkTables(30);
   await selectView(page,"annual");
   assert.equal(await yearSlider.getAttribute("max"),"30");
  assert.equal(await yearSlider.inputValue(),"30");
  await selectView(page,"annual");const downloading=page.waitForEvent("download");await page.locator("#exportCsv").click();const csv=await downloading;await selectView(page,"compare");
  const content=await readFile(await csv.path(),"utf8");assert.equal(content.trim().split("\n").length,4*30*12+1);
  await page.getByRole("button",{name:"清空参数",exact:true}).click();
  await page.locator("#fields details").evaluateAll(nodes=>nodes.forEach(n=>n.open=true));
  await upload(page,{fx:testParameters.fx,rmbfx:testParameters.rmbfx,usdfx:testParameters.usdfx});
  // A fresh visitor only fills the fields requested by the real form.
  await page.locator('[data-key="years"]').fill("1");
  const completed=[];
  while(await page.locator("#nextMissing").isVisible()){
   await page.locator("#nextMissing").click();
   const input=page.locator("#fields :focus"),name=await input.getAttribute("data-key");
   assert.ok(name&&!completed.includes(name),"next field must advance: "+name);
   completed.push(name);
   const value=name==="holdingCost"?"7500":String(testParameters[name]);
   if(await input.evaluate(el=>el.tagName==="SELECT"))await input.selectOption(value);else await input.fill(value);
  }
  assert.equal(completed.length,20);
  assert.ok(!completed.includes("auEmployer")&&!completed.includes("sellAU"));
  assert.equal(await page.locator('[data-key="auEmployer"]').count(),0);
  assert.equal(await page.locator('[data-key="pensionReturn"]').getAttribute("placeholder"),"10");
  assert.equal(await page.locator('[data-key="sellAU"]').getAttribute("placeholder"),String(testParameters.move));
  for(const k of ["rates","insurance","repair"])assert.equal(await page.locator('[data-key="'+k+'"]').count(),0);
  const loan=page.locator('[data-key="loan"]'),payment=page.locator('[data-key="pay"]');
  await loan.fill("0");assert.equal(await payment.isVisible(),false);await checkTables(1);
  await loan.fill(String(testParameters.loan));assert.equal(await payment.inputValue(),String(testParameters.pay));
  const bonus=page.locator('[data-key="bonus"]');
  assert.equal(await page.locator('[data-key="nzBonusBasis"]').count(),0);
  await bonus.fill("300");
  assert.equal((await saved(page)).parameters.nzBonusBasis,100);
  assert.match(await page.locator('[data-key="pensionReturn"]').locator("..").innerText(),/股息率跟随 IBKR/);
  const superYield=page.locator('[data-key="superDividendYield"]');
  const ibkrYield=page.locator('[data-key="dividendYield"]');
  assert.equal(await superYield.inputValue(),"");
  assert.equal(await superYield.getAttribute("placeholder"),await ibkrYield.inputValue());
  await superYield.fill("0");
  assert.equal((await saved(page)).parameters.superDividendYield,0);
  await superYield.fill("31");
  assert.equal(await superYield.getAttribute("aria-invalid"),"true");
  assert.equal((await saved(page)).parameters.superDividendYield,0);
  await superYield.fill("4");
  assert.equal((await saved(page)).parameters.superDividendYield,4);
  await superYield.fill("");
  assert.equal((await saved(page)).parameters.superDividendYield,null);
  await ibkrYield.fill("2");
  assert.equal(await superYield.getAttribute("placeholder"),"2");
  await page.locator('nav a[href="./retirement.html"]').click();
  assert.deepEqual(await page.locator("nav.page-tabs a").allTextContents(),["年度资产构成","现金流","财务自由","参数修改"]);
  assert.equal(await page.locator('nav a[href$="#sensitivity"]').count(),0);
  await page.locator("#fiCards article").first().waitFor();
  assert.equal(await page.locator('[data-key="fiLife"]').inputValue(),"");
  await page.locator('nav a[href="./index.html"]').click();await ready(page);
  await checkTables(1);
  assert.equal(await page.locator("#draftStatus").isVisible(),false);
  for(const [key,value] of Object.entries(automaticParameters))assert.equal((await saved(page)).parameters[key],value,key);
  await page.close();const reopened=await context.newPage();await reopened.goto(base);await ready(reopened);
  await selectView(reopened,"cash");assert.equal(await reopened.locator("#cashVisuals svg").first().isVisible(),true);await selectView(reopened,"annual");assert.equal((await reopened.locator("#assetVisuals svg polyline").first().getAttribute("points")).split(" ").length,2);await selectView(reopened,"compare");
  reopened.on("pageerror",e=>errors.push(e.message));
  await reopened.locator('[data-key="stock"]').fill("1000000000000");
  const originalState=await saved(reopened);
  await reopened.locator("#parameters #baseCurrency").selectOption("USD");
  assert.equal(await reopened.locator("#baseCurrency").inputValue(),"NZD");
  assert.equal(await reopened.locator('[data-key="stock"]').inputValue(),"1000000000000");
  assert.match(await reopened.locator("#fxStatus").innerText(),/金额超出允许范围/);
  assert.deepEqual(await saved(reopened),originalState);
  assert.deepEqual(errors,[]);await context.close();
 }finally{await browser?.close();await new Promise(r=>server.close(r));}
});
async function assertMain(page,expected){
 await ready(page);
 for(const field of ["currency","snapshotYear","cashYear","detailRoute"]){
  assert.equal(await page.locator("#"+field).inputValue(),String(expected[field]),field);
 }
 assert.equal(await page.locator("#real").isChecked(),expected.real);
 assert.equal(await page.locator("#metric").count(),0);
}
test("staged UI: refresh, cross-tab state, full JSON export/import, personal defaults and invalid import",{timeout:120000},async()=>{
 const server=createServer(async(req,res)=>{
  try{
   const url=new URL(req.url,"http://localhost");
   const path=resolve(root,"."+ (url.pathname==="/"?"/index.html":url.pathname));
   if(!path.startsWith(root+sep)){res.writeHead(403);res.end();return;}
   const body=await readFile(path);
   res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"});res.end(body);
  }catch{res.writeHead(404);res.end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser;
 try{
  browser=await browserType.launch(launchOptions);
  const base="http://127.0.0.1:"+server.address().port+"/";
  const context=await browser.newContext({...mobile,acceptDownloads:true});
  await context.addInitScript(()=>{const original=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(new Error("deterministic FX offline fixture")):original(url,...args);});
  const page=await context.newPage(), errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.emulateMedia({reducedMotion:"no-preference"});
  await page.goto(base);
  const boot=page.locator(".pip-startup");
  await boot.waitFor({state:"visible"});
  assert.equal(await boot.getAttribute("data-replays"),"1");
  assert.equal(await boot.getAttribute("data-duration"),"5200");
  assert.match(await boot.innerText(),/PLEASE STAND BY/);
  const geometry=await boot.evaluate(el=>{const b=el.getBoundingClientRect();return {x:b.x,y:b.y,w:b.width,h:b.height,vw:innerWidth,vh:innerHeight};});
  assert.ok(Math.abs(geometry.x)<2&&Math.abs(geometry.y)<2&&Math.abs(geometry.w-geometry.vw)<3&&Math.abs(geometry.h-geometry.vh)<3,JSON.stringify(geometry));
  assert.equal(await boot.locator(".pip-sweep").evaluate(el=>getComputedStyle(el).animationName),"pip-dial");
  // Cold launch closes on its own. No timed wait is required for subsequent replays.
  await boot.waitFor({state:"hidden",timeout:7500});
  await ready(page);
  async function replay(target){
    await dismissBoot(target);const panel=target.locator(".pip-startup");
    const before=Number(await panel.getAttribute("data-replays")??0);
    await target.locator("#pipReplay").click();
    assert.equal(Number(await panel.getAttribute("data-replays")),before+1);
    assert.equal(await panel.isVisible(),true);await dismissBoot(target);
  }
  await replay(page);
  // Simulate foreground restoration: an existing session must not replay.
  const resumeCount=Number(await boot.getAttribute("data-replays"));
  await page.evaluate(()=>{
    Object.defineProperty(document,"hidden",{configurable:true,value:true});
    document.dispatchEvent(new Event("visibilitychange"));
    Object.defineProperty(document,"hidden",{configurable:true,value:false});
    document.dispatchEvent(new Event("visibilitychange"));
    const show=new Event("pageshow");Object.defineProperty(show,"persisted",{value:true});window.dispatchEvent(show);
    delete document.hidden;
  });
  assert.equal(Number(await boot.getAttribute("data-replays")),resumeCount);
  assert.equal(await boot.isVisible(),false);
  await page.emulateMedia({reducedMotion:"reduce"});
  await replay(page);assert.equal(await boot.getAttribute("data-duration"),"1100");
  assert.equal(await boot.locator(".pip-sweep").evaluate(el=>getComputedStyle(el).animationName),"none");
  await page.emulateMedia({reducedMotion:"no-preference"});
   await selectView(page,"compare");
   assert.ok(await page.locator("#fields [data-key]").evaluateAll(xs=>xs.every(x=>x.value===({years:"30",start:String(new Date().getFullYear())}[x.dataset.key]??""))));assert.equal(await page.locator("#kpis article").count(),0);
  await page.locator('[data-key="stock"]').fill("1234");await page.reload();await page.locator(".pip-startup").waitFor({state:"attached"});assert.equal(await page.locator(".pip-startup").getAttribute("data-replays"),"0");assert.equal(await page.locator(".pip-startup").isVisible(),false);await ready(page);assert.equal(await page.locator('[data-key="stock"]').inputValue(),"1234");assert.equal(await page.locator('[data-key="base"]').inputValue(),"");
  const blankFi=await context.newPage();await blankFi.goto(base+"retirement.html");await blankFi.locator("#fiFields [data-key]").first().waitFor();assert.deepEqual(await blankFi.locator("#fiFields [data-key]").evaluateAll(xs=>xs.map(x=>x.value)),["2","10","30",""]);assert.equal(await blankFi.locator("#fiCards article").count(),0);await blankFi.close();
  await upload(page,{...testParameters,base:123456,bonus:4321,chinaAsset:2500000});await page.locator("#kpis article").first().waitFor({state:"attached"});
  const china=page.locator('[data-key="chinaAsset"]');await china.evaluate(el=>el.closest("details").open=true);
  assert.ok(Math.abs(Number(await china.inputValue())-250/testParameters.rmbfx)<.051);
  await selectDisplayCurrency(page,"RMB");
  assert.ok(Math.abs(Number(await china.inputValue())-250/testParameters.rmbfx)<.051);
  await page.locator("#parameters #baseCurrency").selectOption("RMB");
  assert.ok(Math.abs(Number(await china.inputValue())-250/testParameters.rmbfx)<.051);await china.fill("321.25");
  await page.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.parameters?.chinaAsset===3212500,key);
  await china.blur();assert.equal(await china.inputValue(),"321.3");
  assert.equal((await saved(page)).parameters.chinaAsset,3212500);
  await page.reload();await ready(page);await china.evaluate(el=>el.closest("details").open=true);assert.equal(await china.inputValue(),"321.3");
  await page.locator("#parameters #baseCurrency").selectOption("NZD");
  assert.ok(Math.abs(Number(await china.inputValue())-321.25)<.051);
  for(const field of ["auSacrifice","auNcc","auTemporary"]) assert.equal(await page.locator(`[data-key="${field}"]`).count(),0);
  for(const field of ["aptPrice","aptDeposit","aptPay","aptWait","aptOC","aptHolding","officialTax","investmentTax","hospitalCover"])
    assert.equal(await page.locator(`[data-key="${field}"]`).count(),0);
  assert.equal(await page.locator('[data-key="auCitizenshipMonths"]').count(),0);
  assert.equal((await saved(page)).parameters.auCitizenshipMonths,48);
  assert.equal((await saved(page)).parameters.nzBonusBasis,100);
  const age=page.locator('[data-key="currentAge"]');
  assert.equal(await age.getAttribute("placeholder"),"30");
  await age.evaluate(el=>el.closest("details").open=true);
  await age.fill("59");
  assert.equal((await saved(page)).parameters.currentAge,59);
  await age.fill("");
  assert.equal(await age.getAttribute("placeholder"),"30");
  for(const name of ["apartmentNote","automaticTaxNote"])await page.locator("#"+name+" summary").click();
  assert.match(await page.locator("#apartmentNote").innerText(),/全款/);
  assert.match(await page.locator("#automaticTaxNote").innerText(),/第48个月/);
  await page.locator('[data-key="years"]').fill("12");
   assert.equal(await page.locator("#chinaSaleSlider").getAttribute("max"),"12");
   assert.equal(await page.locator("#chinaSaleSlider").inputValue(),"0");
  await selectView(page,"annual");await slideTo(page.locator("#snapshotYear"),0);
   await selectView(page,"compare");await selectDisplayCurrency(page,"USD");
   const originalViewport=page.viewportSize();
  for(const width of [320,390,768,1280]){
    await page.setViewportSize({width,height:850});
    await page.locator("#fields details").evaluateAll(nodes=>nodes.forEach(n=>n.open=true));
    const layout=await page.evaluate(()=>{
      const bad=[],groups=[...document.querySelectorAll("#fields .fields")];
      for(const group of groups){
        const rows=new Map();
        for(const field of group.querySelectorAll(":scope > .field:not(.contribution-field):not([hidden])")){
          const input=field.querySelector("input,select");
          if(!input||!input.getClientRects().length)continue;
          const f=field.getBoundingClientRect(),b=input.getBoundingClientRect(),label=field.querySelector(".field-label").getBoundingClientRect();
          if(b.height<44||b.left<f.left-1||b.right>f.right+1||b.top<label.bottom-1)bad.push({key:input.dataset.key,kind:"bounds"});
          const key=Math.round(f.top);const row=rows.get(key)||[];row.push({key:input.dataset.key,y:b.top});rows.set(key,row);
        }
        for(const row of rows.values())if(row.length>1&&Math.max(...row.map(x=>x.y))-Math.min(...row.map(x=>x.y))>2)bad.push({kind:"alignment",row});
      }
      return {overflow:document.documentElement.scrollWidth>innerWidth+1,bad};
    });
    assert.deepEqual(layout,{overflow:false,bad:[]},JSON.stringify({width,layout}));
  }
  if(originalViewport)await page.setViewportSize(originalViewport);
  await page.locator("#fields details").evaluateAll((nodes)=>nodes.forEach((n,i)=>n.open=i===0));
  const chinaFormat=new Intl.NumberFormat("en-NZ",{minimumFractionDigits:1,maximumFractionDigits:1});
  for(const [cur,factor] of [["NZD",1],["AUD",1/testParameters.fx],["RMB",testParameters.rmbfx],["USD",testParameters.usdfx]]){
    await selectDisplayCurrency(page,cur);
    assert.equal(await page.locator("#currency").inputValue(),cur);
    assert.equal(await page.locator("#inputCurrency").count(),0);
    assert.ok((await page.locator('#fields input[type="number"]').evaluateAll(xs=>xs.map(x=>x.value))).every(v=>v===""||/^-?\d+(?:\.\d)?$/.test(v)));
    assert.ok(Math.abs(Number(await page.locator('[data-key="base"]').inputValue())-123456)<1e-6);
    assert.equal(await page.locator('[data-key="aptPrice"]').count(),0);
    assert.ok(Math.abs(Number(await china.inputValue())-321.25)<.051);
    assert.match(await page.locator('[data-key="base"]').locator("..").locator(".field-label").textContent(),/NZD/);
    assert.equal((await saved(page)).parameters.chinaAsset,3212500*testParameters.rmbfx);
    assert.equal((await saved(page)).parameters.aptPrice,testParameters.aptPrice);
    assert.equal((await saved(page)).parameters.base,123456);
    assert.deepEqual(await page.locator("#kpis [data-china-value]").allTextContents(),Array(4).fill(chinaFormat.format(321.25*factor)));
    assert.match(await page.locator("#cashVisuals small").first().innerText(),new RegExp(cur+"/年"));
    assert.match(await page.locator("#cashVisuals small").nth(1).innerText(),new RegExp(cur+"/月"));
    await selectView(page,"annual");
    assert.match(await page.locator("#assetVisuals small").first().innerText(),new RegExp("万 "+cur));
    const route=Number(await page.locator("#detailRoute").inputValue());
    const quotedStock=page.locator("#kpis .kpi").nth(route).locator("dl > div").filter({has:page.getByText("股票",{exact:true})}).locator("dd");
    const chartStock=page.locator("#assetVisuals .allocation .analytics-legend span").filter({hasText:"IBKR / 股票"}).locator("b");
    assert.equal((await chartStock.innerText()).split(" · ")[0],await quotedStock.innerText());
    await selectView(page,"cash");await page.locator("#cashRoute").selectOption("0");
    await verifyCashYear(page);await page.locator("#cashRoute").selectOption(String(route));await selectView(page,"compare");
  }
  const uplift=page.locator('[data-key="auuplift"]');
  await uplift.evaluate(el=>el.closest("details").open=true);
  const salary=page.locator("#auSalaryPreview");
  const expectedSalary=(123456+4321)*1.0339*1.25/testParameters.fx;
  assert.ok(Math.abs(Number(await salary.getAttribute("data-salary-aud"))-expectedSalary)<1e-6);
  assert.match(await salary.innerText(),/AUD \/ 年/);
  assert.match(await salary.innerText(),/预计税前年薪：.* NZD \/ 年/);
  await uplift.fill("40");
  assert.ok(Math.abs(Number(await salary.getAttribute("data-salary-aud"))-expectedSalary*1.4/1.25)<1e-6);
  await uplift.fill("25");
  assert.ok(Math.abs(Number(await salary.getAttribute("data-salary-aud"))-expectedSalary)<1e-6);
   await selectView(page,"annual");
    // China assets use the same compact row structure and styling as stocks.
   const chinaRows=page.locator("#kpis dl > div").filter({has:page.locator("[data-china-value]")});
   assert.equal(await chinaRows.count(),4);
   for(const row of await chinaRows.all()){
     assert.deepEqual(await row.evaluate(el=>[...el.children].map(c=>c.tagName)),["DT","DD"]);
     assert.equal(await row.locator("dt").innerText(),"中国资产余值");
     const layout=await row.evaluate(el=>{
       const standard=el.parentElement.firstElementChild;
       const a=el.querySelector("dt").getBoundingClientRect(),b=el.querySelector("dd").getBoundingClientRect();return {sameClass:el.className===standard.className,sameDisplay:getComputedStyle(el).display===getComputedStyle(standard).display,samePadding:getComputedStyle(el).padding===getComputedStyle(standard).padding,singleRow:Math.abs(a.top-b.top)<2&&a.right<=b.left+1&&b.right<=el.getBoundingClientRect().right+1};
     });
     assert.deepEqual(layout,{sameClass:true,sameDisplay:true,samePadding:true,singleRow:true});
   }
  await selectView(page,"annual");
  assert.equal(await page.getByText("跨路线资产指标与五年对比",{exact:true}).count(),0);
  assert.equal(await page.getByText("查看每 5 年的数据",{exact:true}).count(),0);
  assert.match(await page.locator("#summaryUnit").innerText(),/万 USD/);
  assert.equal(await page.locator("#summaryChart svg polyline").count(),4);
  await selectView(page,"compare");const slider=page.locator("#chinaSaleSlider");
  await slider.evaluate(el=>{el.value="5";el.dispatchEvent(new Event("input",{bubbles:true}));});
  await selectView(page,"annual");await slideTo(page.locator("#snapshotYear"),5);
   assert.deepEqual(await page.locator("#kpis [data-china-value]").allTextContents(),Array(4).fill("0.0"));
  assert.equal(await page.locator("#kpis .china-status").count(),0);
  await selectView(page,"compare");await slider.evaluate(el=>{el.value="0";el.dispatchEvent(new Event("input",{bubbles:true}));});
   await selectView(page,"annual");await slideTo(page.locator("#snapshotYear"),10);
  await selectDisplayCurrency(page,"USD");
  await selectView(page,"compare");
  await setRealDisplay(page);
  await selectView(page,"cash");await slideTo(page.locator("#cashYear"),7);
  await selectView(page,"annual");await page.locator("#detailRoute").selectOption("3");await selectView(page,"compare");
  await page.locator("#themeToggle").click();
  await waitSaved(page,"theme","wuxia");
  await page.emulateMedia({colorScheme:"light"});
  assert.equal(await page.locator("html").getAttribute("data-theme"),"wuxia");
  await page.locator("#themeToggle").click();
  await waitSaved(page,"theme","dark");
  assert.match(await page.locator("#themeToggle").innerText(),/辐射/);
  await page.emulateMedia({colorScheme:"dark"});
  assert.equal(await page.locator("html").getAttribute("data-theme"),"dark");
  await page.locator("#themeToggle").click();
  await waitSaved(page,"theme","wuxia");
  await page.locator("#makeBaseline").click();
  const mainView={currency:"USD",snapshotYear:10,cashYear:7,detailRoute:3,real:true};
  await page.reload();await assertMain(page,mainView);
  assert.equal(await page.locator("html").getAttribute("data-theme"),"wuxia");
  assert.ok(Math.abs(Number(await page.locator('[data-key="base"]').inputValue())-123456)<1e-6);
  assert.ok(Math.abs(Number(await page.locator('[data-key="bonus"]').inputValue())-4321)<1e-6);
  const overview=await context.newPage();overview.on("pageerror",e=>errors.push(e.message));
  await overview.goto(base+"index.html");await ready(overview);await replay(overview);
  await overview.locator("#snapshotYear:enabled").waitFor();
  assert.equal(await overview.locator("#snapshotYear").inputValue(),"10");
  await slideTo(overview.locator("#snapshotYear"),5);await waitSaved(overview,"snapshotYear",5);
  await page.waitForFunction(()=>document.querySelector("#snapshotYear").value==="5");
   assert.equal(await overview.locator("#kpis article").count(),4);assert.equal(await overview.locator('nav a[href="./overview.html"]').count(),0);assert.equal(await overview.locator("#kpis [data-china-value]").count(),4);
   await overview.locator("#currency").selectOption("AUD");await waitSaved(overview,"currency","AUD");
   await page.waitForFunction(()=>document.querySelector("#currency").value==="AUD");
   assert.match(await overview.locator("#horizon").innerText(),/AUD/);
   assert.match(await page.locator("#cashVisuals small").first().innerText(),/AUD/);
   assert.match(await page.locator("#assetVisuals small").first().innerText(),/AUD/);
   await overview.locator("#currency").selectOption("USD");await waitSaved(overview,"currency","USD");
  await overview.reload();await dismissBoot(overview);await overview.locator("#snapshotYear:enabled").waitFor();assert.equal(await overview.locator("#snapshotYear").inputValue(),"5");
  assert.equal(await overview.locator("#real").isChecked(),true);
  const realTotal=await overview.locator("#kpis .kpi strong").first().innerText();
  await overview.locator("#real").uncheck();await waitSaved(overview,"real",false);
  await page.waitForFunction(()=>!document.querySelector("#real").checked);
  const nominalTotal=await overview.locator("#kpis .kpi strong").first().innerText();
  const numeric=s=>Number.parseFloat(s.replaceAll(",",""));
  assert.ok(Math.abs(numeric(nominalTotal)-numeric(realTotal)*1.02**5)<=0.11,`${nominalTotal} vs ${realTotal}`);
  const fi=await context.newPage();fi.on("pageerror",e=>errors.push(e.message));
  await fi.goto(base+"retirement.html");await fi.locator("#fiFields [data-key=fiRoute]").waitFor();await replay(fi);
  await fi.locator('[data-key="fiRoute"]').selectOption("0");
  await fi.locator('[data-key="fiWorkYears"]').fill("10");
  await fi.locator('[data-key="fiYears"]').fill("7");
  await fi.locator('[data-key="fiLife"]').fill("1500");
  assert.equal(await fi.locator("#fiFields [data-key]").count(),4);
  assert.ok(await fi.locator("#fiFields").evaluate(el=>el.getBoundingClientRect().bottom<=document.querySelector("#fiCompareChart").getBoundingClientRect().top));
  assert.equal(await fi.locator("#fiSnapshotYear").inputValue(),"5");assert.equal(await fi.locator("#fiCurrency").inputValue(),"USD");
  assert.match(await fi.locator("#fiSnapshot").innerText(),/第 5 年.*工作阶段/);
  const fiSlider=fi.getByRole("slider",{name:"对比年份"});
  await checkLineColors(fi.locator("#fiCompareChart svg"));
  await checkLineColors(fi.locator('#fiTaxComparison svg[aria-label="累计投资税走势"]'));
  const assertRetirementCharts=await rememberChartNodes(fi,"#fiCompareChart, #fiChart, #fiVisuals, #fiTaxComparison");
  assert.equal(await fiSlider.getAttribute("max"),"12");
  await fiSlider.press("Home");assert.match(await fi.locator("#fiSnapshot").innerText(),/当前.*工作阶段/);
  assert.match(await fi.locator("#fiTaxComparison h3").first().innerText(),/第 0 年/);
  const zeroTax=await fi.locator('#fiTaxComparison svg[aria-label="各路径累计税费"]').locator("..").evaluate(el=>JSON.parse(el.dataset.scrub));
  assert.ok(zeroTax.points.every(p=>p[2].every(([,v])=>v===0)));
  await slideTo(fiSlider,7);await waitSaved(fi,"snapshotYear",7);
  // Work-year 7 is visible on the absolute timeline, not clamped to the resignation origin.
  for(const selector of ["#fiCompareChart","#fiChart","#fiVisuals"]){
   const data=await fi.locator(selector+" [data-scrub]").evaluate(el=>JSON.parse(el.dataset.scrub));
   assert.equal(data.points.length,18);
   assert.equal(await fi.locator(selector+" svg[role=slider]").getAttribute("aria-valuenow"),"7");
   assert.match(data.points[7][1],/7/);
  }
  assert.match(await fi.locator("#fiSnapshot").innerText(),/第 7 年.*工作阶段/);assert.match(await fi.locator("#fiTaxComparison h3").first().innerText(),/第 7 年/);
  await page.waitForFunction(()=>document.querySelector("#snapshotYear").value==="7");
  await slideTo(fiSlider,10);await waitSaved(fi,"snapshotYear",10);
  const comparePosition=await fi.locator("#fiCompareChart").evaluate(el=>{
    const data=JSON.parse(el.querySelector("[data-scrub]").dataset.scrub);
    const x=Number(el.querySelector("circle[data-snapshot-marker]").getAttribute("cx"));
    return {x,selected:data.points[10][0],start:data.points[0][0]};
  });
  assert.ok(comparePosition.x>comparePosition.start);
  assert.ok(Math.abs(comparePosition.x-comparePosition.selected)<1);
  await assertRetirementCharts();
  assert.match(await fi.locator("#fiTaxComparison h3").first().innerText(),/第 10 年/);
  const fiTax=fi.getByRole("slider",{name:"累计投资税走势"});
  await fiTax.press("End");assert.match(await fiTax.getAttribute("aria-valuetext"),/17年.*A.*B.*C.*D/);
  assert.equal(await fi.locator("#fiChart circle").first().getAttribute("visibility"),"visible");
  await page.waitForFunction(()=>document.querySelector("#snapshotYear").value==="10");await overview.waitForFunction(()=>document.querySelector("#snapshotYear").value==="10");
  await fi.locator("#fiCurrency").selectOption("RMB");
  await page.waitForFunction(()=>document.querySelector("#currency").value==="RMB");await overview.waitForFunction(()=>document.querySelector("#currency").value==="RMB");
  assert.equal(await fi.locator("#fiReal").isChecked(),false);
  assert.match(await fi.locator("#fiTaxComparison").innerText(),/万 RMB/);assert.match(await fi.locator("#fiChartUnit").innerText(),/万 RMB/);assert.equal(await fi.locator("#fiVisuals svg").count(),1);assert.deepEqual(await fi.locator("#fiVisuals .analytic-card h3").allTextContents(),["资金缺口与可动用资产"]);assert.match(await fi.locator("#fiPeriod").innerText(),/辞职首月：卖出股票.*股息.*Super 养老金/);assert.doesNotMatch(await fi.locator("#fiVisuals").innerHTML(),/NaN|Infinity|undefined/);
  assert.equal(await fi.locator("#fiTable,section:has(#fiVisuals) table").count(),0);assert.match(await fi.locator("#fiVisuals").innerText(),/万 RMB/);
  assert.match(await page.locator("#cashVisuals small").nth(1).innerText(),/RMB/);
   await fi.locator("#fiReal").check();await waitSaved(fi,"real",true);
   await overview.waitForFunction(()=>document.querySelector("#real").checked);
   await page.waitForFunction(()=>document.querySelector("#real").checked);
  await fi.reload();await dismissBoot(fi);await fi.locator("#fiFields [data-key=fiRoute]").waitFor();
  assert.equal(await fi.locator("#fiCurrency").inputValue(),"RMB");assert.ok(Math.abs(Number(await fi.locator('[data-key="fiLife"]').inputValue())-1500)<1e-6);
  assert.equal(await fi.locator("#fiReal").isChecked(),true);
  assert.equal(await fi.locator('[data-key="fiYears"]').inputValue(),"7");
  const finalView={...mainView,currency:"RMB",snapshotYear:10};
  await page.reload();await assertMain(page,finalView);
  const downloadPromise=page.waitForEvent("download");
  await page.locator("#saveParameters").click();
  const download=await downloadPromise;
  assert.equal(download.suggestedFilename(),"wealth_settings.json");
  const backup=JSON.parse(await readFile(await download.path(),"utf8"));
  assert.equal(backup.kind,"wealth-calculator-backup");assert.equal(backup.version,2);
  assert.equal(backup.parameters.fiYears,7);assert.equal(backup.parameters.fiLife,1500);
  assert.equal(backup.views.overviewYear,10);assert.equal(backup.views.snapshotYear,10);assert.equal(backup.views.currency,"RMB");assert.equal(backup.views.fiCurrency,"RMB");assert.equal(backup.views.fiReal,true);
  assert.equal(backup.baselineViews.currency,"USD");assert.equal(backup.baselineViews.theme,"wuxia");
  assert.equal(backup.views.theme,"wuxia");assert.deepEqual(await saved(page),backup);

  const fresh=await browser.newContext({...mobile});
  await fresh.addInitScript(()=>{const original=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(new Error("deterministic FX offline fixture")):original(url,...args);});
  const imported=await fresh.newPage();imported.on("pageerror",e=>errors.push(e.message));
  await imported.goto(base);await ready(imported);
  assert.ok(await imported.locator("#fields [data-key]").evaluateAll(xs=>xs.every(x=>x.value===({years:"30",start:String(new Date().getFullYear())}[x.dataset.key]??""))));assert.equal(await imported.locator("#kpis article").count(),0);
  await upload(imported,backup);
  await imported.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.parameters?.fiYears===7,key);
  await assertMain(imported,finalView);
  assert.ok(Math.abs(Number(await imported.locator('[data-key="base"]').inputValue())-123456)<1e-6);
  assert.deepEqual(await saved(imported),backup);
  assert.equal(await imported.locator("html").getAttribute("data-theme"),"wuxia");
  await upload(imported,{...backup,views:{...backup.views,theme:"light"},baselineViews:{...backup.baselineViews,theme:"system"}});
  await waitSaved(imported,"theme","dark");
  assert.equal((await saved(imported)).baselineViews.theme,"dark");
  assert.deepEqual((await saved(imported)).parameters,backup.parameters);
  assert.equal(await imported.locator("html").getAttribute("data-theme"),"dark");
  await upload(imported,backup);
  await waitSaved(imported,"theme","wuxia");
  const copyOverview=await fresh.newPage();await copyOverview.goto(base+"overview.html");assert.equal(await copyOverview.locator('nav a[href="./overview.html"]').count(),0);await copyOverview.locator("#snapshotYear:enabled").waitFor();assert.equal(await copyOverview.locator("#snapshotYear").inputValue(),"10");
  const copyFi=await fresh.newPage();await copyFi.goto(base+"retirement.html");await copyFi.locator("#fiFields [data-key=fiRoute]").waitFor();assert.equal(await copyFi.locator("#fiCurrency").inputValue(),"RMB");assert.equal(await copyFi.locator("#fiReal").isChecked(),true);assert.equal(await copyFi.locator('[data-key="fiYears"]').inputValue(),"7");
  await upload(imported,{...backup,views:{...backup.views,real:"invalid"}});
  await imported.locator("#inputStatus").waitFor({state:"visible"});
  assert.deepEqual(await saved(imported),backup);
  await selectDisplayCurrency(imported,"AUD");
  await imported.locator("#reset").click();
  await assertMain(imported,mainView);
  assert.equal((await saved(imported)).parameters.fiYears,backup.baseline.fiYears);
  assert.deepEqual((await saved(imported)).views,backup.baselineViews);
  // Test actual retirement-chart points against the engine across the age-60 release.
  await upload(imported,{...testParameters,fiRoute:2,fiWorkYears:0,fiYears:2,fiLife:1000,currentAge:59,
    move:0,sellAU:0,home:0,loan:0,ks:0,stock:100000,ausuper:3000000,base:0,bonus:0,gift:0,
    auRent:0,fx:1,return:4,pensionReturn:4,dividendYield:2,superDividendYield:4});
  await copyFi.bringToFront();await copyFi.reload();await dismissBoot(copyFi);
  const graph=copyFi.getByRole("slider",{name:"资金缺口与可动用资产"});
  await graph.waitFor();
  const state=await saved(copyFi);
  const {calculationReadiness}=await import("./site/parameters.mjs");
  const {simulateRetirement}=await import("./site/model.mjs");
  const {moneyScale}=await import("./site/view.mjs");
  const p=calculationReadiness(state.parameters,{retirement:true}).parameters;
  const ledger=simulateRetirement(p).months;
  const scale=moneyScale(state.parameters,state.views.currency,state.views.real);
  assert.equal(ledger.length,24);
  assert.ok(ledger[0].superTax>0&&ledger[12].superTax>0&&ledger[12].superTax<ledger[0].superTax);
  assert.equal(ledger[0].superPension,0);assert.ok(ledger[12].superPension>0);
  assert.ok(ledger.some(m=>m.div296>0),"fixture must exercise an annual Division 296 charge");
  const first=ledger[0],round=new Intl.NumberFormat("zh-CN",{minimumFractionDigits:1,maximumFractionDigits:1});
  const fmtMonth=v=>round.format(scale(v,first.year));
  assert.ok((await copyFi.locator("#fiPeriod").innerText()).includes("Super 实际投资税 "+fmtMonth(first.superTax+first.div296)));
  assert.ok((await copyFi.locator("#fiPeriod").innerText()).includes("IBKR 投资税 "+fmtMonth(first.ibkrTax)));
  assert.equal(await copyFi.getByRole("slider",{name:"退休每月收入、售股与投资税"}).count(),0);
  await graph.press("Home");assert.match(await graph.getAttribute("aria-valuetext"),/未融资缺口/);
  const inspected=await graph.getAttribute("aria-valuetext");
  await copyFi.evaluate(key=>{
    // These are real redraw paths; no model data changed.
    window.dispatchEvent(new Event("resize"));
    window.dispatchEvent(new StorageEvent("storage",{key}));
  },key);
  assert.equal(await graph.getAttribute("aria-valuenow"),"0");
  assert.equal(await graph.getAttribute("aria-valuetext"),inspected);
  assert.equal(await graph.locator("..").locator(".plot-scrub-tip").isVisible(),true);
  // A genuine cross-tab data change refreshes the values without losing the
  // active keyboard cursor; restoring the display preference must also work.
  const alternate=state.views.currency==="NZD"?"USD":"NZD";
  await copyFi.evaluate(([key,alternate])=>{
   const changed=JSON.parse(localStorage.getItem(key));
   changed.views.currency=alternate;changed.views.fiCurrency=alternate;
   localStorage.setItem(key,JSON.stringify(changed));
   window.dispatchEvent(new StorageEvent("storage",{key}));
  },[key,alternate]);
  assert.equal(await graph.getAttribute("aria-valuenow"),"0");
  assert.match(await graph.getAttribute("aria-valuetext"),new RegExp(alternate));
  assert.equal(await graph.locator("..").locator(".plot-scrub-tip").isVisible(),true);
  await copyFi.evaluate(([key,views])=>{
   const changed=JSON.parse(localStorage.getItem(key));changed.views=views;
   localStorage.setItem(key,JSON.stringify(changed));window.dispatchEvent(new StorageEvent("storage",{key}));
  },[key,state.views]);
  assert.equal(await graph.getAttribute("aria-valuenow"),"0");
  const compare=copyFi.getByRole("slider",{name:"财务自由四条路线长期净资产"});
  assert.equal(await compare.locator("polyline").count(),4);
  const comparison=await compare.locator("..").evaluate(el=>JSON.parse(el.dataset.scrub).points);
  assert.equal(comparison.length,3);
  for(const [i,id] of ["A","B","C","D"].entries()){
    const run=simulateRetirement({...p,fiRoute:i});
    for(const [y,row] of run.annual.entries()){
      assert.ok(Math.abs(Object.fromEntries(comparison[y][2])[id]-scale(row.total,y+run.workYears,10000))<1e-7);
    }
  }
  await compare.press("End");assert.match(await compare.getAttribute("aria-valuetext"),/第 2 年.*A.*B.*C.*D/);
  const liquidPlot=copyFi.getByRole("slider",{name:"净资产和可动用资产走势"});
  const liquidPoints=await liquidPlot.locator("..").evaluate(el=>JSON.parse(el.dataset.scrub).points);
  const selectedRun=simulateRetirement(p);
  assert.equal(selectedRun.annual[0].liquid,selectedRun.annual[0].stock);
  assert.ok(selectedRun.annual[1].liquid>selectedRun.annual[1].stock);
  for(const [y,row] of selectedRun.annual.entries())assert.ok(Math.abs(Object.fromEntries(liquidPoints[y][2])["可动用资产"]-scale(row.liquid,y+selectedRun.workYears,10000))<1e-7);

  assert.equal(await copyFi.locator("#fiCompareChart").evaluate(el=>el.getBoundingClientRect().top<document.querySelector("#fiCards").getBoundingClientRect().top),true);
  // An independent fictional NZ profile: savings are counted and drawn at 65.
  await upload(imported,{...testParameters,fiRoute:0,fiWorkYears:0,fiYears:2,fiLife:710,currentAge:64,
    home:0,loan:0,ks:29000,stock:1200,ausuper:0,base:0,bonus:0,gift:0,other:0,
    rentIn:0,holdingCost:0,return:0,pensionReturn:0,dividendYield:0,superDividendYield:0});
  await imported.waitForFunction(k=>{const p=JSON.parse(localStorage.getItem(k))?.parameters;return p?.fiRoute===0&&p.currentAge===64&&p.ks===29000;},key);
  await copyFi.bringToFront();await copyFi.reload();await dismissBoot(copyFi);
  await graph.waitFor();
  const kiwiState=await saved(copyFi);
  const kiwiRun=simulateRetirement(calculationReadiness(kiwiState.parameters,{retirement:true}).parameters);
  assert.equal(kiwiRun.months.length,24);
  assert.equal(kiwiRun.months[11].kiwiPension,0);
  assert.ok(kiwiRun.months[12].kiwiPension>0);
  assert.equal(kiwiRun.months[12].withdrawal,0);
  assert.equal(await copyFi.getByRole("slider",{name:"退休每月收入、售股与投资税"}).count(),0);
  const kiwiWealth=await liquidPlot.locator("..").evaluate(el=>JSON.parse(el.dataset.scrub).points);
  assert.ok(Object.fromEntries(kiwiWealth[1][2])["可动用资产"]>Object.fromEntries(kiwiWealth[0][2])["可动用资产"]);



  assert.deepEqual(errors,[]);
 }finally{await browser?.close();await new Promise(r=>server.close(r));}
});

test("offline: first online visit caches every tab, offline reload and fresh navigation work with JSON and calculations",{timeout:120000},async()=>{
 const server=createServer(async(req,res)=>{
  try{
   // Exercise the actual GitHub Pages subdirectory scope.
   const url=new URL(req.url,"http://localhost");
   if(!url.pathname.startsWith("/wealth-calculator/")){res.writeHead(404);res.end();return;}
   const relative=url.pathname.slice("/wealth-calculator/".length)||"index.html";
   const path=resolve(root,relative);
   if(!path.startsWith(root+sep)){res.writeHead(403);res.end();return;}
   const body=await readFile(path);
   res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"});res.end(body);
  }catch{res.writeHead(404);res.end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser;
 try{
  browser=await browserType.launch(launchOptions);
  const port=server.address().port;
  const base="http://127.0.0.1:"+port+"/wealth-calculator/";
  const context=await browser.newContext({...mobile,acceptDownloads:true});
  // Intercept only public FX requests; the page assets still use the real origin/SW.
  await context.addInitScript(()=>{
    const original=window.fetch;
    window.fetch=(url,...args)=>{
      if(!String(url).startsWith("https://api.frankfurter.dev/"))return original(url,...args);
      localStorage.setItem("test-fx-count",String(Number(localStorage.getItem("test-fx-count")||0)+1));
      const mode=localStorage.getItem("test-fx-scenario");
      if(mode==="off")return Promise.reject(new Error("FX unavailable"));
      const rates=mode==="next"?[.8,3.8,.5]:[1/1.1049,4.2049,.6049];
      const date=mode==="next"?"2026-12-01":"2026-11-30";
      return Promise.resolve(new Response(JSON.stringify(["AUD","CNY","USD"].map((quote,i)=>({base:"NZD",quote,rate:rates[i],date}))),{status:200,headers:{"Content-Type":"application/json"}}));
    };
  });
  let page=await context.newPage();const errors=[];
  page.on("pageerror",e=>errors.push({name:e.name,message:e.message,stack:e.stack,url:page.url()}));
  await page.goto(base);await ready(page);
  await page.locator('#fxStatus[data-fx-state="live"]').waitFor({state:"attached"});
  assert.equal(await page.locator("#fxHeading").innerText(),"最新汇率");
  assert.equal(await page.title(),"澳新复利计算器");
  assert.equal(await page.locator("h1").innerText(),"澳新复利计算器");
  assert.ok((await page.locator("[data-fx-rate]").allTextContents()).every(v=>/^\d+\.\d{2}$/.test(v)));
  assert.equal(await page.locator("[data-fx-rate]").count(),4);
  assert.equal(await page.locator('[data-key="fx"],[data-key="rmbfx"],[data-key="usdfx"]').count(),0);
  assert.equal(await page.locator('[data-fx-rate="USD"]').innerText(),"0.60");
  await upload(page,testParameters);await page.locator("#kpis article").first().waitFor({state:"attached"});
  const rounded=(await saved(page)).parameters;
  assert.deepEqual([rounded.fx,rounded.rmbfx,rounded.usdfx],[1.1,4.2,.6]);
  assert.equal(await page.locator("#parameters #baseCurrency").inputValue(),"NZD");
  assert.equal(await page.locator(".controls #baseCurrency").count(),0);
  let stock=page.locator('[data-key="stock"]'),apt=page.locator('[data-key="auLife"]');
  const oldStock=await stock.inputValue(),oldApt=await apt.inputValue();
  await selectDisplayCurrency(page,"USD");
  assert.equal(await stock.inputValue(),oldStock);
  await page.evaluate(()=>localStorage.setItem("test-fx-scenario","next"));
  await page.reload();await ready(page);
  await page.locator('#fxStatus[data-fx-state="cached"]').waitFor({state:"attached"});
  assert.match(await page.locator("#fxStatus").innerText(),/2026-11-30/);
  assert.equal(await page.evaluate(()=>localStorage.getItem("test-fx-count")),"1");
  await selectView(page,"annual");await page.locator("#assetVisuals svg").first().waitFor();
  await page.locator('#fxStatus[data-fx-state="cached"]').waitFor({state:"attached"});
  assert.equal(await page.locator('[data-fx-rate="USD"]').innerText(),"0.60");
  await page.locator('nav a[href="./retirement.html"]').click();
  assert.deepEqual(await page.locator("nav.page-tabs a").allTextContents(),["年度资产构成","现金流","财务自由","参数修改"]);
  await page.locator("#fiCards article").first().waitFor();
  assert.equal(await page.locator("[data-fx-rate]").count(),4);
  await page.evaluate(()=>window.dispatchEvent(new Event("online")));
  await page.locator('nav a[href="./index.html"]').click();await ready(page);
  assert.equal(await page.evaluate(()=>localStorage.getItem("test-fx-count")),"1");
  assert.equal(await stock.inputValue(),oldStock);
  // Only genuinely closing the page and opening a new top-level context refreshes.
  await page.close();
  page=await context.newPage();page.on("pageerror",e=>errors.push({name:e.name,message:e.message,stack:e.stack,url:page.url()}));
  // Locators from the old Page must be recreated.
  await page.goto(base);await ready(page);
  await page.locator('#fxStatus[data-fx-state="live"]').waitFor({state:"attached"});
  assert.equal(await page.evaluate(()=>localStorage.getItem("test-fx-count")),"2");
  assert.equal(await page.locator('[data-fx-rate="USD"]').innerText(),"0.50");
  stock=page.locator('[data-key="stock"]');apt=page.locator('[data-key="auLife"]');
  assert.match(await page.locator("#fxStatus").innerText(),/2026-12-01/);
  assert.equal(await stock.inputValue(),oldStock);
  await selectDisplayCurrency(page,"NZD");
  assert.equal(await stock.inputValue(),oldStock);assert.equal(await apt.inputValue(),oldApt);
  await selectView(page,"annual");await page.locator("#assetVisuals svg").first().waitFor();
  assert.equal(await page.locator("#baseCurrency").isVisible(),false);
  await selectView(page,"compare");await ready(page);
  const resultBeforeBase=await page.locator("#kpis").textContent();
  const allInputs=()=>page.locator("#fields [data-key]").evaluateAll(xs=>Object.fromEntries(xs.map(el=>[el.dataset.key,el.value])));
  const inputsBeforeBase=await allInputs();
  await page.locator("#parameters #baseCurrency").selectOption("AUD");
  assert.equal(await page.locator("#baseCurrency").inputValue(),"AUD");
  assert.equal(await page.locator("#currency").inputValue(),"NZD");
  assert.notEqual(await page.locator("#kpis").textContent(),resultBeforeBase);
  assert.deepEqual(await allInputs(),inputsBeforeBase);
  for(const currency of ["RMB","USD","NZD","AUD"]){
    await page.locator("#parameters #baseCurrency").selectOption(currency);
    assert.deepEqual(await allInputs(),inputsBeforeBase);
    assert.equal(await page.locator("#currency").inputValue(),"NZD");
    assert.doesNotMatch(await page.locator("#fields").textContent(),/原币等值/);
    assert.equal(await page.locator("#fields .money-input-help:not([hidden])").count(),0);
    for(const key of ["stock","cash","ks","ausuper","home","loan","base","bonus","auLife","gift","chinaAsset"])
      assert.match(await page.locator(`[data-key="${key}"]`).locator("..").locator(".field-label").textContent(),new RegExp(currency));
  }
  assert.equal((await saved(page)).parameters.stock,Number(oldStock)*1.25);
  assert.equal((await saved(page)).parameters.aptPrice,390000);
  assert.equal(await stock.inputValue(),oldStock);
  assert.equal(await apt.inputValue(),oldApt);
  assert.equal(await page.locator("#fxBaseLabel").innerText(),"1 AUD 等于");
  await selectView(page,"annual");await page.locator("#assetVisuals svg").first().waitFor();
  assert.equal(await page.locator("#baseCurrency").isVisible(),false);
  assert.equal(await page.locator("#fxBaseLabel").innerText(),"1 AUD 等于");
  await selectView(page,"compare");await ready(page);
  await selectDisplayCurrency(page,"AUD");
  assert.equal(await stock.inputValue(),oldStock);
  assert.equal(await page.evaluate(()=>localStorage.getItem("test-fx-count")),"2");
  try{await page.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:20000});}catch(e){
   console.error("Offline readiness diagnostics",await page.evaluate(async()=>({
    status:document.querySelector("#offlineStatus")?.textContent,
    release:document.querySelector('meta[name="release"]')?.content,
    controller:navigator.serviceWorker?.controller?.scriptURL,
    registrations:await Promise.all((await navigator.serviceWorker.getRegistrations()).map(async r=>({scope:r.scope,active:r.active?.scriptURL,activeState:r.active?.state,waiting:r.waiting?.scriptURL,installing:r.installing?.scriptURL}))),
    caches:await Promise.all((await caches.keys()).map(async k=>({key:k,files:(await (await caches.open(k)).keys()).map(r=>r.url)})))
   })));
   throw e;
  }
  await page.locator('[data-key="years"]').fill("12");
  await selectDisplayCurrency(page,"USD");
  assert.equal(await stock.inputValue(),oldStock);
  const before=await page.locator("#kpis").textContent();
  // A visual-only theme must not mutate inputs, rendered values or require network.
  const paramsBefore=(await saved(page)).parameters;
  for(let i=0;i<2&&(await page.locator("html").getAttribute("data-theme"))!=="wuxia";i++)await page.locator("#themeToggle").click();
  await waitSaved(page,"theme","wuxia");
  assert.deepEqual((await saved(page)).parameters,paramsBefore);
  assert.equal(await page.locator("#kpis").textContent(),before);
  // Playwright #42775: WebKit's offline emulation rejects even literal SW navigation responses.
  // Disconnect the actual origin for both engines; Chromium additionally disables its network.
  // No interception or mocked success responses: any network-dependent resource must fail.
  await page.evaluate(()=>localStorage.setItem("test-fx-scenario","off"));
  const stopped=new Promise(r=>server.close(r));server.closeAllConnections();await stopped;
  assert.equal(server.listening,false);
  if(browserType===chromium)await context.setOffline(true);
  const offlineStatus=async p=>{
   await p.locator('#offlineStatus[data-ready="true"]').waitFor({timeout:10000});
   await p.waitForFunction(()=>document.querySelector("#offlineStatus").textContent.includes("离线模式"),{},{timeout:10000});
  };
  await page.reload();await ready(page);
  await page.locator("#kpis article").first().waitFor({state:"attached"});
  await offlineStatus(page);
  await page.locator('#offlineStatus[data-ready="true"]').waitFor();
  assert.match(await page.locator("#offlineStatus").innerText(),/离线模式/);
  assert.equal(await page.locator("#currency").inputValue(),"USD");
  assert.equal(await page.locator("#kpis").textContent(),before);
  assert.equal(await page.locator("html").getAttribute("data-theme"),"wuxia");
  await page.locator('#fxStatus[data-fx-state="cached"]').waitFor({state:"attached"});
  assert.match(await page.locator("#fxStatus").innerText(),/2026-12-01/);
  assert.equal(await page.locator("#baseCurrency").inputValue(),"AUD");
  await page.locator('[data-key="years"]').fill("15");
  assert.notEqual(await page.locator("#kpis").textContent(),before);
  const downloadPromise=page.waitForEvent("download");await page.locator("#saveParameters").click();
  const download=await downloadPromise,backup=JSON.parse(await readFile(await download.path(),"utf8"));
  assert.equal(backup.parameters.years,15);
  await upload(page,{...backup,parameters:{...backup.parameters,years:20}});
  await page.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.parameters?.years===20,key);
  // Reproduce the real regression: click actual links, not just direct goto().
  // Cross-page transitions plus internal asset/cash tabs.
  async function nav(file,content){
   await page.locator('nav a[href="./'+file+'"]').click({timeout:8000});
   await page.waitForURL(u=>u.pathname.endsWith("/"+file),{timeout:8000});
   await page.locator(content).first().waitFor({timeout:8000});
   await offlineStatus(page);
   assert.ok((await page.title()).includes("澳新复利计算器"));
   assert.match(await page.locator("#offlineStatus").innerText(),/离线模式/);
   await page.waitForLoadState("load",{timeout:8000});
   const boot=page.locator(".pip-startup");await boot.waitFor({state:"attached"});
   assert.equal(await boot.getAttribute("data-replays"),"0","Internal tab navigation must not play boot");
   assert.equal(await boot.isVisible(),false);
  }
  await selectView(page,"annual");assert.equal(await page.locator("#assetVisuals svg").count(),4);
  await nav("retirement.html","#fiCards article");assert.equal(await page.locator("html").getAttribute("data-theme"),"wuxia");
  assert.equal(await page.locator("#baseCurrency").isVisible(),false);
  assert.equal(await page.locator("#fxBaseLabel").innerText(),"1 AUD 等于");
  assert.equal((await saved(page)).views.baseCurrency,"AUD");
  assert.doesNotMatch(await page.locator("#fiFields").textContent(),/原币等值/);
  const fiNative=(await saved(page)).parameters.fiLife;
  const fiInput=page.locator('[data-key="fiLife"]');
  assert.ok(Math.abs(Number(await fiInput.inputValue())-fiNative*.8)<.051);
  await page.locator("#fiCurrency").selectOption("RMB");
  assert.ok(Math.abs(Number(await fiInput.inputValue())-fiNative*.8)<.051);
  assert.match(await page.locator("#fiChartUnit").innerText(),/RMB/);
  await page.locator("#fiCurrency").selectOption("USD");
  await page.locator('[data-key="fiYears"]').fill("7");assert.match(await page.locator("#fiPeriod").innerText(),/第 7 年/);
  await nav("index.html","#kpis article");await ready(page);
  assert.equal(await page.locator('[data-key="years"]').inputValue(),"20");
  await nav("retirement.html","#fiCards article");assert.equal(await page.locator('[data-key="fiYears"]').inputValue(),"7");
  await nav("index.html","#kpis article");await ready(page);
  // Browser history and direct URLs with cache-busting parameters work as well.
  await page.goBack();await page.locator("#fiCards article").first().waitFor();
  await page.locator(".pip-startup").waitFor({state:"attached"});
  assert.equal(await page.locator(".pip-startup").isVisible(),false,"History back must not replay");
  await page.goForward();await ready(page);
  assert.equal(await page.locator(".pip-startup").getAttribute("data-replays"),"0","History forward must not replay");
  await selectView(page,"cash");await slideTo(page.locator("#cashYear"),2);await selectDisplayCurrency(page,"RMB");assert.match(await page.locator("#cashVisuals small").first().innerText(),/RMB/);await selectView(page,"annual");assert.match(await page.locator("#assetVisuals small").first().innerText(),/RMB/);await selectView(page,"sensitivity");await page.locator("#sensitivityResults .heat-cell").first().waitFor();assert.match(await page.locator("#sensitivityResults").innerText(),/RMB/);await page.goBack();await page.locator("#annual").waitFor();await page.goBack();await page.locator("#cash").waitFor();await page.goForward();await page.locator("#annual").waitFor();await page.goForward();await page.locator("#sensitivity").waitFor();await page.reload();await ready(page);assert.equal(await page.locator("#sensitivity").isVisible(),true);await page.locator("#sensitivityResults .heat-cell").first().waitFor();assert.equal(await page.locator("#currency").inputValue(),"RMB");
  // Trigger discovery and immediately close the document; no abandoned page promises.
  await page.evaluate(()=>window.dispatchEvent(new Event("online")));
  await page.close();
  const reopened=await context.newPage();
  await reopened.goto(base+"overview.html?v=offline&refresh=123");await reopened.locator("#kpis .kpi").first().waitFor();assert.equal(await reopened.locator('nav a[href="./overview.html"]').count(),0);
  const reopenedBoot=reopened.locator(".pip-startup");await reopenedBoot.waitFor({state:"visible"});
  assert.equal(await reopenedBoot.getAttribute("data-replays"),"1","Closing and reopening in a new session plays once, even offline");
  await dismissBoot(reopened);
  await reopened.goto(base+"?v=offline");await ready(reopened);
  assert.equal(await reopened.locator('[data-key="years"]').inputValue(),"20");
  assert.equal(server.listening,false);
  await new Promise(r=>server.listen(port,"127.0.0.1",r));
  if(browserType===chromium)await context.setOffline(false);
  await reopened.evaluate(()=>window.dispatchEvent(new Event("online")));
  await reopened.waitForFunction(()=>document.querySelector("#offlineStatus").textContent.includes("离线缓存已就绪"));
  assert.equal(await reopened.locator("#checkUpdate,#releaseStatus").count(),0);
  assert.equal(await reopened.locator("#updatePopup").isVisible(),false);
  assert.deepEqual(errors,[]);
 }finally{await browser?.close();await new Promise(r=>server.close(r));}
});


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
  await page.locator('nav a[href="./index.html"]').click();await ready(page);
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
  assert.equal(await nextPage.locator(".pip-startup").getAttribute("data-replays"),"0");
  assert.equal(await nextPage.locator("#updatePopup").isVisible(),false);
  await reopened.close();
  assert.equal(await nextPage.locator("#inputCurrency").count(),0);
  assert.equal(await nextPage.locator("#parameters #baseCurrency").count(),1);
  assert.equal(await nextPage.locator(".controls #baseCurrency").count(),0);
  assert.equal(await nextPage.locator("#currency").count(),1);
  await selectView(nextPage,"annual");assert.equal(await nextPage.locator("#currency").count(),1);assert.equal(await nextPage.locator("#baseCurrency").isVisible(),false);
  await nextPage.locator('nav a[href="./retirement.html"]').click();
  await nextPage.locator("#fiCards article").first().waitFor();
  assert.equal(await nextPage.locator("#fiCurrency").count(),1);
  assert.equal(await nextPage.locator("#baseCurrency").count(),0);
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
  await upload(page,{...testParameters,years:2});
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


test("editable CPI and streamlined retirement controls",{timeout:90000},async()=>{
 const server=createServer(async(req,res)=>{
  try{const u=new URL(req.url,"http://localhost"),path=resolve(root,"."+(u.pathname==="/" ? "/index.html":u.pathname));
   if(!path.startsWith(root+sep)){res.writeHead(403).end();return;}
   const body=await readFile(path);res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"}).end(body);
  }catch{res.writeHead(404).end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));let browser;
 try{
  browser=await browserType.launch(launchOptions);
  const context=await browser.newContext(mobile),p=await context.newPage(),errors=[];
  p.on("pageerror",e=>errors.push(e.message));
  await context.addInitScript(()=>{const f=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("mock FX")):f(url,...args);});
  await p.goto("http://127.0.0.1:"+server.address().port+"/");await ready(p);
  await upload(p,{...simple,years:3,home:100000,stock:10000,housegrowth:0,fiRoute:0,move:8,sellNZ:4,sellAU:8,fiWorkYears:1,fiYears:3,fiLife:500,inflation:null});
  await p.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.parameters.home===100000,key);
  const input=p.locator('[data-key="inflation"]');
  const group=input.locator("xpath=ancestor::details[1]");
  if(!await group.evaluate(el=>el.open))await group.locator("summary").first().click();
  assert.equal(await input.getAttribute("placeholder"),"2");
  await input.fill("5");await input.blur();
  assert.equal((await saved(p)).parameters.inflation,5);
  await selectView(p,"annual");
  await p.locator("#real").check();
  const number=Number((await p.locator("#kpis article strong").first().textContent()).replaceAll(",",""));
  assert.ok(Math.abs(number-11/1.05**3)<=.051);
  assert.ok(await p.locator("#summaryChart [data-event-marker]").count()>0);
  assert.doesNotMatch(await p.locator("#summaryChart").innerHTML(),/还清房贷/); // No debt was present in this fixture.
  await p.locator("#taxComparison summary").click();assert.equal(await p.locator("#taxComparison table tbody tr").count(),4);
  await p.locator("#real").uncheck();
  await p.locator('nav a[href="./retirement.html"]').click();
  await p.waitForURL(u=>u.pathname.endsWith("retirement.html"));await dismissBoot(p);
  assert.equal(await p.locator('#fiVisuals svg[aria-label="退休每月收入、售股与投资税"]').count(),0);
  const {simulateRetirement}=await import("./site/model.mjs");
  const {calculationReadiness}=await import("./site/parameters.mjs");
  const retirement=simulateRetirement(calculationReadiness((await saved(p)).parameters,{retirement:true}).parameters);
  assert.equal(retirement.months[0].life+retirement.months[0].ownRent+retirement.months[0].propertyCost+retirement.months[0].mortgage,525);
  assert.equal(await p.locator("#decision-analysis").count(),0);
  assert.equal(await p.getByText("路线决策与盈亏平衡点",{exact:true}).count(),0);
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  const previous=await p.locator("#fiCards article strong").last().innerText();
  await p.locator('[data-key="fiLife"]').fill("600");
  await p.waitForFunction(k=>JSON.parse(localStorage.getItem(k))?.parameters.fiLife===600,key);
  assert.notEqual(await p.locator("#fiCards article strong").last().innerText(),previous);
  await p.reload();await dismissBoot(p);
  assert.equal(await p.locator("#decision-analysis").count(),0);
  assert.equal(await p.locator('[data-key="fiLife"]').inputValue(),"600");
  assert.deepEqual(errors,[]);
 }finally{await browser?.close();await new Promise(r=>server.close(r));}
});
