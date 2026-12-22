import {test} from "node:test";
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile,mkdir} from "node:fs/promises";
import {resolve,extname,sep} from "node:path";
import {chromium,webkit,devices} from "playwright";
import {fictional,simple,scenarios} from "./financial.mock.mjs";
import {calculationReadiness,viewDefaults} from "./site/parameters.mjs";
import {simulate,simulateRetirement,routeDefs} from "./site/model.mjs";

const browserType=process.env.WEALTH_BROWSER==="webkit"?webkit:chromium;
const {defaultBrowserType:ignored,...iphone}=devices["iPhone 13"],mobile=process.env.WEALTH_MOBILE==="1"?iphone:{};
const root=resolve("dist/wealth-calculator");
const mime={".html":"text/html; charset=utf-8",".mjs":"text/javascript; charset=utf-8",".js":"text/javascript; charset=utf-8",".css":"text/css; charset=utf-8",".json":"application/json"};
const settingsKey="ai-time-management:wealth-calculator:parameters";
const fmt=x=>Number(String(x).replaceAll(",",""));
const point=(data,i)=>Object.fromEntries(data.points[i][2]);
const close=(v,e,label,tolerance=1e-7)=>assert.ok(Number.isFinite(v)&&Math.abs(v-e)<=Math.max(tolerance,Math.abs(e)*2e-9),label+": "+v+" vs "+e);
const displayScale=(p,cur,real,v,y=0,unit=10000)=>v*({NZD:1,AUD:1/p.fx,RMB:p.rmbfx,USD:p.usdfx}[cur])/(real?1.02**y:1)/unit;
const data=async locator=>locator.evaluate(el=>JSON.parse(el.dataset.scrub));
const chart=async(page,scope,name)=>data(page.locator(scope).locator(`svg[aria-label="${name}"]`).locator(".."));
const taxes=[
 ["工资税及 ACC","tax"],["股票投资税（FIF / CGT / 股息）","ibkrTax"],["NZ 退休金投资税","nzPensionTax"],["AU Super 投资税","superTax"],
 ["AU Super 供款税","fundTax"],["Division 293","division293"],["Division 296","div296"]
];
// Reference calculations independent of the engine. All scenarios use invented numbers.
// No salaries, stock, balances, or other fields from the user's uploaded file.
const referenceCases=[
 ["manual: only AU routes have unfunded cash flow despite stock", {...simple,stock:12000,auLife:1000,nzLife:0,fx:1,years:1,fiYears:1},
  [0,1,2,3].map(i=>({total:i<2?12000:0,stock:12000,pension:0,property:0,short:i<2?0:12000,tax:0}))],
 ["manual: zero resources and fixed living expenses",{...simple,nzLife:500,auLife:500,fx:1,fiLife:500,years:1,fiYears:1},
  Array.from({length:4},()=>({total:-6000,stock:0,pension:0,property:0,short:6000,tax:0}))],
 ["manual: three zero-interest installments repay the mortgage",{...simple,home:50000,housegrowth:0,loan:1200,pay:500,freq:12,stock:10000,fx:1,years:1,fiYears:1},
  [58800,58800,58800,58800].map((total,i)=>({total,stock:i===0?8800:58800,pension:0,property:i===0?50000:0,short:0,tax:0}))],
 ["manual: 10% growth on a small zero-dividend portfolio",{...simple,stock:20000,return:10,fx:1,years:1,fiYears:1},
  Array.from({length:4},()=>({total:22000,stock:22000,pension:0,property:0,short:0,tax:0}))],
 ["manual: home falls 10% while sold house price is fixed at month zero",{...simple,home:100000,stock:30000,housegrowth:-10,fx:1,years:1,fiYears:1},
  [120000,130000,130000,130000].map((total,i)=>({total,stock:i===0?30000:130000,pension:0,property:i===0?90000:0,short:0,tax:0}))],
 ["manual: eligible KiwiSaver earns zero before 10.5% FDR/PIR estimate",{...simple,ks:26000,stock:0,currentAge:65,fx:1,years:1,fiYears:1},
  Array.from({length:4},(_,i)=>{const v=i<2?26000*(1-.05*.105/12)**12:26000;return {total:v,stock:0,pension:v,property:0,short:0,tax:26000-v};})],
 ["manual: NZ PAYE brackets and ACC, and AU earnings plus 12% SG",
  {...simple,base:40000,bonus:0,auuplift:0,ksEmp:0,ksEmployer:0,fx:1,years:1,fiYears:1},
  Array.from({length:4},(_,i)=>{
    const nzTax=15600*.105+(40000-15600)*.175+40000*(.0167/4+.0175*3/4);
    const auTax=(40000-18200)*(.16+.15)/2+40000*.02;
    const stock=i<2?40000-nzTax:0,pension=i<2?0:40000-auTax+40000*.12*.85;
    return {total:stock+pension,stock,pension,property:0,short:0,tax:0,wage:i<2?nzTax:auTax,fund:i<2?0:40000*.12*.15};
  })],
 ["manual: Melbourne cash purchase includes duty, fees and annual holding expenses",
  {...simple,home:650000,housegrowth:0,stock:20000,fx:1,years:1,fiYears:1},
  [{total:670000,stock:20000,pension:0,property:650000,short:0,tax:0},
   ...Array.from({length:2},()=>({total:670000,stock:670000,pension:0,property:0,short:0,tax:0})),
   {total:646630,stock:261630,pension:0,property:390000,short:5000,tax:0}]],

];

test("each independent mock profile through rendered UI: all route cards, asset/tax charts and retirement values",{timeout:480000},async t=>{
 const server=createServer(async(req,res)=>{
  try{const url=new URL(req.url,"http://localhost"),path=resolve(root,"."+(url.pathname==="/"?"/index.html":url.pathname));
   if(!path.startsWith(root+sep)){res.writeHead(403).end();return;}
   const body=await readFile(path);res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"}).end(body);
  }catch{res.writeHead(404).end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 const base="http://127.0.0.1:"+server.address().port+"/";
 let browser;
 try{
  const executable=process.env.WEALTH_CHROMIUM_EXECUTABLE;
  browser=await browserType.launch({headless:true,...(executable&&browserType===chromium?{executablePath:executable,args:["--no-sandbox","--disable-dev-shm-usage"]}:{})});
  const ctx=await browser.newContext(mobile);
  await ctx.addInitScript(()=>{const f=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("synthetic FX fixture")):f(url,...args);});
  const page=await ctx.newPage();const errors=[];page.on("pageerror",e=>errors.push(e.message));
  const dismiss=async()=>{await page.locator(".pip-startup").waitFor({state:"attached"});if(await page.locator(".pip-startup").isVisible())await page.locator(".pip-skip").click();};
  await page.goto(base);await dismiss();
  const cases=[...scenarios,...referenceCases];
  const capture=process.env.WEALTH_AUDIT_SCREENSHOTS;if(capture)await mkdir(capture,{recursive:true});
  for(const [index,[name,patch,manual]] of cases.entries())await t.test(name,async()=>{
   // Main UI: use its real JSON upload control and navigation, not internal state updates.
   const input={...fictional,...patch};
   const {parameters:p,ready}=calculationReadiness(input,{retirement:true});assert.equal(ready,true);
   const records=routeDefs.map(r=>simulate(p,r)),retired=routeDefs.map((_,i)=>simulateRetirement({...p,fiRoute:i}));
   const cur=manual?"NZD":["NZD","AUD","RMB","USD"][index%4],real=!manual&&index%2===1;
   const sc=(v,y=0,den=10000)=>displayScale(p,cur,real,v,y,den);
   await page.locator('nav [data-view="compare"]').click();
   await page.locator("#load").setInputFiles({name:"fictional.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify({kind:"wealth-calculator-backup",version:2,parameters:input,baseline:null,views:{...viewDefaults,currency:cur,real,snapshotYear:null},baselineViews:null}))});
   await page.waitForFunction(([key,stock,years,fx,base,age,fi])=>{const s=JSON.parse(localStorage.getItem(key));return s?.parameters.stock===stock&&s.parameters.years===years&&s.parameters.fx===fx&&s.parameters.base===base&&s.parameters.currentAge===age&&s.parameters.fiYears===fi;},[settingsKey,p.stock,p.years,p.fx,p.base,p.currentAge,p.fiYears]);
   await page.locator('nav [data-view="annual"]').click();await page.locator("#kpis .kpi").last().waitFor();
   assert.equal(await page.locator("#kpis .kpi").count(),4);
   assert.equal(await page.locator("#snapshotYear").inputValue(),String(p.years));
   const cards=await page.locator("#kpis .kpi").evaluateAll(ns=>ns.map(n=>({id:n.querySelector(".route-code").textContent,total:n.querySelector("strong").textContent,fields:Object.fromEntries([...n.querySelectorAll("dl div")].map(x=>[x.querySelector("dt").textContent,x.querySelector("dd").textContent]))})));
   const totals=records.map(r=>r.annual.at(-1).total);
   if(capture)await page.locator("#kpis").screenshot({path:resolve(capture,String(index).padStart(2,"0")+"-annual.png"),animations:"disabled"});
   for(const [i,card] of cards.entries()){
    const r=records[i].annual.at(-1),fields={"股票":r.stock,"退休金":r.ks+r.au,"当地房产净值":r.home-r.debt,"中国资产余值":r.china,"相对 A 差额":r.total-totals[0]};
    if(r.housingCash>0)fields["购房预留现金"]=r.housingCash;
    if(r.short>0)fields["资金缺口"]=r.short;
    assert.deepEqual(Object.keys(card.fields).sort(),Object.keys(fields).sort(),name+" card fields");
    close(fmt(card.total),sc(r.total,p.years),name+" total",.0500001);
    for(const [k,v] of Object.entries(fields))close(fmt(card.fields[k]),sc(v,p.years),name+" "+k,.0500001);
    const f=card.fields,accounted=fmt(f["股票"])+fmt(f["退休金"])+fmt(f["当地房产净值"])+fmt(f["中国资产余值"])+fmt(f["购房预留现金"]??0)-fmt(f["资金缺口"]??0);
    close(fmt(card.total),accounted,name+" displayed accounting",.35);
    if(manual){const a=manual[i];for(const [key,v] of Object.entries({total:a.total,stock:a.stock,pension:a.pension,property:a.property,short:a.short})){const actual=key==="total"?fmt(card.total):fmt(card.fields[{stock:"股票",pension:"退休金",property:"当地房产净值",short:"资金缺口"}[key]]??0);close(actual,sc(v,p.years),name+" independent "+key,.0500001);}}
   }
   assert.doesNotMatch(await page.locator("#modelStatus").textContent(),/部分路线出现未融资缺口/);
   assert.ok(await page.evaluate(()=>{
    const net=document.querySelector("#summaryChart").getBoundingClientRect();
    const tax=document.querySelector("#taxComparison").getBoundingClientRect();
    const assets=document.querySelector("#detailRoute").getBoundingClientRect();
    return net.bottom<=tax.top&&tax.bottom<=assets.top;
   }),"tax charts follow long-term net wealth and precede asset composition");
   const visualStyle=el=>{const css=getComputedStyle(el);return {surface:css.backgroundColor,radius:css.borderRadius,font:css.fontFamily,height:css.height};};
   const annualChartStyle=await page.locator("#summaryChart").evaluate(visualStyle);
   const annualCardStyle=await page.locator("#kpis .kpi").first().evaluate(el=>{const css=getComputedStyle(el);return {surface:css.backgroundColor,radius:css.borderRadius,font:css.fontFamily};});
   const s=await chart(page,"#summaryChart","四条路线净资产走势");
   assert.equal(s.points.length,p.years+1);
   for(let y=0;y<=p.years;y++)for(const [i,r] of records.entries())close(point(s,y)[r.id],sc(r.annual[y].total,y),name+" year "+y+" route "+i);
   const trend=await chart(page,"#taxComparison","累计投资税走势"),breakdown=await chart(page,"#taxComparison","各路径累计税费");
   for(const [i,r] of records.entries()){
    const accum=Object.fromEntries(taxes.map(([label])=>[label,0]));
    for(const [m,row] of r.months.entries()){
     for(const [label,k] of taxes)accum[label]+=sc(row[k]??0,row.year);
     if((m+1)%12===0)close(point(trend,(m+1)/12)[r.id],accum[taxes[1][0]]+accum[taxes[2][0]]+accum[taxes[3][0]]+accum[taxes[6][0]],name+" actual tax trend");
    }
    for(const [label,value] of Object.entries(accum))close(point(breakdown,i)[label],value,name+" "+label);
    if(manual){
     const expected=manual[i];close(point(trend,p.years)[r.id],expected.tax/10000,name+" independent investment tax");
     if(expected.wage!==undefined)close(point(breakdown,i)[taxes[0][0]],expected.wage/10000,name+" independent wage tax");
     if(expected.fund!==undefined)close(point(breakdown,i)[taxes[4][0]],expected.fund/10000,name+" independent contribution tax");
    }
    await page.locator("#detailRoute").selectOption(String(i));
    const patterns=[0,1,2,3].map(j=>String(j===i?0:j===0?i:j));
    assert.equal(await page.locator("#kpis .kpi[data-selected-route] .route-code").innerText(),routeDefs[i].id);
    assert.equal(await page.locator("#kpis .kpi[data-selected-route]").count(),1);
    assert.equal(await page.locator('#taxComparison svg[aria-label="各路径累计税费"]').getAttribute("aria-valuenow"),String(i));
    for(const container of ["#summaryChart","#taxComparison .tax-charts article:first-child","#kpis"]){
     const curves=await page.locator(container+" polyline").evaluateAll(nodes=>nodes.map(n=>[n.dataset.pattern,n.hasAttribute("stroke-dasharray")]));
     assert.deepEqual(curves,patterns.map(pattern=>[pattern,pattern!=="0"]),name+" selected route line patterns");
    }
    for(const selector of ["#summaryChartLegend","#taxComparison .tax-charts article:first-child .analytics-legend"]){
     assert.deepEqual(await page.locator(selector+" i[data-line]").evaluateAll(nodes=>nodes.map(n=>n.dataset.line)),patterns);
    }
    for(const [j,amount] of totals.entries()){
     const delta=page.locator("#kpis .kpi").nth(j).locator("dl div").filter({hasText:"\u76f8\u5bf9 "+routeDefs[i].id+" \u5dee\u989d"});
     close(fmt(await delta.locator("dd").innerText()),sc(amount-totals[i],p.years),name+" selected-route delta",.0500001);
    }
    const note=page.locator("#assetVisuals [data-ncc-note]");
    assert.equal(await note.count(),i>=2?1:0);
    if(i>=2){
     assert.match(await note.innerText(),/上一财年末 Super 总余额.*A\$210 万.*剩余可投资资金进入 IBKR.*税前供款仍可继续/);
     assert.equal(await note.locator("..").locator("h3").innerText(),"累计投资税及税后 Super 供款");
    }
    const [asset,net,tax]=await Promise.all([chart(page,"#assetVisuals","年度正资产构成"),chart(page,"#assetVisuals","净资产与可动用金融资产"),chart(page,"#assetVisuals","累计投资税及税后 Super 供款")]);
    const ring=await chart(page,"#assetVisuals","正资产配置比例");
    assert.equal(new Set(asset.colors[0]).size,asset.colors[0].length);
    assert.ok(asset.colors.every(row=>JSON.stringify(row)===JSON.stringify(asset.colors[0])));
    const assetColors=Object.fromEntries(asset.points.at(-1)[2].map(([label],j)=>[label,asset.colors.at(-1)[j]]));
    if(Object.keys(point(asset,p.years)).some(k=>point(asset,p.years)[k]>0))assert.deepEqual(ring.colors,ring.points.map(([,label])=>assetColors[label]));
    const end=r.annual.at(-1);
    assert.equal(await page.locator("#kpis .kpi").nth(i).locator("[data-purchase-unfunded]").count(),end.purchaseFundingGap>0?1:0);
    for(const [y,row] of r.annual.entries()){
     const amounts=point(asset,y),n=point(net,y),t=point(tax,y);
     const keys={"IBKR / 股票":"stock","KiwiSaver":"ks","AU Super":"au","当地房产":"home","中国资产":"china","购房预留现金":"housingCash"};
     for(const [label,v] of Object.entries(amounts))close(v,sc(row[keys[label]],y),name+" asset "+label);
     close(n["净资产"],sc(row.total,y),name+" net");
     const age=p.currentAge+y,unlocked=age>=65?row.ks+row.au:0;
     close(n["可动用金融资产"],sc(row.stock+row.housingCash-row.short+unlocked,y),name+" liquid independent");
     const ledger=r.months.slice(0,y*12);
     close(t["投资税"],ledger.reduce((v,m)=>v+sc(m.ibkrTax+m.nzPensionTax+m.superTax+m.div296,m.year),0),name+" investment tax");
     close(t["税后供款"],ledger.reduce((v,m)=>v+sc(m.ncc,m.year),0),name+" NCC");
    }
    const positive=Object.fromEntries(Object.entries(point(asset,p.years)).filter(([,v])=>v>0));
    if(Object.keys(positive).length){assert.deepEqual(ring.points.map(x=>x[1]).sort(),Object.keys(positive).sort());for(const x of ring.points)close(Object.fromEntries(x[2])["金额"],positive[x[1]],name+" ring allocation");}
    void end;
   }
   if(capture)await page.locator("#assetVisuals").screenshot({path:resolve(capture,String(index).padStart(2,"0")+"-assets.png"),animations:"disabled"});
   // Model-based compare is deliberately accompanied by the independent per-case
   // reference values above and financial.integration.test's closed-form cases.
   await page.locator('nav a[href="./retirement.html"]').click();
   await page.waitForURL(u=>u.pathname.endsWith("/retirement.html"));
   await dismiss();await page.locator("#fiCompareChart svg").waitFor();
   assert.deepEqual(await page.locator("#fiCompareChart").evaluate(visualStyle),annualChartStyle,"retirement and annual comparison charts share the same visual vocabulary and responsive height");
   assert.deepEqual(await page.locator("#fiCards article").first().evaluate(el=>{const css=getComputedStyle(el);return {surface:css.backgroundColor,radius:css.borderRadius,font:css.fontFamily};}),annualCardStyle,"retirement KPI surface and styling match annual cards");
   assert.equal(await page.locator(".chart-panel:has(#fiChart) h3").textContent(),"所选路线 · 净资产与可动用资产");
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"retirement has no horizontal overflow");
   assert.equal(await page.locator("#decision-analysis").count(),0);
   const ft=await chart(page,"#fiTaxComparison","累计投资税走势"),fb=await chart(page,"#fiTaxComparison","各路径累计税费");
   const horizon=p.fiWorkYears+p.fiYears,selectedYear=Math.min(horizon,p.years);
   assert.equal(ft.points.length,horizon+1);
   assert.match(await page.locator("#fiTaxComparison h3").first().innerText(),new RegExp("第 "+selectedYear+" 年"));
   assert.equal(await page.locator("#fiTaxComparison details").count(),0,"only the requested tax charts");
   for(const [i,r] of retired.entries()){
    const sums=Object.fromEntries(taxes.map(([label])=>[label,0]));
    close(point(ft,0)[routeDefs[i].id],0,name+" FI starts with zero accrued tax");
    for(const [m,row] of r.fullMonths.entries()){
     for(const [label,k] of taxes)sums[label]+=sc(row[k]??0,row.year);
     if((m+1)%12===0)close(point(ft,(m+1)/12)[routeDefs[i].id],sums[taxes[1][0]]+sums[taxes[2][0]]+sums[taxes[3][0]]+sums[taxes[6][0]],name+" FI continuous cumulative investment tax");
    }
    for(const [label,key] of taxes)close(point(fb,i)[label],r.fullMonths.slice(0,selectedYear*12).reduce((sum,row)=>sum+sc(row[key]??0,row.year),0),name+" FI selected-year cumulative tax "+label);
   }
   const four=await chart(page,"#fiCompareChart","财务自由四条路线长期净资产");
   assert.equal(four.points.length,horizon+1);
   for(const [i,r] of retired.entries())for(const [y,row] of r.fullAnnual.entries())close(point(four,y)[routeDefs[i].id],sc(row.total,y),name+" retirement compare");
   for(const i of [0,1,2,3,p.fiRoute]){
    await page.locator('[data-key="fiRoute"]').selectOption(String(i));
    const patterns=[0,1,2,3].map(j=>String(j===i?0:j===0?i:j));
    for(const selector of ["#fiCompareChart","#fiTaxComparison .tax-charts article:first-child"]){
     assert.deepEqual(await page.locator(selector+" polyline").evaluateAll(nodes=>nodes.map(n=>[n.dataset.pattern,n.hasAttribute("stroke-dasharray")])),patterns.map(pattern=>[pattern,pattern!=="0"]));
    }
   }
   const selected=retired[p.fiRoute],now=selected.annual[0],last=selected.annual.at(-1),kpis=await page.locator("#fiCards article strong").allTextContents();
   for(const [j,value] of [now.total,now.liquid,last.total,last.liquid].entries())close(fmt(kpis[j].split(" 万 ")[0]),sc(value,j<2?p.fiWorkYears:p.fiWorkYears+p.fiYears),name+" retirement card",.0500001);
   const retirement=await chart(page,"#fiChart","净资产和可动用资产走势"),gap=await chart(page,"#fiVisuals","资金缺口与可动用资产");
   for(const [y,row] of selected.fullAnnual.entries()){
    close(point(retirement,y)["净资产"],sc(row.total,y),name+" retirement net");
    const age=p.currentAge+y,unlocked=age>=65?row.au+row.ks:age>=60&&y>=p.fiWorkYears?row.au-row.auLockedNZ:0;
    close(point(retirement,y)["可动用资产"],sc(row.stock+row.housingCash-row.short+unlocked,y),name+" retirement liquid");
    close(point(gap,y)["未融资缺口"],sc(row.short,y),name+" retirement gap");
   }
   assert.equal(await page.locator("#fiVisuals .analytic-card").count(),1);
   assert.equal(await page.getByRole("slider",{name:"退休每月收入、售股与投资税"}).count(),0);
   for(const [y,row] of selected.fullAnnual.entries())close(point(gap,y)["可动用资产"],sc(row.liquid,y),name+" gap chart liquid");
   const first=selected.months[0],period=await page.locator("#fiPeriod").innerText(),fmtCash=new Intl.NumberFormat("zh-CN",{minimumFractionDigits:1,maximumFractionDigits:1});
   for(const [label,amount] of [["卖出股票",first.withdrawal],["股息",first.dividendCash],["Super 养老金",first.superPension],["KiwiSaver 提款",first.kiwiPension],["IBKR 投资税",first.ibkrTax],["Super 实际投资税",first.superTax+first.div296]]){
    assert.ok(period.includes(label+" "+fmtCash.format(sc(amount,first.year,1))),name+" first month "+label);
   }
   assert.equal(await page.locator("#fiStatus").isVisible(),true);
   if(capture)await page.locator("section:has(#fiVisuals)").screenshot({path:resolve(capture,String(index).padStart(2,"0")+"-retirement.png"),animations:"disabled"});
   assert.deepEqual(errors,[]);
   // Nonpersonal, bounded numeric review output, not actual user settings.
   console.log("AUDIT",JSON.stringify({name,cur,real,endNet:cards.map(c=>c.total),retireEnd:kpis[2],retireLiquid:kpis[3],firstGap:selected.firstRetirementShortfall}));
   await page.locator('nav a[href="./index.html"]').click();await page.waitForURL(u=>u.pathname.endsWith("/index.html"));await dismiss();
  });
 }finally{await browser?.close();await new Promise(r=>server.close(r));}
});
