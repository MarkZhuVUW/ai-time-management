import {test} from "node:test";
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {mkdir,readFile} from "node:fs/promises";
import {resolve,extname,sep} from "node:path";
import {chromium,webkit,devices} from "playwright";
import {simple} from "./financial.mock.mjs";
import {routeDefs,simulate,simulateRetirement} from "./site/model.mjs";
import {calculationReadiness,storageKey,viewDefaults} from "./site/parameters.mjs";

const root=resolve("dist/wealth-calculator");
const mime={".html":"text/html; charset=utf-8",".js":"application/javascript; charset=utf-8",".mjs":"application/javascript; charset=utf-8",".css":"text/css; charset=utf-8",".json":"application/json"};
const engine=process.env.WEALTH_BROWSER==="webkit"?webkit:chromium;
const {defaultBrowserType:ignored,...iphone}=devices["iPhone 13"];
const fixture={...simple,start:2026,years:1,currentAge:39,fiYears:1,fiRoute:0,fx:1,rmbfx:4,
  move:1200,sellNZ:1200,sellAU:1200,ksEmp:0,ksEmployer:0};
const cases=[
  ["zero CPI, positive stock gains", {inflation:0,stock:20000,return:1.5}],
  ["deflation, no sale or gains", {inflation:-5,stock:50000}],
  ["5% CPI, immediate sale threshold", {inflation:5,home:100000,sellNZ:0,saleFixed:10000,housegrowth:5}],
  ["20% CPI, salary, rent and retirement spending", {inflation:20,fiRoute:1,sellNZ:0,base:30000,nzRent:120,fiLife:100,fiWorkYears:1,years:2}],
  ["age 64, KiwiSaver unlock, expenses already due", {inflation:0,currentAge:64,ks:10500,fiLife:100,fiYears:2,years:2}],
  ["small stock portfolio, income tax on dividends", {inflation:0,stock:20000,return:4,dividendYield:4}],
  ["negative gains, ratio is intentionally undefined", {inflation:0,stock:20000,return:-25}],
  ["positive dividends and 5% CPI", {inflation:5,stock:18000,return:6,dividendYield:2}],
  ["tax-only disposals after Australian residency rebase", {inflation:2,stock:4000000,base:85000,auuplift:0,fx:1,return:9,dividendYield:3,
    move:0,sellAU:0,sellNZ:0,years:6,fiWorkYears:5,fiYears:2,fiRoute:2,auLife:500,pensionReturn:0,superDividendYield:0}],

];
const number=s=>Number(s.trim().replaceAll(",","").split(/[%\s]/)[0]);
const near=(actual,expected,tolerance=.051)=>assert.ok(Number.isFinite(actual)&&Math.abs(actual-expected)<=tolerance,`${actual} differs from ${expected}`);
const moneyNear=(actual,expected)=>near(actual,expected,.00051);
const inView=async page=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),"dashboard must not overflow horizontally");
const cellText=async (locator,i)=>locator.locator("td").nth(i).innerText();
const waitUi=async page=>{
  await page.locator("#startup").waitFor({state:"hidden"});
  assert.equal(await page.locator(".pip-startup,#themeToggle").count(),0);
};
const scrub=async (page,label)=>page.locator(`svg[aria-label="${label}"]`).locator("..").evaluate(el=>JSON.parse(el.dataset.scrub));
const rawCell=async (row,selector)=>await row.locator(selector).allTextContents();
const routeCards=page=>page.locator("#kpis .kpi strong");
test("P2 financial projections with independent synthetic UI oracles",{timeout:180000},async t=>{
  const server=createServer(async(req,res)=>{
    try{
      const url=new URL(req.url,"http://localhost");
      const path=resolve(root,"."+(url.pathname==="/"?"/index.html":url.pathname));
      if(!path.startsWith(root+sep)){res.writeHead(403).end();return;}
      const body=await readFile(path);
      res.writeHead(200,{"Content-Type":mime[extname(path)]??"application/octet-stream","Cache-Control":"no-store"}).end(body);
    }catch{res.writeHead(404).end();}
  });
  await new Promise(r=>server.listen(0,"127.0.0.1",r));
  const base="http://127.0.0.1:"+server.address().port+"/";
  let browser;
  try{
    const executablePath=process.env.WEALTH_CHROMIUM_EXECUTABLE;
    browser=await engine.launch({headless:true,...(executablePath&&engine===chromium?{executablePath}: {})});
    const context=await browser.newContext(process.env.WEALTH_MOBILE==="1"?iphone:{viewport:{width:1100,height:850}});
    // Disable network FX refresh so the fictional, supplied FX never changes in the test.
    await context.route("https://api.frankfurter.dev/**",r=>r.abort());
    // WebKit's service worker can bypass Playwright routing for FX requests.
    // Suppress only the public live FX at page entry so all scenario rates stay fictional.
    await context.addInitScript(()=>{const request=window.fetch.bind(window);window.fetch=(input,...args)=>String(input instanceof URL?input.href:input?.url??input).startsWith("https://api.frankfurter.dev/")?Promise.reject(Error("fixed synthetic FX")):request(input,...args);});
    const page=await context.newPage(),pageErrors=[];
    page.on("pageerror",e=>pageErrors.push(e.message));
    await page.goto(base);await waitUi(page);
    const captures=process.env.WEALTH_AUDIT_SCREENSHOTS;
    if(captures)await mkdir(captures,{recursive:true});
    const save=async (el,name)=>{if(captures)await el.screenshot({path:resolve(captures,engine.name()+"-"+name+".png"),animations:"disabled"});};
    for(const [i,[name,patch]] of cases.entries())await t.test(name,async()=>{
      const p={...fixture,...patch};
      const ready=calculationReadiness(p,{retirement:true});
      assert.ok(ready.ready,ready.missing.join(","));
      const effective=ready.parameters;
      // FI employment phase budgets the known resignation date in the final
      // fiscal-year salary / voluntary contribution allocation. It can differ
      // from the indefinitely-employed legacy route, especially after AU rebase.
      const overall=routeDefs.map((route,j)=>{const r=simulateRetirement({...effective,fiWorkYears:Math.max(p.years,p.fiWorkYears),fiRoute:j});
        return {...r,id:route.id,annual:r.fullAnnual.slice(0,p.years+1),months:r.fullMonths.slice(0,p.years*12)};});
      const fi=simulateRetirement(effective);
      const scale=(n,y,denom=10000)=>n/denom/(1+p.inflation/100)**y;
      await page.locator('nav [data-view="compare"]').click();
      await page.locator("#load").setInputFiles({name:"fictional-p2.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify({
        kind:"wealth-calculator-backup",version:2,parameters:{...p,fiRoute:0,fiWorkYears:Math.max(p.years,p.fiWorkYears)},baseline:null,baselineViews:null,
        views:{...viewDefaults,currency:"NZD",real:true,snapshotYear:p.years}
      }))});
      await page.waitForFunction(([key,cpi,stock,life,ks])=>{const data=JSON.parse(localStorage.getItem(key));return data?.parameters.inflation===cpi&&data.parameters.stock===stock&&data.parameters.fiLife===life&&data.parameters.ks===ks;},[storageKey,p.inflation,p.stock,p.fiLife,p.ks]);
      await page.waitForFunction(([key,year,work,fx])=>{const state=JSON.parse(localStorage.getItem(key));return state?.views.snapshotYear===year&&state?.parameters.fiWorkYears===work&&state?.parameters.fx===fx&&state?.views.currency==="NZD"&&state?.views.real===true&&document.querySelector("#load").files.length===0;},[storageKey,p.years,Math.max(p.years,p.fiWorkYears),p.fx]);
      await page.locator('nav [data-view="annual"]').click();
      await routeCards(page).last().waitFor();
      assert.equal(await page.locator("#snapshotYear").inputValue(),String(p.years));
      assert.match(await page.locator("#inflationLabel").innerText(),new RegExp(`${p.inflation}%`));
      await inView(page);
      const routeA=number(await routeCards(page).first().innerText());
      const tax=page.getByText("累计投资税占税前投资收益",{exact:true});
      await tax.click();
      const taxRow=tax.locator("..").locator("table tbody tr").first();
      await taxRow.waitFor();
      assert.ok(await tax.locator("..").locator("table").evaluate(table=>{
        const wrap=table.closest(".table-scroll");
        const viewport=wrap.getBoundingClientRect();
        const columns=[...table.querySelectorAll("thead th")];
        return columns.length===4&&columns.every(column=>{
          const rect=column.getBoundingClientRect();
          return rect.width>0&&rect.left>=viewport.left-1&&rect.right<=viewport.right+1;
        });
      }),"all four tax-ratio columns should be visible without horizontal scrolling");
      for(const [j,projection] of overall.entries()){
        const end=projection.annual.at(-1);
        const card=page.locator("#kpis .kpi").nth(j);
        near(number(await card.locator("strong").innerText()),scale(end.total,p.years));
        const expected={"股票":end.stock,"退休金":end.ks+end.au,"当地房产净值":end.home-end.debt,
          "中国资产余值":end.china,"相对 A 差额":end.total-overall[0].annual.at(-1).total};
        if(end.housingCash>0)expected["购房预留现金"]=end.housingCash;
        if(end.short>0)expected["资金缺口"]=end.short;
        const values=await card.locator("dl div").evaluateAll(divs=>Object.fromEntries(divs.map(d=>[d.querySelector("dt").textContent,d.querySelector("dd").textContent])));
        assert.deepEqual(Object.keys(values).sort(),Object.keys(expected).sort());
        for(const [key,value] of Object.entries(expected))near(number(values[key]),scale(value,p.years));
        let gross=0,cost=0,last=0;
        for(const m of projection.months){
          gross+=scale(m.cumGrossReturn-last,m.year);
          last=m.cumGrossReturn;
          cost+=scale(m.ibkrTax+m.nzPensionTax+m.superTax+m.div296,m.year);
        }
        const row=tax.locator("..").locator("table tbody tr").nth(j);
        const [grossText,costText,ratioText]=await rawCell(row,"td");
        assert.equal(await row.locator("th").innerText(),routeDefs[j].id);
        moneyNear(number(grossText),gross);moneyNear(number(costText),cost);
        if(gross>0)near(number(ratioText),100*cost/gross);else assert.equal(ratioText,"—");
      }
      if(i===8){
        for(const [j,projection] of overall.entries()){
          if(j<2)continue;
          assert.ok(projection.months.slice(0,48).every(m=>m.ibkrTax===0&&m.withdrawal===0));
          assert.ok(projection.months.slice(48).some(m=>m.withdrawal>0));
          assert.ok(projection.months.every(m=>Math.abs(m.withdrawal-Math.max(0,m.ibkrTax-Math.max(0,m.preInvestmentTaxCash)))<1e-5&&m.short===0));
          assert.equal(await page.locator("#kpis .kpi").nth(j).getByText("资金缺口",{exact:true}).count(),0);
        }
        const trend=await scrub(page,"累计投资税走势");
        for(const [j,projection] of overall.entries()){
          const sum=projection.months.reduce((v,m)=>v+scale(m.ibkrTax+m.superTax+m.nzPensionTax+m.div296,m.year),0);
          near(Object.fromEntries(trend.points[p.years][2])[routeDefs[j].id],sum,1e-6);
        }
        assert.doesNotMatch(await page.locator("#modelStatus").textContent(),/部分路线出现未融资缺口/);
      }
      await save(page.locator("#kpis"),i+"-annual-cards");
      await save(tax.locator(".."),i+"-tax-ratio");

      if(i===0){near(routeA,2*1.015);moneyNear(number(await cellText(taxRow,0)),.03);assert.equal(await cellText(taxRow,2),"0.0%");}
      if(i===1){near(routeA,5/.95);assert.ok((await page.locator("#summaryChart [data-event-marker] title").allTextContents()).every(t=>!t.includes("卖房")||t.includes("起点后 0 个月")));}
      if(i===2){
        near(routeA,10);
        near(number(await routeCards(page).nth(1).innerText()),9/1.05);
        assert.match(await page.locator("#summaryChart [data-event-marker] title").allTextContents().then(x=>x.join(";")),/B 卖房（起点后 0 个月）/);
      }
      if(i===5){
        // No wages, dividends only, below the portfolio cost threshold. Each month's
        // dividend is taxed at 10.5%, and the rest compounds from the next month.
        let stock=20000,gross=0;
        for(let m=0;m<12;m++){const amount=stock*((1.04**(1/12))-1);gross+=amount;stock+=amount-stock*.04/12*.105;}
        near(routeA,stock/10000);
        moneyNear(number(await cellText(taxRow,0)),gross/10000);
        moneyNear(number(await cellText(taxRow,1)),(gross-stock+20000)/10000);
        near(number(await cellText(taxRow,2)),100*(gross-stock+20000)/gross);
      }
      if(i===7){
        let stock=18000,gross=0,taxCost=0;
        for(let m=1;m<=12;m++){
          const gain=stock*(1.06**(1/12)-1), tax=stock*.02/12*.105;
          gross+=scale(gain,m/12);taxCost+=scale(tax,m/12);stock+=gain-tax;
        }
        near(routeA,scale(stock,1));
        moneyNear(number(await cellText(taxRow,0)),gross);
        moneyNear(number(await cellText(taxRow,1)),taxCost);
        near(number(await cellText(taxRow,2)),100*taxCost/gross);
      }
      if(i===6){near(routeA,1.5);moneyNear(number(await cellText(taxRow,0)),-.5);assert.equal(await cellText(taxRow,2),"—");}

      // The same dashboard now spans both phases; restore original retirement settings.
      await page.locator('nav [data-view="compare"]').click();
      await page.locator("#load").setInputFiles({name:"fi-original.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify({
        kind:"wealth-calculator-backup",version:2,parameters:p,baseline:null,baselineViews:null,
        views:{...viewDefaults,currency:"NZD",real:true,snapshotYear:null}
      }))});
      await page.waitForFunction(([key,years,route])=>{const data=JSON.parse(localStorage.getItem(key));return data?.parameters.fiWorkYears===years&&data.parameters.fiRoute===route;},[storageKey,p.fiWorkYears,p.fiRoute]);
      await page.locator('nav [data-view="annual"]').click();await routeCards(page).last().waitFor();
      assert.equal(await page.locator("nav.page-tabs a").count(),3);
      assert.equal(await page.locator(".roadmap-point").count(),fi.fullAnnual.length);
      await inView(page);
      assert.match(await page.locator("#inflationLabel").innerText(),new RegExp(`${p.inflation}%`));
      const retirement=await scrub(page,"净资产与可动用金融资产");
      assert.equal(retirement.points.length,fi.fullAnnual.length);
      for(const [k,row] of fi.fullAnnual.entries()){
        near(Object.fromEntries(retirement.points[k][2])["可动用金融资产"],scale(row.liquid,k),1e-6);
        near(Object.fromEntries(retirement.points[k][2])["净资产"],scale(row.total,k),1e-6);
      }
      const end=fi.annual.at(-1),horizon=fi.workYears+fi.retirementYears;
      const selectedCard=await page.locator("#kpis .kpi[data-selected-route] strong").innerText();
      near(number(selectedCard),scale(end.total,horizon));
      const four=await scrub(page,"四条财务自由路线净资产走势");
      for(const [j,route] of routeDefs.entries()){
        const r=simulateRetirement({...effective,fiRoute:j});
        for(const [y,row] of r.fullAnnual.entries())near(Object.fromEntries(four.points[y][2])[route.id],scale(row.total,y),1e-6);
      }
      if(i===0)near(number(selectedCard),2*1.015);
      if(i===1)near(number(selectedCard),5/.95);
      if(i===2)near(number(selectedCard),10);
      if(i===3){
        const expectedNominal=100*1.2+120*52/12*1.01;
        const first=fi.months[0];
        near(first.life+first.ownRent+first.propertyCost+first.mortgage,expectedNominal,1e-6);
        await page.locator("#real").uncheck();
        const nominal=await scrub(page,"净资产与可动用金融资产");
        near(Object.fromEntries(nominal.points.at(-1)[2])["可动用金融资产"],fi.annual.at(-1).liquid/10000,1e-6);
        await page.reload();await waitUi(page);await routeCards(page).last().waitFor();
        assert.equal(await page.locator("#real").isChecked(),false);
        assert.match(await page.locator("#inflationLabel").innerText(),/20%/);
        await save(page.locator("#assetVisuals"),"retirement-composition");
      }
      if(i===4){
        assert.match(await page.locator("#fiStatus").innerText(),/第 1 年、第 1 个月/);
        const markers=await page.locator("#summaryChart [data-event-marker] title").allTextContents();
        assert.match(markers.join(";"),/NZ退休金65岁解锁（起点后 12 个月）/);
        assert.match(markers.join(";"),/辞职（起点后 0 个月）/);
        const plot=page.locator('#summaryChart svg[role="slider"]');
        await plot.press("Home");await plot.press("ArrowRight");
        assert.match(await plot.getAttribute("aria-valuetext"),/NZ退休金65岁解锁/);
        assert.equal((await page.locator("#summaryChart .plot-scrub-tip").innerText()).match(/NZ退休金65岁解锁/g)?.length,1);
        await save(page.locator("#summaryChart"),"pension-unlock-markers");
      }
      await inView(page);
      if(i===6){
        await page.locator('nav [data-view="compare"]').click();
        const input=page.locator('#fields [data-key="inflation"]');
        const details=input.locator("xpath=ancestor::details[1]");
        if(!await details.getAttribute("open").then(v=>v!==null))await details.locator("summary").click();
        await input.fill("-2.5");
        await page.waitForFunction(key=>JSON.parse(localStorage.getItem(key)).parameters.inflation===-2.5,storageKey);
        await page.reload();await waitUi(page);
        assert.equal(await input.inputValue(),"-2.5");
        await page.locator('nav [data-view="annual"]').click();
        near(number(await routeCards(page).first().innerText()),1.5/.975);
      }
    });
    assert.deepEqual(pageErrors,[]);
  }finally{
    await browser?.close();
    await new Promise(r=>server.close(r));
  }
});
