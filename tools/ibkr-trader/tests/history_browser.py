"""Browser acceptance of history and live updates through the real local HTTP app.
Only synthetic reports, credentials, balances and market data are used here.
"""
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from datetime import datetime,timezone
from playwright.sync_api import sync_playwright,expect
from rad.server import App,handler
from rad.history_import import PrivateHistory
from rad.flex_sync import FlexSync,FlexFailure,retrieve
from rad.gateway_login import response
from fakes import FakeBroker
from test_sources import XML as BASE_XML

XML=BASE_XML.replace('</FlexStatement>','<Trades><Trade accountId="U123" assetCategory="STK" symbol="TEST" conid="100" currency="USD" ibExecID="e1" tradeDate="20260102" dateTime="20260102;100000" buySell="BUY" quantity="1" tradePrice="10" proceeds="-10" ibCommission="-1" fifoPnlRealized="0" openCloseIndicator="O" exchange="NASDAQ" ibOrderID="42"/></Trades><MTMPerformanceSummaryInBase><MTMPerformanceSummaryUnderlying accountId="U123" assetCategory="STK" conid="100" symbol="TEST" total="20"/></MTMPerformanceSummaryInBase></FlexStatement>')

# The second report adds a new confirmed contribution and NAV day.
NEXT_XML=XML.replace('toDate="20260103"','toDate="20260104"').replace(
    '</EquitySummaryInBase>','<EquitySummaryByReportDateInBase accountId="U123" currency="NZD" reportDate="20260104" total="265"/></EquitySummaryInBase>').replace(
    'depositsWithdrawals="200"','depositsWithdrawals="230"').replace(
    '</CashTransactions>','<CashTransaction accountId="U123" type="Deposit" transactionID="c" reportDate="20260104" currency="NZD" amount="30"/></CashTransactions>')
def wait_worker(sync,status):
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        if sync.status("U123")["status"]==status:return
        time.sleep(.05)
    raise AssertionError("worker did not reach "+status)

class LiveFixture(FakeBroker):
    def __init__(self):
        super().__init__(clock=lambda:datetime(2026,1,4,16,tzinfo=timezone.utc).timestamp())
        self.nav="250"
        self.mark="200"
        self.estimate=None
    def history_identity(self):
        return None if self.offline else "U123"
    def snapshot(self):
        result=super().snapshot()
        return {**result,"nav_nzd":self.nav,"nav_timestamp":str(self.clock()),
                "estimated_nav_nzd":self.estimate,"quote_timestamp":str(self.clock()+10),
                "positions_value_nzd":self.mark,"live_mark_count":1,
                "holdings":[
                    {**result["holdings"][0],"marked_value_nzd":self.mark,"value_nzd":self.mark,"quote_status":"实时行情","last_price":"100"},
                    {"conid":"101","symbol":"LARGER","currency":"USD","quantity":"1","marked_value_nzd":"205","value_nzd":"205"},
                    {"conid":"102","symbol":"UNKNOWN","currency":"USD","quantity":"1","value_nzd":None}
                ]}

class Indices:
    def read(self):
        return [{"id":key,"name":key,"source":"SYNTHETIC TEST ONLY","currency":"USD","method":"INDEX_LEVEL_LOCAL",
                 "points":[{"date":"2026-01-01","value":"100"},{"date":"2026-01-03","value":"110"}],
                 "fx_points":[{"date":"2026-01-01","value":"2"},{"date":"2026-01-03","value":"2"}]}
                for key in ("sp500","nasdaq100")],"ready"

def login(page,origin):
    page.goto(origin)
    page.locator("#password").fill("test-pass")
    page.locator("#entry-button").click()
    expect(page.locator("#connection")).to_have_text("只读已连接")
    expect(page.locator(".connection-tools")).to_be_visible()
    expect(page.locator("#flex-form")).to_be_hidden()

def run():
    import sys,traceback
    def hook(exc_type,exc,tb):
        text="".join(traceback.format_exception(exc_type,exc,tb))
        print("::error::"+text.replace("%","%25").replace("\r","%0D").replace("\n","%0A"),flush=True)
    sys.excepthook=hook
    with sync_playwright() as p:
        for name in os.environ.get("RAD_TEST_BROWSERS","chromium,webkit").split(","):
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                broker=LiveFixture()
                store=PrivateHistory(root/"history")
                now=[1000]
                reports=[XML]
                calls=[]
                gap_calls=[]
                def transport(action,token,query,**kwargs):
                    assert token=="synthetic-token-123"
                    calls.append(action)
                    if action=="SendRequest":
                        assert query=="1234" and kwargs=={"p":30}
                        return "<FlexStatementResponse><Status>Success</Status><ReferenceCode>987</ReferenceCode></FlexStatementResponse>"
                    assert action=="GetStatement" and query=="987"
                    report=reports[-1]
                    if isinstance(report,Exception):
                        return "<FlexStatementResponse><Status>Fail</Status><ErrorCode>1012</ErrorCode></FlexStatementResponse>"
                    return report
                def fetch(token,query,**kwargs):
                    if "fd" in kwargs:
                        # The new gap scanner independently checks Jan 2, which
                        # the fixture does not report. Keep the daily transport
                        # assertions isolated from this explicitly tested path.
                        assert token=="synthetic-token-123" and query=="1234"
                        assert set(kwargs)=={"fd","td"} and kwargs["fd"]<=kwargs["td"]
                        gap_calls.append(kwargs.copy())
                        return XML
                    return retrieve(token,query,fetch=transport,sleep=lambda seconds:None,**kwargs)
                sync=FlexSync(root/"flex.json",store,fetch,lambda:now[0])
                stop=sync.start(interval=.05)
                app=App(SimpleNamespace(broker=broker,lock=threading.RLock()),"test-pass","http://127.0.0.1",
                        gateway_login=SimpleNamespace(status=lambda:response("login_ready")),
                        history_store=store,benchmark_cache=Indices(),flex_sync=sync)
                server=ThreadingHTTPServer(("127.0.0.1",0),handler(app))
                app.origin=f"http://127.0.0.1:{server.server_port}"
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                executable=os.environ.get("RAD_CHROMIUM_PATH") if name=="chromium" else None
                browser=getattr(p,name).launch(headless=True,**({"executable_path":executable} if executable else {}))
                context=browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
                guest=browser.new_context()
                page=context.new_page()
                errors=[]
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                try:
                    for route in ("dashboard","history","events","session"):
                        assert guest.request.get(app.origin+"/api/"+route).status==401
                    assert guest.request.post(app.origin+"/api/history/sync",data={"token":"synthetic-token-123","query":"1234"},headers={"Origin":app.origin}).status==401
                    login(page,app.origin)
                    # Keep holdings above a collapsed settings section in both
                    # themes. Open it through the real disclosure control and
                    # verify the existing Flex configuration workflow remains.
                    settings=page.locator(".connection-tools")
                    summary=settings.locator(":scope > summary")
                    for theme in ("fallout","wuxia"):
                        expect(page.locator("html")).to_have_attribute("data-theme",theme)
                        expect(page.locator("#flex-form")).to_be_hidden()
                        expect(page.locator(".insight")).to_have_count(0)
                        assert page.evaluate("""() => {
                            const view=document.querySelector('[data-view="overview"]');
                            const settings=view.querySelector('.connection-tools');
                            const positions=view.querySelector('.positions-card');
                            const performance=view.querySelector('.overview-performance');
                            return view.lastElementChild===settings &&
                                settings.contains(view.querySelector('#flex-form')) &&
                                positions.getBoundingClientRect().top>=performance.getBoundingClientRect().bottom &&
                                settings.getBoundingClientRect().top>=positions.getBoundingClientRect().bottom;
                        }""")
                        summary.click()
                        expect(page.locator("#holdings")).to_be_visible()
                        expect(page.locator("#flex-form")).to_be_visible()
                        expect(page.locator("#flex-query")).to_be_editable()
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                        summary.click()
                        expect(page.locator("#flex-form")).to_be_hidden()
                        page.locator("#theme-toggle").click()
                    summary.click()
                    expect(page.locator("#profit")).to_have_text("—")
                    page.locator("#benchmark").select_option("sp500")
                    expect(page.locator("#benchmark-path")).to_have_attribute("d",re.compile("^M"))
                    expect(page.locator("#portfolio-path")).to_have_attribute("d","")
                    expect(page.locator("#benchmark-return")).to_have_text("+10.00%")
                    expect(page.locator("#matched-portfolio-metric")).to_be_hidden()
                    expect(page.locator("#benchmark-summary-period")).to_contain_text("Index only")
                    page.locator("#benchmark").select_option("")
                    expect(page.locator("#benchmark-summary")).to_be_hidden()
                    expect(page.locator("#history-import-form")).to_have_count(0)
                    session=context.request.get(app.origin+"/api/session").json()
                    assert context.request.post(app.origin+"/api/history/import",data={"xml":"synthetic"},headers={"Origin":app.origin,"X-CSRF-Token":session["csrf"]}).status==405
                    # One-time sync configuration via the real browser form.
                    page.locator("#flex-token").fill("synthetic-token-123")
                    page.locator("#flex-query").fill("1234")
                    with page.expect_response(lambda r:r.url.endswith("/api/history/sync")) as configured:
                        page.locator("#flex-form button[type=submit]").click()
                    assert configured.value.status==200
                    expect(page.locator("#flex-token")).to_have_value("")
                    wait_worker(sync,"ready")
                    assert calls==["SendRequest","GetStatement"]
                    # Trades backfill also uses fd/td windows and runs first;
                    # wait for the NAV gap-scan call specifically.
                    deadline=time.monotonic()+10
                    while {"fd":"20260101","td":"20260103"} not in gap_calls and time.monotonic()<deadline:time.sleep(.05)
                    assert {"fd":"20260101","td":"20260103"} in gap_calls,gap_calls
                    # Real scheduled worker, not a manual run_once call. The UI discovers it.
                    expect(page.locator("#profit")).to_have_text("NZ$ 50.00",timeout=30000)
                    expect(page.locator("#profit-return")).to_have_text("+25.00%")
                    expect(page.locator("#profit-return")).to_have_class("profit-return positive")
                    expect(page.locator("#profit-detail")).to_contain_text("Intraday (cash flows pending)")
                    # Only the indicative quote moves. No new statement, account
                    # callback, manual refresh, navigation or history reload.
                    broker.estimate="260.00"
                    page.wait_for_timeout(1500)
                    expect(page.locator("#nav")).to_have_text("250.00")
                    expect(page.locator("#valuation-stamp")).to_contain_text("IBKR NAV")
                    broker.nav="260.00"
                    expect(page.locator("#profit")).to_have_text("NZ$ 60.00")
                    expect(page.locator("#profit-return")).to_have_text("+30.00%")
                    expect(page.locator("#daily-pnl-amount")).to_have_text("NZ$ +40.00")
                    expect(page.locator("#daily-pnl-return")).to_have_text("+20.00%") # 40 / 200 cumulative net deposits
                    page.locator("#chart").press("ArrowRight")
                    page.locator("#chart").press("ArrowRight")
                    expect(page.locator("#chart-tooltip")).to_contain_text("2026-01-04 · Portfolio 30.00%")
                    broker.nav="270"
                    expect(page.locator("#profit-return")).to_have_text("+35.00%",timeout=10000)
                    expect(page.locator("#chart-tooltip")).to_contain_text("2026-01-04 · Portfolio 35.00%")
                    page.locator('[data-page="calendar"]').click()
                    expect(page.locator('[data-date="2026-01-04"] .pnl-cell-return')).to_have_text("+25.00%") # 50 / 200
                    # Native keyboard selection and a live NAV update must
                    # preserve the focused calendar button and year options.
                    day=page.locator('[data-date="2026-01-04"]')
                    day.focus()
                    day.evaluate("(el) => { window.testDay=el; window.testYearOption=document.querySelector('#pnl-year option'); }")
                    day.press("Enter")
                    expect(day).to_have_attribute('aria-pressed','true')
                    expect(day).to_be_focused()
                    expect(page.locator('#pnl-detail')).to_be_visible()
                    broker.nav="242"
                    expect(page.locator('[data-date="2026-01-04"] .pnl-cell-return')).to_have_text("+11.00%",timeout=10000)
                    expect(day).to_be_focused()
                    assert day.evaluate("(el) => el===window.testDay && document.querySelector('#pnl-year option')===window.testYearOption")
                    expect(day).to_have_attribute('aria-pressed','true')
                    expect(page.locator('#pnl-detail')).to_contain_text("+11.00%")
                    page.locator('[data-page="overview"]').click()
                    expect(page.locator("#daily-pnl-return")).to_have_text("+11.00%") # 22 / 200 cumulative net deposits
                    expect(page.locator("#profit-return")).to_have_text("+21.00%")
                    broker.estimate=None;broker.nav="250"
                    expect(page.locator("#nav")).to_have_text("250.00",timeout=10000)
                    expect(page.locator("#profit-return")).to_have_text("+25.00%")
                    expect(page.locator("#valuation-stamp")).to_contain_text("2026-01-04 11:00:00 ET")
                    page.locator('[data-range="YTD"]').click()
                    expected_profit=page.locator("#profit").inner_text()
                    expected_return=page.locator("#profit-return").inner_text()
                    page.locator('[data-page="calendar"]').click()
                    page.locator('[data-calendar-view="year"]').click()
                    assert float(page.locator("#pnl-total").inner_text().replace(",","").replace("−","-"))==float(expected_profit.replace("NZ$ ","").replace(",",""))
                    assert float(page.locator("#pnl-return").inner_text().replace("%","").replace("−","-"))==float(expected_return.replace("%",""))
                    expect(page.locator("#pnl-coverage")).to_contain_text("Intraday estimate")
                    page.locator('[data-page="overview"]').click()
                    page.locator('[data-range="ALL"]').click()
                    expect(page.locator("#performance-title")).to_have_text("Investment P&L — Since Inception")
                    expect(page.locator("#flex-status")).to_contain_text("自动同步正常")
                    expect(page.locator("#trades")).to_have_count(0)
                    page.reload()
                    expect(page.locator("#flex-form")).to_be_hidden()
                    summary.click()
                    expect(page.locator("#flex-form")).to_be_visible()
                    expect(page.locator("#flex-status")).to_contain_text("设置已保存")
                    expect(page.locator("#flex-query")).to_have_value("1234")
                    expect(page.locator("#flex-token")).to_have_value("")
                    expect(page.locator("#portfolio-path")).to_have_attribute("d",re.compile("^M.*L"))
                    expect(page.locator("#live-position-value")).to_have_count(0)
                    expect(page.locator("#position-market-value-100")).to_have_text("NZ$ 200.00")
                    expect(page.locator("#holdings .position > div:first-child > strong")).to_have_text(["LARGER","TEST","UNKNOWN"])
                    expect(page.get_by_role("columnheader",name="Net Liq %",exact=True)).to_be_visible()
                    expect(page.locator(".position-weight")).to_have_text(["82.00%","80.00%","—"])
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    # Changes from broker are reflected by polling, without clicks.
                    expect(page.locator("#updated")).to_have_count(0)
                    # Record actual UI animation and dashboard request timestamps.
                    page.evaluate("""() => { window.quoteAnimations=[]; window.quoteFrames=[]; const original=Element.prototype.animate; Element.prototype.animate=function(...args){window.quoteAnimations.push(this.id); if(this.id==='nav')window.quoteFrames.push({frames:args[0],duration:args[1].duration});return original.apply(this,args)} }""")
                    requests=[]
                    page.on("request",lambda r:requests.append(time.monotonic()) if r.url.endswith("/api/dashboard") else None)
                    broker.nav="260.00";broker.mark="210"
                    expect(page.locator("#nav")).to_have_text("260.00",timeout=15000)
                    expect(page.locator("#position-market-value-100")).to_have_text("NZ$ 210.00")
                    expect(page.locator("#holdings .position > div:first-child > strong")).to_have_text(["TEST","LARGER","UNKNOWN"])
                    expect(page.locator(".position-weight")).to_have_text(["80.77%","78.85%","—"])
                    assert {"nav","profit","profit-return","position-market-value-100"}.issubset(set(page.evaluate("window.quoteAnimations")))
                    assert page.evaluate("window.quoteFrames.some(x=>x.duration>=700&&x.frames[0].backgroundColor.includes('rgba'))")
                    page.wait_for_timeout(2400)
                    assert len(requests)>=2 and min(y-x for x,y in zip(requests,requests[1:]))<1.8
                    assert page.evaluate("window.quoteAnimations.filter(x=>x==='nav').length") == 1
                    page.evaluate("window.quoteAnimations=[]")
                    # NAV-only movement must update allocations, not flash unchanged holdings.
                    broker.nav="250"
                    expect(page.locator(".position-weight")).to_have_text(["84.00%","82.00%","—"],timeout=10000)
                    assert set(page.evaluate("window.quoteAnimations"))=={"nav","profit","profit-return"}
                    broker.nav="260.00"
                    expect(page.locator(".position-weight")).to_have_text(["80.77%","78.85%","—"],timeout=10000)
                    expect(page.locator("#profit")).to_have_text("NZ$ 60.00")
                    expect(page.locator("#profit-return")).to_have_text("+30.00%")
                    broker.nav="190"
                    expect(page.locator("#profit-return")).to_have_text("−5.00%",timeout=15000)
                    expect(page.locator("#profit-return")).to_have_class("profit-return negative")
                    broker.nav="260.00"
                    expect(page.locator("#profit-return")).to_have_text("+30.00%",timeout=15000)
                    page.locator("#benchmark").select_option("nasdaq100")
                    expect(page.locator("#benchmark-path")).to_have_attribute("d",re.compile("^M.*L"))
                    expect(page.locator("#benchmark-return")).to_have_text("+10.00%")
                    expect(page.locator("#matched-portfolio-return")).to_have_text("+30.00%")
                    expect(page.locator("#benchmark-portfolio-name")).to_contain_text("live TWR")
                    expect(page.locator("#benchmark-summary-period")).to_contain_text("Intraday estimate")
                    expect(page.locator("#benchmark-summary-period")).to_contain_text("Portfolio +10.00%")
                    broker.nav="190"
                    expect(page.locator("#matched-portfolio-return")).to_have_text("−5.00%",timeout=15000)
                    expect(page.locator("#benchmark-return")).to_have_text("+10.00%")
                    broker.nav="260"
                    expect(page.locator("#matched-portfolio-return")).to_have_text("+30.00%",timeout=15000)
                    expect(page.locator("#matched-portfolio-metric")).to_be_visible()
                    expect(page.locator("#benchmark-summary-name")).to_have_text("Nasdaq 100")
                    expect(page.locator("#benchmark-summary-period")).to_contain_text("2026-01-01 — 2026-01-03")
                    # Explicit preferences survive a document reload, including the
                    # selected page and calendar/ranking controls.
                    page.locator('[data-range="YTD"]').click()
                    page.locator('[data-page="calendar"]').click()
                    page.locator('[data-calendar-view="year"]').click()
                    page.locator('[data-calendar-metric="return"]').click()
                    page.locator('[data-page="ranking"]').click()
                    page.locator('#ranking-period').select_option('YTD')
                    page.locator('[data-ranking-mode="losses"]').click()
                    page.reload()
                    expect(page.locator('[data-view="ranking"]')).to_be_visible()
                    expect(page.locator('#ranking-period')).to_have_value('YTD')
                    expect(page.locator('[data-ranking-mode="losses"]')).to_have_attribute('aria-pressed','true')
                    page.locator('[data-page="calendar"]').click()
                    expect(page.locator('[data-calendar-view="year"]')).to_have_attribute('aria-pressed','true')
                    expect(page.locator('[data-calendar-metric="return"]')).to_have_attribute('aria-pressed','true')
                    page.locator('[data-page="overview"]').click()
                    expect(page.locator('#benchmark')).to_have_value('nasdaq100')
                    expect(page.locator('[data-range="YTD"]')).to_have_class('selected')
                    page.locator('[data-range="ALL"]').click()
                    page.evaluate("window.testIndexOption=document.querySelector('#benchmark option[value=nasdaq100]')")
                    broker.nav="261.00"
                    expect(page.locator("#nav")).to_have_text("261.00",timeout=15000)
                    expect(page.locator("#profit")).to_have_text("NZ$ 61.00")
                    assert page.evaluate("window.testIndexOption===document.querySelector('#benchmark option[value=nasdaq100]')")
                    expect(page.locator("#benchmark")).to_have_value("nasdaq100")
                    broker.nav="260.00"
                    expect(page.locator("#profit")).to_have_text("NZ$ 60.00",timeout=15000)
                    page.locator("#chart").scroll_into_view_if_needed()
                    box=page.locator("#chart").bounding_box()
                    page.touchscreen.tap(box["x"]+box["width"]*.95,box["y"]+box["height"]*.4)
                    expect(page.locator("#chart-tooltip")).to_contain_text("2026-01-04")
                    # In the mobile scroll container, a live update must not
                    # clear/reinsert already-painted values or the active chart cursor.
                    page.locator("#theme-toggle").click()
                    expect(page.locator("html")).to_have_attribute("data-theme","wuxia")
                    assert page.locator(".ink-landscape").evaluate("el => getComputedStyle(el).position") == "absolute"
                    assert page.locator(".shell>aside").evaluate("el => getComputedStyle(el).backdropFilter") == "none"
                    page.evaluate("""() => {
                        const flow=document.querySelector('#profit-flow'), cursor=document.querySelector('#crosshair');
                        window.scrollPaintFixture={flow:flow.firstChild, cursor, mutations:[]};
                        const observer=new MutationObserver(entries=>window.scrollPaintFixture.mutations.push(...entries.map(e=>e.attributeName||e.type)));
                        observer.observe(flow,{childList:true,subtree:true,characterData:true});
                        observer.observe(cursor,{attributes:true,attributeFilter:['hidden']});
                        window.scrollPaintFixture.observer=observer;
                        document.querySelector('.shell>main').scrollTop=0;
                    }""")
                    broker.nav="262.00"
                    expect(page.locator("#profit")).to_have_text("NZ$ 62.00",timeout=15000)
                    page.evaluate("""() => {const main=document.querySelector('.shell>main');main.scrollTop=main.scrollHeight;}""")
                    broker.nav="260.00"
                    expect(page.locator("#profit")).to_have_text("NZ$ 60.00",timeout=15000)
                    page.locator("#chart").scroll_into_view_if_needed()
                    expect(page.locator("#chart-tooltip")).to_contain_text("2026-01-04")
                    assert page.evaluate("""() => {
                        const f=window.scrollPaintFixture;
                        f.observer.disconnect();
                        return f.mutations.length===0 && f.flow===document.querySelector('#profit-flow').firstChild &&
                            f.cursor===document.querySelector('#crosshair') && !f.cursor.hasAttribute('hidden');
                    }"""), "Live polling re-painted an unchanged cash flow or cleared the selected chart cursor while scrolling"
                    # Cold authenticated reload: sample the first scrollable
                    # frames, rather than waiting for entrance animations to settle.
                    # Playwright WebKit is not a physical iPhone raster test.
                    page.evaluate("sessionStorage.setItem('radColdScrollTest','1')")
                    page.add_init_script("""(() => {
                        if(sessionStorage.getItem('radColdScrollTest')!=='1')return;
                        sessionStorage.removeItem('radColdScrollTest');
                        const samples=[];
                        window.radColdScrollSamples=samples;
                        const fractions=[0, .8, .2, 1, .4, 0, 1, 0];
                        function sample(){
                            const main=document.querySelector('.shell>main');
                            const nav=document.querySelector('.shell>aside');
                            const view=document.querySelector('[data-view="overview"]');
                            const workspace=document.querySelector('#workspace');
                            if(!main||!nav||!view||!workspace||workspace.hidden||view.hidden||
                                main.scrollHeight<=main.clientHeight){requestAnimationFrame(sample);return;}
                            const max=main.scrollHeight-main.clientHeight;
                            main.scrollTop=max*fractions[samples.length];
                            const style=getComputedStyle(view);
                            const cards=[...view.querySelectorAll('.card')];
                            samples.push({
                                top:main.scrollTop,max,nav:nav.getBoundingClientRect().bottom,
                                viewport:innerHeight,root:scrollY,opacity:Number(style.opacity),
                                transform:style.transform,animation:style.animationName,
                                cardMotion:cards.some(el=>el.getAnimations().some(a=>a.playState==='running')),
                                visibleCards:cards.filter(el=>{
                                    const rect=el.getBoundingClientRect();
                                    return rect.height>0&&rect.bottom>0&&rect.top<main.clientHeight&&
                                        Number(getComputedStyle(el).opacity)===1;
                                }).length
                            });
                            if(samples.length<fractions.length)requestAnimationFrame(sample);
                        }
                        requestAnimationFrame(sample);
                    })();""")
                    page.reload(wait_until="domcontentloaded")
                    # Poll the same predicate by direct evaluation; Playwright's
                    # wait_for_function internally evaluates a string, which the
                    # production CSP correctly rejects. Do not relax the CSP.
                    deadline=time.monotonic()+15
                    while time.monotonic()<deadline:
                        if page.evaluate("() => window.radColdScrollSamples?.length===8"):
                            break
                        page.wait_for_timeout(50)
                    assert page.evaluate("() => window.radColdScrollSamples?.length===8"), "Cold-start scroll frames missing"
                    samples=page.evaluate("window.radColdScrollSamples")
                    assert samples[1]["top"]>0 and samples[-1]["top"]==0, samples
                    assert all(s["root"]==0 and abs(s["nav"]-s["viewport"])<=2 and
                        s["opacity"]==1 and s["transform"]=="none" and s["animation"]=="none" and
                        not s["cardMotion"] for s in samples), samples
                    assert any(s["visibleCards"]>0 for s in samples), samples
                    for selector in (".ink-far-ridge",".ink-near-ridge",".ink-wind"):
                        assert page.locator(selector).evaluate(
                            "el => getComputedStyle(el).filter==='none' && getComputedStyle(el).animationName==='none'")
                    expect(page.locator("#nav")).to_have_text("260.00")
                    expect(page.locator("#holdings .position")).to_have_count(3)
                    page.locator("#theme-toggle").click()
                    # Failed next sync must preserve existing history and expose error code.
                    reports.append(FlexFailure("flex_1012"));now[0]+=86401
                    wait_worker(sync,"failed")
                    assert calls==["SendRequest","GetStatement"]*2
                    page.reload()
                    expect(page.locator("#flex-form")).to_be_hidden()
                    summary.click()
                    expect(page.locator("#flex-form")).to_be_visible()
                    expect(page.locator("#flex-status")).to_contain_text("flex_1012",timeout=15000)
                    expect(page.locator("#profit")).to_have_text("NZ$ 60.00")
                    # A successful retry clears the error; disabling removes credentials only.
                    reports.append(NEXT_XML);now[0]+=21601
                    wait_worker(sync,"ready")
                    assert calls==["SendRequest","GetStatement"]*3
                    page.reload()
                    expect(page.locator("#flex-form")).to_be_hidden()
                    summary.click()
                    expect(page.locator("#flex-form")).to_be_visible()
                    expect(page.locator("#flex-status")).to_contain_text("自动同步正常")
                    expect(page.locator("#trades")).to_have_count(0)
                    expect(page.locator("#profit")).to_have_text("NZ$ 35.00")
                    expect(page.locator("#daily-pnl-amount")).to_have_text("NZ$ +15.00")
                    expect(page.locator("#daily-pnl-return")).to_have_text("+6.52%") # 15 / 230 confirmed net deposits
                    expect(page.locator("#daily-pnl-detail")).to_contain_text("Confirmed 2026-01-04")
                    expect(page.locator("#profit-detail")).to_contain_text("Net Deposits & Withdrawals NZ$ 230.00")
                    expect(page.locator("#profit-detail")).not_to_contain_text("Intraday (cash flows pending)")
                    assert store.read("U123")["portfolio"][-1]["deposits"]=="230"
                    with page.expect_response(lambda r:r.url.endswith("/api/history/sync")) as disabled:
                        page.locator("#flex-disable").click()
                    assert disabled.value.status==200
                    assert not (root/"flex.json").exists()
                    assert len(store.read("U123")["portfolio"])==3
                    now[0]+=86401
                    time.sleep(.15)
                    assert len(calls)==6
                    # Real API rejects missing CSRF, and another browser remains unauthenticated.
                    assert context.request.post(app.origin+"/api/history/sync",data={"disable":True},headers={"Origin":app.origin}).status==403
                    assert guest.request.get(app.origin+"/api/history").status==401
                    logs=context.request.get(app.origin+"/api/events").json()
                    assert "synthetic-token-123" not in json.dumps(logs)
                    assert any(e.get("event")=="flex_sync" and e.get("code")=="flex_1012" for e in logs["events"])
                    assert page.evaluate("Object.keys(localStorage).every(k=>k==='rad-trader-ui-v1')&&sessionStorage.length===0")
                    cached=page.evaluate("JSON.parse(localStorage.getItem('rad-trader-ui-v1'))")
                    assert cached["benchmark"]=="nasdaq100" and cached["range"]=="ALL"
                    assert cached["theme"]=="fallout" # only the explicit, validated UI setting
                    assert set(cached)<= {"range","benchmark","page","calendarDate","calendarSelected","calendarView","calendarMetric","rankingPeriod","rankingMode","theme"}
                    expect(page.locator(".connection-tools")).to_have_attribute("open","")
                    page.locator("#logout").click()
                    expect(page.locator("#login-card")).to_be_visible()
                    expect(page.locator("#profit")).to_have_text("—")
                    expect(page.locator("#profit-return")).to_have_text("—")
                    expect(page.locator("#nav")).to_have_text("—")
                    expect(page.locator("#valuation-stamp")).to_have_text("")
                    expect(page.locator("#account-mode")).not_to_have_attribute("title",re.compile(".+"))
                    assert context.request.get(app.origin+"/api/history").status==401
                    assert not errors,errors
                    print(f"{name}: history empty/index-only, wrong account denial, Flex configure/sync, live NAV/holdings/gain, index touch, failure/retry/disable, CSRF/guest denial, redacted logs and logout PASS")
                finally:
                    stop.set()
                    guest.close();context.close();browser.close()
                    server.shutdown();server.server_close();thread.join()

if __name__=="__main__":run()
