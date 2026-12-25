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
    // $40,000 resident LITO: $700 less 5c per dollar above $37,500.
    const auTax=(40000-18200)*(.16+.15)/2+40000*.02-(700-(40000-37500)*.05);
    const stock=i<2?40000-nzTax:0,pension=i<2?0:40000-auTax+40000*.12*.85;
    return {total:stock+pension,stock,pension,property:0,short:0,tax:0,wage:i<2?nzTax:auTax,fund:i<2?0:40000*.12*.15};
  })],
 ["manual: Melbourne cash purchase includes duty, fees and annual holding expenses",
  {...simple,home:650000,housegrowth:0,stock:20000,fx:1,years:1,fiYears:1},
  [{total:670000,stock:20000,pension:0,property:650000,short:0,tax:0},
   ...Array.from({length:2},()=>({total:670000,stock:670000,pension:0,property:0,short:0,tax:0})),
   {total:646630,stock:261630,pension:0,property:390000,short:5000,tax:0}]],

];

test("each independent mock profile through unified FI UI: route cards, asset/tax charts and full-horizon retirement",{timeout:480000},async t=>{
 const server=createServer(async(req,res)=>{
  try{const url=new URL(req.url,"http://localhost"),path=resolve(root,"."+(url.pathname==="/" ? "/index.html":url.pathname));
   if(!path.startsWith(root+sep)){res.writeHead(403).end();return;}
   const body=await readFile(path);res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"}).end(body);
  }catch{res.writeHead(404).end();}
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 const base="http://127.0.0.1:"+server.address().port+"/";let browser;
 try{
  const executable=process.env.WEALTH_CHROMIUM_EXECUTABLE;
  browser=await browserType.launch({headless:true,...(executable&&browserType===chromium?{executablePath:executable,args:["--no-sandbox","--disable-dev-shm-usage"]}:{})});
  const ctx=await browser.newContext(mobile);
  await ctx.addInitScript(()=>{const f=window.fetch;window.fetch=(url,...args)=>String(url).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("synthetic FX fixture")):f(url,...args);});
  const page=await ctx.newPage(),errors=[];page.on("pageerror",e=>errors.push(e.message));
  await page.goto(base);await page.locator("#startup").waitFor({state:"hidden"});
  const cases=[...scenarios,...referenceCases];
  const capture=process.env.WEALTH_AUDIT_SCREENSHOTS;if(capture)await mkdir(capture,{recursive:true});
  for(const [index,[name,patch,manual]] of cases.entries())await t.test(name,async()=>{
   const input={...fictional,...patch,...(manual?{fiWorkYears:patch.years}:{}),fiRoute:0};
   const {parameters:p,ready}=calculationReadiness(input,{retirement:true});assert.equal(ready,true);
   const retired=routeDefs.map((route,i)=>({...simulateRetirement({...p,fiRoute:i}),...route}));
   const horizon=p.fiWorkYears+p.fiYears,selected=manual?p.years:horizon;
   const cur=manual?"NZD":["NZD","AUD","RMB","USD"][index%4],real=!manual&&index%2===1;
   const sc=(v,y=0,den=10000)=>v*({NZD:1,AUD:1/p.fx,RMB:p.rmbfx,USD:p.usdfx}[cur])/(real?(1+(p.inflation??2)/100)**y:1)/den;
   await page.locator('nav [data-view="compare"]').click();
   await page.locator("#load").setInputFiles({name:"fictional.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify({kind:"wealth-calculator-backup",version:2,parameters:input,baseline:null,views:{...viewDefaults,currency:cur,real,snapshotYear:selected},baselineViews:null}))});
   await page.waitForFunction(([key,stock,year,work,life])=>{const s=JSON.parse(localStorage.getItem(key));return s?.parameters.stock===stock&&s.parameters.start===year&&s.parameters.fiWorkYears===work&&s.parameters.fiYears===life;},[settingsKey,p.stock,p.start,p.fiWorkYears,p.fiYears]);
   await page.locator('nav [data-view="annual"]').click();await page.locator("#kpis .kpi").last().waitFor();
   assert.equal(await page.locator("#kpis .kpi").count(),4);assert.equal(await page.locator("#snapshotYear").inputValue(),String(selected));
   assert.equal(await page.locator(".roadmap-point").count(),horizon+1);
   const cards=await page.locator("#kpis .kpi").evaluateAll(ns=>ns.map(n=>({id:n.querySelector(".route-code").textContent,total:n.querySelector("strong").textContent,fields:Object.fromEntries([...n.querySelectorAll("dl div")].map(x=>[x.querySelector("dt").textContent,x.querySelector("dd").textContent]))})));
   const totals=retired.map(r=>r.fullAnnual[selected].total);
   for(const [i,card] of cards.entries()){
    const r=retired[i].fullAnnual[selected],fields={"股票":r.stock,"退休金":r.ks+r.au,"当地房产净值":r.home-r.debt,"中国资产余值":r.china,"相对 A 差额":r.total-totals[0]};
    if(r.housingCash>0)fields["购房预留现金"]=r.housingCash;
    if(r.short>0)fields["资金缺口"]=r.short;
    assert.deepEqual(Object.keys(card.fields).sort(),Object.keys(fields).sort(),name+" card fields");
    close(fmt(card.total),sc(r.total,selected),name+" total",.0500001);
    for(const [k,v] of Object.entries(fields))close(fmt(card.fields[k]),sc(v,selected),name+" "+k,.0500001);
    const f=card.fields,accounted=fmt(f["股票"])+fmt(f["退休金"])+fmt(f["当地房产净值"])+fmt(f["中国资产余值"])+fmt(f["购房预留现金"]??0)-fmt(f["资金缺口"]??0);
    close(fmt(card.total),accounted,name+" displayed accounting",.35);
    if(manual){const a=manual[i];for(const [key,v] of Object.entries({total:a.total,stock:a.stock,pension:a.pension,property:a.property,short:a.short})){const actual=key==="total"?fmt(card.total):fmt(card.fields[{stock:"股票",pension:"退休金",property:"当地房产净值",short:"资金缺口"}[key]]??0);close(actual,sc(v,selected),name+" independently calculated work phase "+key,.0500001);}}
   }
   const overview=await chart(page,"#summaryChart","四条财务自由路线净资产走势");
   assert.equal(overview.points.length,horizon+1);
   for(let y=0;y<=horizon;y++)for(const r of retired)close(point(overview,y)[r.id],sc(r.fullAnnual[y].total,y),name+" year "+y+" route "+r.id);
   const trend=await chart(page,"#taxComparison","累计投资税走势"),breakdown=await chart(page,"#taxComparison","各路径累计税费");
   assert.equal(trend.points.length,horizon+1);
   for(const [i,r] of retired.entries()){
    const accum=Object.fromEntries(taxes.map(([label])=>[label,0]));
    for(const [m,row] of r.fullMonths.entries()){
     for(const [label,k] of taxes)accum[label]+=sc(row[k]??0,row.year);
     if((m+1)%12===0)close(point(trend,(m+1)/12)[r.id],accum[taxes[1][0]]+accum[taxes[2][0]]+accum[taxes[3][0]]+accum[taxes[6][0]],name+" actual tax trend");
     if(m+1===selected*12)for(const [label,value] of Object.entries(accum))close(point(breakdown,i)[label],value,name+" "+label);
    }
    if(manual){const expected=manual[i];close(point(trend,selected)[r.id],expected.tax/10000,name+" independent investment tax");
     if(expected.wage!==undefined)close(point(breakdown,i)[taxes[0][0]],expected.wage/10000,name+" independent wage tax");
     if(expected.fund!==undefined)close(point(breakdown,i)[taxes[4][0]],expected.fund/10000,name+" independent contribution tax");
    }
    await page.locator("#detailRoute").selectOption(String(i));
    assert.equal(await page.locator("#kpis .kpi[data-selected-route] .route-code").innerText(),r.id);
    assert.equal(await page.locator("#kpis .kpi[data-selected-route]").count(),1);
    const patterns=[0,1,2,3].map(j=>String(j===i?0:j===0?i:j));
    for(const container of ["#summaryChart","#taxComparison .tax-charts article:first-child","#kpis"]){
     const curves=await page.locator(container+" polyline").evaluateAll(nodes=>nodes.map(n=>[n.dataset.pattern,n.hasAttribute("stroke-dasharray")]));
     assert.deepEqual(curves,patterns.map(pattern=>[pattern,pattern!=="0"]),name+" selected route line patterns");
    }
    for(const [j,amount] of totals.entries()){
     const delta=page.locator("#kpis .kpi").nth(j).locator("dl div").filter({hasText:"相对 "+r.id+" 差额"});
     close(fmt(await delta.locator("dd").innerText()),sc(amount-totals[i],selected),name+" selected-route delta",.0500001);
    }
    const note=page.locator("#assetVisuals [data-ncc-note]");assert.equal(await note.count(),i>=2?1:0);
    const [asset,net,tax]=await Promise.all([chart(page,"#assetVisuals","年度正资产构成"),chart(page,"#assetVisuals","净资产与可动用金融资产"),chart(page,"#assetVisuals","累计投资税及税后 Super 供款")]);
    const ring=await chart(page,"#assetVisuals","正资产配置比例");
    assert.equal(new Set(asset.colors[0]).size,asset.colors[0].length);assert.ok(asset.colors.every(row=>JSON.stringify(row)===JSON.stringify(asset.colors[0])));
    const keys={"IBKR / 股票":"stock","KiwiSaver":"ks","AU Super":"au","当地房产":"home","中国资产":"china","购房预留现金":"housingCash"};
    for(const [y,row] of r.fullAnnual.entries()){
     for(const [label,v] of Object.entries(point(asset,y)))close(v,sc(row[keys[label]],y),name+" asset "+label);
     close(point(net,y)["净资产"],sc(row.total,y),name+" net");close(point(net,y)["可动用金融资产"],sc(row.liquid,y),name+" liquid");
     const ledger=r.fullMonths.slice(0,y*12);
     close(point(tax,y)["投资税"],ledger.reduce((v,m)=>v+sc(m.ibkrTax+m.nzPensionTax+m.superTax+m.div296,m.year),0),name+" investment tax");
     close(point(tax,y)["税后供款"],ledger.reduce((v,m)=>v+sc(m.ncc,m.year),0),name+" NCC");
    }
    const positive=Object.fromEntries(Object.entries(point(asset,selected)).filter(([,v])=>v>0));
    if(Object.keys(positive).length){assert.deepEqual(ring.points.map(x=>x[1]).sort(),Object.keys(positive).sort());for(const x of ring.points)close(Object.fromEntries(x[2])["金额"],positive[x[1]],name+" ring allocation");}
   }
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"responsive without horizontal overflow");
   assert.deepEqual(await page.locator("nav.page-tabs a").allTextContents(),["目标","财务自由","现金流","参数修改"]);
   assert.equal(await page.locator("#fiStatus").isVisible(),true);
   assert.deepEqual(errors,[]);
   if(capture)await page.locator("#assetVisuals").screenshot({path:resolve(capture,String(index).padStart(2,"0")+"-assets.png"),animations:"disabled"});
  });
 }finally{await browser?.close();await new Promise(r=>server.close(r));}
});
