"""Mobile manual trade workflow through authenticated HTTP, synthetic broker."""
import os
import threading
import tempfile
from pathlib import Path
from types import SimpleNamespace
from http.server import ThreadingHTTPServer
from playwright.sync_api import sync_playwright, expect
from rad.manual_trade import ManualTrade, ManualJournal
from rad.server import App, handler
from rad.engine import Engine
from rad.journal import Journal
from fakes import FakeBroker, history_fixture
from rad.history_import import PrivateHistory, atomic_json
from test_trade_history import report, trade

class PaperFixture(FakeBroker):
    account="DU123"
    api_permission="unverified"
    margin_enabled=False
    margin_matrix_enabled=True
    margin_insufficient=False
    native_only=False
    preview_release=None
    preview_started=None
    recent_release=None
    recent_started=None
    defer_cancel=False
    decline_edit=False
    cancel_calls=0
    def manual_api_state(self):return self.api_permission
    def history_identity(self):return self.account
    def snapshot(self):
        value=super().snapshot()
        value["holdings"][0]["broker_avg_cost"]="80"
        return value
    def recent_trade_history(self):
        if self.recent_release is not None:
            self.recent_started.set()
            assert self.recent_release.wait(20), "test did not release recent execution download"
        return {"status":"ready","rows":[]}
    def manual_contract(self,symbol):return {"symbol":symbol,"currency":"USD","conid":"100","primary":"NASDAQ"}
    def manual_whatif(self,order,contract):
        if self.preview_release is not None:
            self.preview_started.set()
            assert self.preview_release.wait(20), "test did not release slow preview"
        self.api_permission="enabled"
        result={"commission":"1","maximum":"2","currency":"USD","margin_impact":"20","margin_currency":"NZD"}
        if order["price"]=="20":
            result.update(commission="2",fee_source="broker_upper_bound")
        if self.margin_enabled and self.margin_matrix_enabled:
            matrix={"initial_margin":{"current":"100","change":"60","after":"160"},
                    "maintenance_margin":{"current":"80","change":"50","after":"130"},
                    "equity_with_loan":{"current":"1000","change":"-1","after":"999"}}
            if self.margin_insufficient:
                matrix["equity_with_loan"]={"current":"100","change":"-1","after":"99"}
            result["margin"]={"currency":"NZD",**matrix,"outside_rth":matrix}
        return result
    def manual_quote(self,contract):return self.quote(contract["conid"])
    def manual_snapshot(self):
        snapshot={**self.snapshot(),"gross_nzd":"2000","cash_account":not self.margin_enabled,"margin_account":self.margin_enabled}
        if self.native_only:
            snapshot["cash"]["USD"].update(balance_source="broker_native_balance",settled_source="unverified",settled=None)
        return snapshot
    def manual_orders_snapshot(self):
        if self.api_permission!="enabled":
            from rad.risk import Rejected
            self.api_permission="read_only"
            raise Rejected("fixture Paper gateway is read-only until the attended preview")
        return self.snapshot()
    def manual_submit(self,order,contract,ref):
        self.submit_calls+=1
        order_id=str(122+self.submit_calls);perm_id=str(455+self.submit_calls)
        self.rows=[{"id":order_id,"ref":ref,"symbol":order["symbol"],"side":order["side"],"quantity":str(order["quantity"]),
                    "filled":"0","type":order["type"],"currency":"USD","conid":contract["conid"],"price":order["price"],"status":"Submitted","active":True,"session":order["session"],"tif":order["tif"],"observed":True,"filled_verified":True,"modifiable":True,"perm_id":perm_id}]
        return {"order_id":order_id,"status":"Submitted","perm_id":perm_id}
    def manual_amend(self,original,order,contract):
        assert self.rows[0]["id"]==original["id"] and self.rows[0]["ref"]==original["ref"]
        self.amend_calls=getattr(self,"amend_calls",0)+1
        if self.decline_edit:return {"order_id":original["id"],"amend_rejected":True}
        self.rows[0].update(quantity=str(order["quantity"]),price=order["price"],type=order["type"],tif=order["tif"])
        return {"order_id":original["id"],"status":"Edit acknowledged by broker"}
    def manual_cancel(self,oid,ref,perm_id=None,original=None):
        self.cancel_calls+=1
        assert self.rows[0]["id"]==oid and self.rows[0]["ref"]==ref
        if self.defer_cancel:self.rows[0].update(status="PendingCancel")
        else:self.rows[0].update(active=False,status="Cancelled")
        return {"status":"Cancel requested; broker confirmation pending"}

def theme_capture(page, name, label, locator=None):
    destination=os.environ.get("RAD_THEME_SCREENSHOTS")
    if not destination:return
    path=Path(destination)/f"{name}-{label}.png"
    path.parent.mkdir(parents=True,exist_ok=True)
    (locator or page).screenshot(path=str(path),animations="disabled")

def check_theme_viewport(page):
    for width in (320,375,402,430):
        page.set_viewport_size({"width":width,"height":874})
        button=page.locator("#theme-toggle").bounding_box()
        assert button and button["width"]>=44 and button["height"]>=44
        assert button["x"]>=0 and button["x"]+button["width"]<=width+1
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    page.set_viewport_size({"width":402,"height":874})

def check_mobile_tabbar(page):
    # The native document must not scroll with the app; only main scrolls.
    main=page.locator("main")
    bar=page.locator("aside")
    main.evaluate("(el)=>el.scrollTop=0")
    before=bar.bounding_box()
    assert before and abs(before["y"]+before["height"]-page.evaluate("innerHeight"))<=2
    assert main.evaluate("(el)=>el.scrollHeight>el.clientHeight")
    main.evaluate("(el)=>el.scrollTop=el.scrollHeight")
    assert main.evaluate("(el)=>el.scrollTop")>0
    assert page.evaluate("window.scrollY")==0
    after=bar.bounding_box()
    assert after and abs(after["y"]-before["y"])<=1
    assert page.locator('[data-page="trade-history"]').evaluate("""(el)=>{
      const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
    }""")
    main.evaluate("(el)=>el.scrollTop=0")
    assert abs(bar.bounding_box()["y"]-before["y"])<=1

def switch_theme(page, theme):
    page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme",theme)
    expect(page.locator("#theme-toggle")).to_have_attribute("aria-pressed",str(theme=="wuxia").lower())
    assert page.evaluate("JSON.parse(localStorage.getItem('rad-trader-ui-v1')).theme")==theme

def check_chart_series(page):
    # Colors, line patterns and return values must identify the same series.
    # CSS-pixel stroke widths stay readable even in the narrow phone SVG.
    styles=page.evaluate("""() => {
      const series=(path, value, swatch) => {
        const line=getComputedStyle(document.querySelector(path));
        const legend=[...document.querySelectorAll('.performance-card '+swatch)]
          .filter(el=>el.getClientRects().length>0)
          .map(el=>{const css=getComputedStyle(el);return [css.borderTopColor,css.borderTopStyle]});
        return {stroke:line.stroke,width:parseFloat(line.strokeWidth),
          dash:line.strokeDasharray,vector:line.vectorEffect,
          value:getComputedStyle(document.querySelector(value)).color,legend};
      };
      return {portfolio:series('#portfolio-path','#matched-portfolio-return','.dot.green'),
        benchmark:series('#benchmark-path','#benchmark-return','.dot.blue')};
    }""")
    a,b=styles["portfolio"],styles["benchmark"]
    assert a["stroke"] != b["stroke"]
    for series, pattern in ((a,"solid"),(b,"dashed")):
        assert series["stroke"]==series["value"],series
        assert series["legend"]==[[series["stroke"],pattern]],series
        assert series["width"]>=2 and series["vector"]=="non-scaling-stroke",series
    assert a["dash"]=="none" and b["dash"]!="none",styles

    # With no comparison, the fallback portfolio legend alone is visible,
    # and still uses the exact stroke color and solid line pattern.
    page.locator("#benchmark").select_option("")
    expect(page.locator("#benchmark-summary")).not_to_be_visible()
    expect(page.locator(".performance-card .legend .dot.green")).to_be_visible()
    expect(page.locator(".performance-card .legend .dot.blue")).not_to_be_visible()
    assert page.locator(".performance-card .legend .dot.green").evaluate("""(el)=>
        getComputedStyle(el).borderTopColor===getComputedStyle(document.querySelector("#portfolio-path")).stroke &&
        getComputedStyle(el).borderTopStyle==="solid" """)
    page.locator("#benchmark").select_option("sp500")
    expect(page.locator("#benchmark-summary")).to_be_visible()
    expect(page.locator(".performance-card .legend")).not_to_be_visible()

def run():
    with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
        root=Path(tmp)
        for name in os.environ.get("RAD_TEST_BROWSERS","chromium,webkit").split(","):
            broker=PaperFixture()
            service=ManualTrade(broker,ManualJournal(root/(name+"-orders.json")))
            private=PrivateHistory(root/(name+"-history"))
            data={**history_fixture(),"account_opened":"2026-01-01","confirmed_through":"2026-01-03","inception":True}
            atomic_json(private.path(broker.account),data)
            rows=(trade("buy1","20260101",10,100,-1,"BUY",conid="100",symbol="TEST")
                  +trade("sell1","20260102",-5,130,-1,"SELL",conid="100",symbol="TEST")
                  +trade("buy2","20260103",5,90,-1,"BUY",conid="100",symbol="TEST"))
            private.archive(broker.account,report("20260101","20260103",rows).decode())
            app=App(Engine(broker,Journal(root/(name+"-state")),{"USD":"2"}),"fixture","http://127.0.0.1",
                    history_store=private,manual_factory=lambda broker,account:service)
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(app))
            app.origin=f"http://127.0.0.1:{server.server_port}"
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                executable=os.environ.get("RAD_CHROMIUM_PATH") if name=="chromium" else None
                browser=getattr(p,name).launch(headless=True,executable_path=executable)
                context=browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
                page=context.new_page();errors=[]
                page.on("pageerror",lambda _:errors.append(True))
                page.goto(app.origin)
                expect(page.locator("html")).to_have_attribute("data-theme","fallout")
                theme_capture(page,name,"login-fallout")
                check_theme_viewport(page)
                page.locator("#theme-toggle").focus()
                page.locator("#theme-toggle").press("Enter")
                expect(page.locator("html")).to_have_attribute("data-theme","wuxia")
                expect(page.locator("#theme-toggle")).to_have_attribute("aria-pressed","true")
                theme_capture(page,name,"login-wuxia")
                check_theme_viewport(page)
                page.reload()
                expect(page.locator("html")).to_have_attribute("data-theme","wuxia")
                page.emulate_media(reduced_motion="reduce")
                assert page.locator(".ink-landscape").evaluate("(el)=>getComputedStyle(el).animationName")== "none"
                page.emulate_media(reduced_motion="no-preference")
                page.locator("#password").fill("fixture")
                page.locator("#entry-button").click()
                expect(page.locator("#workspace")).to_be_visible()
                expect(page.locator("#connection")).to_have_text("已连接 · 权限待核实")
                expect(page.locator('[data-page="strategies"]')).to_have_count(0)
                expect(page.locator(".position-average-cost")).to_contain_text("USD 80")
                expect(page.locator(".position-effective-cost")).to_contain_text("USD 80.3")
                page.locator("#benchmark").select_option("sp500")
                expect(page.locator("#benchmark-path")).to_have_attribute("d",__import__("re").compile("M"))
                expect(page.locator("#benchmark-summary")).to_be_visible()
                check_theme_viewport(page)
                check_chart_series(page)
                # Primary metrics and the plot precede the collapsed explanations.
                details=page.locator(".performance-details")
                expect(page.locator("#profit-freshness")).to_be_visible()
                expect(page.locator("#profit-flow")).to_be_visible()
                expect(page.locator("#profit-return")).to_be_visible()
                expect(page.locator("#benchmark-freshness")).to_be_visible()
                expect(page.locator("#profit-detail")).not_to_be_visible()
                expect(page.locator("#benchmark-summary-period")).not_to_be_visible()
                assert details.evaluate("(el)=>Boolean(document.querySelector('#chart-wrap').compareDocumentPosition(el)&Node.DOCUMENT_POSITION_FOLLOWING)")
                assert page.locator(".performance-card .legend").is_hidden()
                page.locator("#profit-summary").press("Enter")
                expect(page.locator("#profit-detail")).to_be_visible()
                expect(page.locator("#benchmark-summary-period")).to_be_visible()
                page.locator("#profit-summary").press("Enter")
                expect(page.locator("#profit-detail")).not_to_be_visible()
                theme_capture(page,name,"overview-wuxia")
                theme_capture(page,name,"performance-wuxia",page.locator(".performance-card"))
                assert page.locator("#wuxia-page-title").inner_text()=="江湖账"
                expect(page.locator('[data-page="overview"] .wuxia-icon')).to_be_visible()
                page.set_viewport_size({"width":1280,"height":900})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                check_chart_series(page)
                theme_capture(page,name,"desktop-wuxia")
                page.set_viewport_size({"width":402,"height":874})
                portfolio=page.locator("#portfolio-path")
                values=lambda: [page.locator("#"+key).inner_text() for key in ("nav","cash","profit")]
                before=values();curve=portfolio.get_attribute("d");ink=portfolio.evaluate("(el)=>getComputedStyle(el).stroke")
                switch_theme(page,"fallout")
                assert values()==before and portfolio.get_attribute("d")==curve
                assert portfolio.evaluate("(el)=>getComputedStyle(el).stroke")!=ink
                check_chart_series(page)
                check_mobile_tabbar(page)
                theme_capture(page,name,"overview-fallout")
                expect(page.locator("#wuxia-page-title")).not_to_be_visible()
                expect(page.locator('[data-page="overview"] .wuxia-icon')).not_to_be_visible()
                switch_theme(page,"wuxia")
                assert values()==before and portfolio.get_attribute("d")==curve
                check_mobile_tabbar(page)
                for view in ("calendar","ranking","trade","trade-history"):
                    page.locator(f'[data-page="{view}"]').click()
                    expect(page.locator(f'[data-view="{view}"]')).to_be_visible()
                    check_theme_viewport(page)
                    switch_theme(page,"fallout")
                    expect(page.locator(f'[data-page="{view}"]')).to_have_attribute("aria-current","page")
                    switch_theme(page,"wuxia")
                    expect(page.locator(f'[data-view="{view}"]')).to_be_visible()
                    theme_capture(page,name,view+"-wuxia")
                assert broker.submit_calls==0
                page.locator('[data-page="trade-history"]').click()
                expect(page.locator("#trade-history-availability")).to_be_visible()
                expect(page.locator("#trade-history-availability")).to_contain_text("Confirmed")
                expect(page.locator("#trade-history-status")).not_to_be_visible()
                page.locator(".history-details summary").press("Enter")
                expect(page.locator("#trade-history-status")).to_be_visible()
                expect(page.locator("#trade-history-status")).to_contain_text("Execution coverage from inception")
                page.locator(".history-details summary").press("Enter")
                expect(page.get_by_text("Report coverage & cost basis",exact=True)).to_have_count(0)
                expect(page.locator("#trade-history-from")).to_have_value("")
                expect(page.locator("#trade-history-to")).to_have_value("")
                expect(page.locator(".trade-date-placeholder").filter(has_text="Present")).to_be_visible()
                default_dates=page.evaluate("""async ()=>{
                  const {tradeHistoryDateRange}=await import('/model.js');
                  return tradeHistoryDateRange();
                }""")
                expect(page.locator("#trade-history-from-default")).to_be_visible()
                expect(page.locator("#trade-history-from-default")).to_have_text(default_dates["from"])
                expect(page.locator("#trade-history-from")).to_have_attribute("aria-label",f'From (default {default_dates["from"]})')
                expected_default=sum(default_dates["from"]<=d<=default_dates["to"] for d in ("2026-01-01","2026-01-02","2026-01-03"))
                expect(page.locator(".trade-history-row")).to_have_count(expected_default)
                page.locator("#trade-history-to").fill("2026-01-03")
                page.locator("#trade-history-to").blur()
                expect(page.locator("#trade-history-from-default")).to_have_text("2025-12-30")
                expect(page.locator("#trade-history-from")).to_have_value("")
                expect(page.locator(".trade-history-row")).to_have_count(3)

                expect(page.locator("#trade-history-side")).not_to_be_visible()
                page.locator("#trade-history-filters-summary").press("Enter")
                expect(page.locator("#trade-history-side")).to_be_visible()
                # iOS WebKit date widgets have intrinsic minimum sizes. Ensure
                # actual bounding boxes remain contained and do not overlap,
                # including filled native dates at narrow/mobile viewports.
                for width in (320,375,402,430):
                    page.set_viewport_size({"width":width,"height":874})
                    page.locator("#trade-history-from").fill("2026-01-01")
                    page.locator("#trade-history-to").fill("2026-01-03")
                    grid=page.locator(".trade-history-controls").bounding_box()
                    boxes=[page.locator("#"+key).bounding_box() for key in (
                        "trade-history-symbol","trade-history-side","trade-history-currency",
                        "trade-history-sort","trade-history-from","trade-history-to")]
                    assert grid and all(box is not None for box in boxes)
                    font_sizes=page.locator(".trade-history-controls input, .trade-history-controls select").evaluate_all("(els)=>els.map(e=>parseFloat(getComputedStyle(e).fontSize))")
                    assert all(size>=16 for size in font_sizes)
                    for a in boxes:
                        assert a["x"]>=grid["x"]-1 and a["x"]+a["width"]<=grid["x"]+grid["width"]+1
                    for i,a in enumerate(boxes):
                        for b in boxes[i+1:]:
                            overlap=(min(a["x"]+a["width"],b["x"]+b["width"])-max(a["x"],b["x"])>1 and
                                     min(a["y"]+a["height"],b["y"]+b["height"])-max(a["y"],b["y"])>1)
                            assert not overlap
                # Explicit older range still exposes the full synthetic archive.
                page.locator("#trade-history-from").fill("2026-01-01")
                page.locator("#trade-history-to").fill("")
                page.locator("#trade-history-to").blur()
                expect(page.locator(".trade-date-placeholder").filter(has_text="Present")).to_be_visible()
                page.locator("#trade-history-to").fill("2026-01-03")
                expect(page.locator(".trade-date-placeholder").filter(has_text="Present")).to_be_hidden()
                page.set_viewport_size({"width":402,"height":874})
                executions=page.locator(".trade-history-row")
                expect(executions).to_have_count(3)
                expect(executions.first).to_contain_text("2026-01-03")
                expect(executions.first.locator("summary")).to_contain_text("BUY")
                expect(executions.first.locator("summary")).to_contain_text("5 shares × USD 90")
                expect(executions.locator(".trade-history-details").first).not_to_be_visible()
                executions.first.locator("summary").press("Enter")
                expect(executions.first.locator(".trade-history-details")).to_be_visible()
                expect(executions.first.locator(".trade-history-details")).to_contain_text("Commission")
                expect(executions.first.locator(".trade-history-details")).to_contain_text("Proceeds")
                expect(executions.first.locator(".trade-history-details")).to_contain_text("Confirmed Flex")
                privacy=page.get_by_role('button',name='Hide amounts')
                privacy.click()
                expect(executions.first.locator('.trade-history-price')).to_be_hidden()
                expect(executions.first.locator('.trade-history-value .private-amount')).to_be_hidden()
                expect(executions.first.locator('.trade-history-details .private-amount').first).to_be_hidden()
                expect(executions.first.locator('.trade-history-identity strong')).to_be_visible()
                expect(executions.first.locator('.trade-history-value small')).to_be_visible()
                privacy.click()
                expect(executions.first.locator('.trade-history-price')).to_be_visible()
                expect(executions.first.locator('.trade-history-details .private-amount').first).to_be_visible()
                # A real refresh of unchanged data must preserve native option
                # nodes, open disclosure and keyboard focus, not just text.
                expect(page.locator("#trade-history-recent-status")).to_contain_text("TWS download")
                option=page.locator('#trade-history-currency option[value="USD"]').element_handle()
                summary=executions.first.locator("summary").element_handle()
                assert option and summary
                summary.focus()
                broker.recent_started=threading.Event()
                broker.recent_release=threading.Event()
                recent_dashboard_requests=[]
                def observe_recent_dashboard(request):
                    if request.url.endswith("/api/dashboard"):
                        recent_dashboard_requests.append(request.url)
                page.on("request",observe_recent_dashboard)
                try:
                    page.locator("#trade-history-recent-refresh").evaluate("(el)=>el.click()")
                    expect(page.locator("#trade-history-recent-status")).to_contain_text("Checking recent")
                    assert broker.recent_started.wait(5)
                    recent_dashboard_requests.clear()
                    page.wait_for_timeout(5200)
                    assert not recent_dashboard_requests, "background polls competed with execution download"
                    assert page.locator("#auto-refresh-status").evaluate("(el)=>el.hidden")
                finally:
                    broker.recent_release.set()
                    broker.recent_release=None
                expect(page.locator("#trade-history-recent-status")).to_contain_text("TWS download")
                if not recent_dashboard_requests:
                    page.wait_for_event("request",predicate=lambda req:req.url.endswith("/api/dashboard"),timeout=5000)
                page.remove_listener("request",observe_recent_dashboard)
                page.locator("#auto-refresh-status:not([hidden])").wait_for(state="attached")
                assert option.evaluate("(el)=>el.isConnected")
                assert summary.evaluate("(el)=>el.isConnected && document.activeElement===el && el.parentElement.open")
                executions.first.locator("summary").press("Space")
                expect(executions.first.locator(".trade-history-details")).not_to_be_visible()
                for width in (320,375,402,430):
                    page.set_viewport_size({"width":width,"height":874})
                    assert page.locator(".trade-history-summary").first.evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.set_viewport_size({"width":402,"height":874})
                page.locator("#trade-history-sort").select_option("date-asc")
                expect(executions.first).to_contain_text("2026-01-01")
                page.locator("#trade-history-side").select_option("SELL")
                expect(executions).to_have_count(1)
                expect(executions.first).to_contain_text("2026-01-02")
                page.locator("#trade-history-symbol").fill("NO_MATCH")
                expect(executions).to_have_count(0)
                page.locator("#trade-history-symbol").fill("")
                page.locator("#trade-history-side").select_option("")
                expect(executions).to_have_count(3)
                page.locator('[data-page="trade"]').click()
                expect(page.locator('[data-view="trade"]')).to_be_visible()
                expect(page.locator("#trade-mode")).to_have_text("PAPER · simulated · Verify API with Preview (no order)")
                expect(page.locator("#trade-orders-list")).to_contain_text("Paper order status not verified")
                expect(page.locator("#trade-new")).to_be_enabled()
                expect(page.locator("#trade-submit")).to_be_disabled()
                expect(page.locator("#trade-dialog")).not_to_be_visible()
                privacy.click()
                expect(page.locator("#trade-new")).to_be_hidden()
                expect(page.get_by_role('heading',name='Amounts hidden')).to_be_visible()
                expect(page.locator("#trade-dialog")).not_to_be_visible()
                privacy.click()
                expect(page.locator("#trade-new")).to_be_visible()
                page.locator("#trade-new").click()
                expect(page.locator("#trade-dialog")).to_be_visible()
                for width in (320,375,402,430):
                    page.set_viewport_size({"width":width,"height":874})
                    box=page.locator("#trade-dialog").bounding_box()
                    assert box and box["x"]>=0 and box["x"]+box["width"]<=width+1
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    sizes=page.locator("#trade-form input, #trade-form select").evaluate_all("(els)=>els.map(e=>parseFloat(getComputedStyle(e).fontSize))")
                    assert all(size>=16 for size in sizes), "Mobile Safari input zoom protection"
                page.set_viewport_size({"width":402,"height":874})
                page.locator("#trade-symbol").fill("TEST")
                page.locator("#trade-price").fill("9999")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-preview-blockers")).to_contain_text("Insufficient settled cash")
                # Fresh dashboard permission reflects the preview even before
                # the 15s order-list poll; blocked preview still cannot submit.
                expect(page.locator("#trade-mode")).to_have_text("PAPER · simulated · Manual API verified")
                expect(page.locator("#trade-submit")).to_be_disabled()
                assert broker.submit_calls==0
                page.locator("#trade-price").fill("20")
                page.locator("#trade-side").select_option("SELL")
                page.locator("#trade-quantity").fill("100")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-preview-blockers")).to_contain_text("short selling")
                expect(page.locator("#trade-submit")).to_be_disabled()
                page.locator("#trade-side").select_option("BUY")
                page.locator("#trade-quantity").fill("1")
                page.locator("#trade-session").select_option("ALL_DAY")
                # An attended preview occupies the broker read lane. Reproduce the
                # real Paper contention for longer than the dashboard's 4s timeout.
                broker.preview_started=threading.Event()
                broker.preview_release=threading.Event()
                dashboard_requests=[]
                def observe_dashboard(request):
                    if request.url.endswith("/api/dashboard"):
                        dashboard_requests.append(request.url)
                page.on("request",observe_dashboard)
                page.locator("#trade-preview").click()
                try:
                    expect(page.locator("#trade-message")).to_have_text("Requesting IBKR preview…")
                    assert broker.preview_started.wait(5)
                    dashboard_requests.clear()
                    page.wait_for_timeout(5200)
                    assert not dashboard_requests, "background dashboard requests competed with a pending preview"
                    expect(page.locator("#trade-dialog")).to_be_visible()
                    expect(page.locator("#trade-price")).to_have_value("20")
                    expect(page.locator("#trade-submit")).to_be_disabled()
                finally:
                    broker.preview_release.set()
                    broker.preview_release=None
                expect(page.locator("#trade-submit")).to_be_enabled()
                assert broker.submit_calls==0
                if not dashboard_requests:
                    page.wait_for_event("request",predicate=lambda req:req.url.endswith("/api/dashboard"),timeout=5000)
                page.remove_listener("request",observe_dashboard)
                expect(page.locator("#trade-preview-values")).to_contain_text("IBKR estimated commission")
                expect(page.locator("#trade-preview-values")).to_contain_text("upper bound")
                expect(page.locator("#trade-preview-blockers")).to_contain_text("WhatIf preview only")
                expect(page.locator("#trade-borrowing .trade-debt-amount")).to_have_text("USD 0.00")
                # Broker-supplied credit matrix authorizes an estimate beyond native
                # cash, but no submit occurs until a real trusted click + confirmation.
                broker.margin_enabled=True;broker.native_only=True
                page.locator("#trade-price").fill("600")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                expect(page.locator("#trade-preview-status")).to_have_text("Margin verified")
                expect(page.locator("#trade-borrowing .trade-debt-amount")).to_have_text("USD 107.00")
                expect(page.locator("#trade-borrowing")).to_contain_text("Additional loan")
                expect(page.locator("#trade-borrowing")).to_contain_text("NZD 214.00")
                expect(page.locator("#trade-borrowing")).to_contain_text("USD 0.00")
                # Amounts are stacked under their labels, even on narrow mobile screens.
                assert page.locator(".trade-debt-details>div").first.evaluate("(el)=>getComputedStyle(el).flexDirection==='column'")

                expect(page.locator("#trade-margin-warning")).to_contain_text("liquidate")
                expect(page.locator("#trade-margin-impact")).to_contain_text("Post-trade")
                expect(page.locator("#trade-margin-impact")).to_contain_text("Est. maintenance cushion")
                expect(page.locator(".trade-margin-matrix").first).to_contain_text("869.00")
                expect(page.locator(".trade-margin-outside")).to_have_attribute("open","")
                for width in (320,375,402,430):
                    page.set_viewport_size({"width":width,"height":874})
                    assert page.locator("#trade-dialog").evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.set_viewport_size({"width":402,"height":874})
                theme_capture(page,name,"margin-preview-wuxia",page.locator("#trade-preview-panel"))
                if os.environ.get("RAD_MANUAL_SCREENSHOT"):
                    page.locator("#trade-preview-panel").screenshot(path=os.environ["RAD_MANUAL_SCREENSHOT"])
                def dismiss_margin(dialog):
                    assert "PAPER SIMULATION" in dialog.message and "USD 107.00" in dialog.message and "liquidation" in dialog.message
                    dialog.dismiss()
                page.once("dialog",dismiss_margin)
                page.locator("#trade-submit").click()
                assert broker.submit_calls==0
                # Insufficient margin still exposes the broker matrix/cushion to explain the rejection.
                broker.margin_insufficient=True
                page.locator("#trade-price").fill("601")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_disabled()
                expect(page.locator("#trade-preview-status")).to_have_text("Insufficient margin")
                expect(page.locator("#trade-margin-impact")).to_contain_text("margin credit is insufficient")
                expect(page.locator(".trade-margin-matrix").first).to_contain_text("-31.00")
                # Missing optional margin fields are advisory; user must still confirm.
                broker.margin_insufficient=False;broker.margin_matrix_enabled=False
                page.locator("#trade-price").fill("602")
                expect(page.locator("#trade-submit")).to_be_disabled()
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-preview-status")).to_have_text("Broker decision pending")
                expect(page.locator("#trade-submit")).to_be_enabled()
                expect(page.locator("#trade-margin-impact")).to_contain_text("IBKR makes the final")
                expect(page.locator("#trade-margin-warning")).to_contain_text("Margin credit not verified")
                assert broker.submit_calls==0
                broker.margin_enabled=False;broker.native_only=False;broker.margin_matrix_enabled=True
                page.locator("#trade-close").click()
                expect(page.locator("#trade-submit")).to_be_disabled()
                page.locator("#refresh").click()
                expect(page.locator("#connection")).to_have_text("交易 API 已核实")
                assert broker.submit_calls==0
                page.locator("#trade-new").click()
                page.locator("#trade-symbol").fill("TEST")
                page.locator("#trade-price").fill("20")
                page.locator("#trade-session").select_option("ALL_DAY")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                page.once("dialog",lambda dialog:dialog.accept())
                page.locator("#trade-submit").click()
                expect(page.locator("#trade-order-notice")).to_contain_text("Submitted")
                expect(page.locator("#trade-dialog")).not_to_be_visible()
                expect(page.locator("#trade-orders-list")).to_contain_text("Submitted")
                expect(page.locator("#trade-orders-list")).to_contain_text("24-hour")
                expect(page.locator(".manual-order-time")).to_contain_text("Sent by RadTrader")
                page.locator(".manual-order-info").click()
                expect(page.locator("#trade-dialog")).to_be_visible()
                expect(page.locator("#trade-dialog-title")).to_have_text("Order details")
                expect(page.locator("#trade-detail-values")).to_contain_text("TEST")
                expect(page.locator("#trade-detail-values")).to_contain_text("24-hour")
                expect(page.locator("#trade-detail-values")).to_contain_text("Sent by RadTrader")
                for width in (320,375,402,430):
                    page.set_viewport_size({"width":width,"height":874})
                    geometry=page.locator("#trade-detail-values").evaluate("""dl=>{
                      const rect=dl.getBoundingClientRect(),terms=[...dl.querySelectorAll('dt')],values=[...dl.querySelectorAll('dd')];
                      return {width:rect.width,overflow:dl.scrollWidth>dl.clientWidth+1,
                        rows:terms.map((term,i)=>{const a=term.getBoundingClientRect(),b=values[i].getBoundingClientRect(),range=document.createRange();
                          range.selectNodeContents(term);
                          const lines=new Set([...range.getClientRects()].map(r=>Math.round(r.top))).size;
                          return {label:term.textContent,lines,labelWidth:a.width,valueWidth:b.width,overlap:a.right>b.left+1,bounded:a.left>=rect.left-1&&b.right<=rect.right+1};})};
                    }""")
                    if os.environ.get("RAD_ORDER_DETAIL_SCREENSHOT") and width==320:
                        page.locator("#trade-dialog").screenshot(path=os.environ["RAD_ORDER_DETAIL_SCREENSHOT"])
                    assert not geometry["overflow"],geometry
                    assert all(r["lines"]<=2 and r["labelWidth"]>=80 and r["valueWidth"]>=100 and not r["overlap"] and r["bounded"] for r in geometry["rows"]),geometry
                    assert page.locator("#trade-dialog").evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")
                page.set_viewport_size({"width":402,"height":874})
                theme_capture(page,name,"order-details-wuxia",page.locator("#trade-dialog"))
                expect(page.locator("#trade-form")).not_to_be_visible()
                expect(page.locator("#trade-submit")).to_be_disabled()
                expect(page.get_by_role("button",name="Edit Order",exact=True)).to_be_visible()
                expect(page.locator("#trade-replace")).to_have_count(0)
                expect(page.locator("#trade-detail-cancel")).to_be_visible()
                page.locator("#trade-edit").click()
                expect(page.locator("#trade-symbol")).to_be_disabled()
                expect(page.locator("#trade-side")).to_be_disabled()
                expect(page.locator("#trade-type")).to_be_enabled()
                expect(page.locator("#trade-session")).to_be_enabled()
                expect(page.locator("#trade-tif")).to_be_enabled()
                expect(page.locator("#trade-preview")).to_be_disabled()
                page.locator("#trade-quantity").fill("2")
                page.locator("#trade-price").fill("19")
                expect(page.locator("#trade-preview")).to_have_text("Preview changes")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                assert broker.submit_calls==1 and not getattr(broker,"amend_calls",0)
                page.once("dialog",lambda dialog:dialog.accept())
                page.locator("#trade-submit").click()
                expect(page.locator("#trade-order-notice")).to_contain_text("Edit acknowledged")
                expect(page.locator("#trade-dialog")).not_to_be_visible()
                expect(page.locator("#trade-orders-list")).to_contain_text("BUY 2")
                assert broker.submit_calls==1 and broker.amend_calls==1
                page.locator("#trade-new").click()
                expect(page.locator("#trade-symbol")).to_have_value("")
                expect(page.locator("#trade-submit")).to_be_disabled()
                page.locator("#trade-close").click()
                assert broker.submit_calls==1
                page.locator(".manual-order-info").click()
                expect(page.locator("#trade-detail-cancel")).to_be_visible()
                page.once("dialog",lambda dialog:dialog.accept())
                page.locator("#trade-detail-cancel").click()
                expect(page.locator("#trade-orders-list")).to_have_text("No recent non-cancelled orders")
                assert broker.rows[0]["status"]=="Cancelled", "Visual filter must not delete broker/journal history"
                assert broker.submit_calls==1
                # Same order across duration and type changes. Only a fresh,
                # explicit rejection can offer the separate cancellation.
                if name=="chromium":page.set_viewport_size({"width":1280,"height":900})
                page.locator("#trade-new").click()
                page.locator("#trade-symbol").fill("TEST")
                page.locator("#trade-price").fill("20")
                page.locator("#trade-session").select_option("REGULAR")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                page.once("dialog",lambda dialog:dialog.accept())
                page.locator("#trade-submit").click()
                expect(page.locator("#trade-orders-list")).to_contain_text("Submitted")
                assert broker.submit_calls==2
                page.locator(".manual-order-info").click()
                expect(page.locator("#trade-edit")).to_have_text("Edit Order")
                expect(page.locator("#trade-replace")).to_have_count(0)
                page.locator("#trade-edit").click()
                expect(page.locator("#trade-dialog-title")).to_have_text("Edit order")
                expect(page.locator("#trade-preview")).to_be_disabled()
                page.locator("#trade-tif").select_option("GTC")
                expect(page.locator("#trade-preview")).to_have_text("Preview changes")
                page.locator("#trade-tif").select_option("DAY")
                expect(page.locator("#trade-preview")).to_be_disabled()
                page.locator("#trade-session").select_option("EXTENDED")
                expect(page.locator("#trade-preview")).to_have_text("Cancel original & review replacement")
                page.locator("#trade-session").select_option("REGULAR")
                original_id=broker.rows[0]["id"]
                for field,value in [("tif","GTC"),("tif","DAY"),("type","MKT"),("type","LMT")]:
                    old=broker.amend_calls
                    page.locator("#trade-"+field).select_option(value)
                    if value=="LMT":page.locator("#trade-price").fill("20")
                    expect(page.locator("#trade-preview")).to_have_text("Preview changes")
                    page.locator("#trade-preview").click()
                    expect(page.locator("#trade-submit")).to_be_enabled()
                    expect(page.locator("#trade-preview-summary")).to_contain_text("Original:")
                    assert broker.submit_calls==2 and broker.amend_calls==old and broker.cancel_calls==1
                    page.once("dialog",lambda d:d.dismiss())
                    page.locator("#trade-submit").click()
                    assert broker.amend_calls==old
                    page.once("dialog",lambda d:d.accept())
                    page.locator("#trade-submit").click()
                    expect(page.locator("#trade-dialog")).not_to_be_visible()
                    assert broker.rows[0][field]==value and broker.rows[0]["id"]==original_id
                    assert broker.amend_calls==old+1 and broker.cancel_calls==1 and broker.submit_calls==2
                    expect(page.locator("#trade-monitor")).to_contain_text("Checked")
                    page.locator(".manual-order-info").click()
                    page.locator("#trade-edit").click()
                broker.decline_edit=True
                page.locator("#trade-type").select_option("MKT")
                page.locator("#trade-quantity").fill("2")
                expect(page.locator("#trade-price")).not_to_be_visible()
                expect(page.locator("#trade-preview")).to_have_text("Preview changes")
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                page.once("dialog",lambda d:d.accept())
                page.locator("#trade-submit").click()
                expect(page.locator("#trade-message")).to_contain_text("declined")
                expect(page.locator("#trade-preview")).to_have_text("Cancel original & review replacement")
                assert broker.rows[0]["status"]=="Submitted" and broker.submit_calls==2 and broker.amend_calls==6 and broker.cancel_calls==1
                assert not page.locator("#trade-submit").is_enabled()
                page.once("dialog",lambda dialog:dialog.dismiss())
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-form")).to_be_visible()
                assert broker.rows[0]["status"]=="Submitted"
                broker.defer_cancel=True
                page.once("dialog",lambda dialog:dialog.accept())
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-message")).to_contain_text("Waiting for verified cancellation",timeout=20000)
                expect(page.locator("#trade-form")).not_to_be_visible()
                expect(page.locator("#trade-submit")).to_be_disabled()
                assert broker.rows[0]["status"]=="PendingCancel" and broker.submit_calls==2
                assert broker.cancel_calls==2
                page.set_viewport_size({"width":402,"height":874})
                broker.rows[0].update(active=False,status="Cancelled")
                page.locator("#trade-replace-check").click()
                expect(page.locator("#trade-dialog-title")).to_have_text("Replacement order")
                expect(page.locator("#trade-symbol")).to_have_value("TEST")
                expect(page.locator("#trade-type")).to_be_enabled()
                expect(page.locator("#trade-tif")).to_be_enabled()
                expect(page.locator("#trade-type")).to_have_value("MKT")
                expect(page.locator("#trade-quantity")).to_have_value("2")
                expect(page.locator("#trade-session")).to_have_value("REGULAR")
                expect(page.locator("#trade-tif")).to_have_value("DAY")
                expect(page.locator("#trade-submit")).to_be_disabled()
                expect(page.locator("#trade-price")).not_to_be_visible()
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                assert broker.submit_calls==2
                page.locator("#trade-type").select_option("LMT")
                page.locator("#trade-price").fill("20")
                page.locator("#trade-session").select_option("ALL_DAY")
                # Playwright to_be_disabled may retarget an OPTION to its
                # enabled parent SELECT. The native option itself must be
                # disabled, match :disabled, and force the actual value to DAY.
                gtc=page.locator('#trade-tif option[value="GTC"]')
                expect(gtc).to_have_attribute("disabled", "")
                assert gtc.evaluate("option => option.disabled && option.matches(':disabled')")
                expect(page.locator("#trade-tif")).to_have_value("DAY")
                page.locator("#trade-session").select_option("EXTENDED")
                assert gtc.evaluate("option => !option.disabled && !option.matches(':disabled')")
                page.locator("#trade-tif").select_option("GTC")
                expect(page.locator("#trade-tif")).to_have_value("GTC")
                expect(page.locator("#trade-submit")).to_be_disabled()
                page.locator("#trade-preview").click()
                expect(page.locator("#trade-submit")).to_be_enabled()
                assert broker.submit_calls==2
                page.locator("#trade-close").click()
                # Existing external orders may have broker submitTime or no
                # timestamp at all; never synthesize times from order IDs.
                fixture_order={"side":"BUY","quantity":"1","filled":"0","filled_verified":True,"currency":"USD",
                               "conid":"100","price":"20","type":"LMT","observed":True,"session":"REGULAR","tif":"DAY","active":True}
                for i,(symbol,status,stamp) in enumerate([("UNKNOWN1","Submitted",None),("OLD","Submitted",100),
                                                        ("API_CANCEL","ApiCancelled",500),("NEW","PreSubmitted",300),
                                                        ("PENDING","PendingCancel",200),("UNKNOWN2","Submitted",None)]):
                    row={**fixture_order,"id":str(1000+i),"symbol":symbol,"status":status,"ref":"","active":status!="ApiCancelled"}
                    if stamp is not None:row["submitted_at"]=stamp
                    broker.rows.append(row)
                page.locator("#trade-refresh").click()
                expect(page.locator(".manual-order-row")).to_have_count(5)
                names=page.locator(".manual-order-top strong").all_text_contents()
                assert [v.split(" · ")[0] for v in names]==["NEW","PENDING","OLD","UNKNOWN1","UNKNOWN2"]
                expect(page.locator(".manual-order-time").first).to_contain_text("Submitted ")
                expect(page.locator(".manual-order-time").last).to_have_text("Submission time unavailable")
                expect(page.locator("#trade-orders-list")).not_to_contain_text("API_CANCEL")
                assert broker.submit_calls==2
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                # A dashboard already in flight must still revoke private state
                # on a real HTTP 401, even when a slow preview is pending.
                page.locator("#trade-new").click()
                page.locator("#trade-symbol").fill("TEST")
                page.locator("#trade-price").fill("20")
                held=[]
                page.route("**/api/dashboard",lambda route:held.append(route))
                if not held:
                    page.wait_for_event("request",predicate=lambda req:req.url.endswith("/api/dashboard"),timeout=5000)
                page.wait_for_timeout(50)
                assert len(held)==1, "expected one in-flight dashboard before preview"
                broker.preview_started=threading.Event()
                broker.preview_release=threading.Event()
                page.locator("#trade-preview").click()
                try:
                    assert broker.preview_started.wait(5)
                    held[0].fulfill(status=401,json={"error":"fixture authorization revoked"})
                    expect(page.locator("#login-card")).to_be_visible()
                    expect(page.locator("#workspace")).not_to_be_visible()
                    expect(page.locator("#trade-dialog")).not_to_be_visible()
                finally:
                    broker.preview_release.set()
                    broker.preview_release=None
                expect(page.locator("#trade-preview")).to_be_enabled()
                expect(page.locator("#trade-submit")).to_be_disabled()
                assert broker.submit_calls==2
                page.unroute("**/api/dashboard")
                assert not errors
                context.close();browser.close()
                print(name+": manual preview, broker-verified margin/no short, explicit submission, cancel and retired strategy navigation passed (synthetic)")
            finally:
                server.shutdown();server.server_close();thread.join()

if __name__=="__main__":run()
