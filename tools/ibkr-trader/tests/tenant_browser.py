"""Two isolated browser contexts exercise broker-only authentication through HTTP."""
import os
import re
import time
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from http.server import ThreadingHTTPServer
from playwright.sync_api import sync_playwright,expect
from rad.server import App,handler
from rad.tenant import BoundBroker,Slot,TenantPool,ResidentPool
from rad.gateway_login import response
from rad.history_import import PrivateHistory
from rad.tenant_flex import AccountFlex
from fakes import FakeBroker

class OwnBroker(FakeBroker):
    def __init__(self):
        super().__init__();self.offline=True;self.identity=None;self.nav=None
    def snapshot(self):
        return {**super().snapshot(),"nav_nzd":self.nav}
    def history_identity(self):return self.identity if not self.offline else None
    def authenticate(self):
        self.ready();return self.history_identity()
    def close(self):self.offline=True;self.identity=None;self.nav=None

class OwnBridge:
    def __init__(self,broker):
        self.broker=broker;self.state="login_ready"
    def status(self):return response(self.state)
    def login(self,body):
        identity,nav={"alice":("U123","1111"),"bob":("U456","2222"),"paper":("DU789","3333")}[body["username"]]
        self.broker.identity=identity;self.broker.nav=nav;self.broker.offline=False
        self.state="awaiting_confirmation"
        return response(self.state)

def new_auth_window(app):
    """Independent synthetic browser scenarios share an HTTP fixture for speed.

    Treat each as a separate server's elapsed authentication window; retain
    the real rate limiter (including its limits) for all requests inside it.
    The server unit tests exercise exhaustion and denial.
    """
    with app.auth_lock:
        for attempts in app.public_attempts.values():attempts.clear()
        app.attempts.clear()

def wait_warmed(pool, request=None, origin=None):
    """Wait for the actual clean warmed slot after an HTTP disconnect.

    Disconnect responds once the lease is revoked; its final request ref and
    native cleanup can drain afterwards. The production worker retries warm;
    these fixtures have no worker, so drive the same operation until ready.
    """
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        pool.warm()
        with pool.lock:
            target=pool.warmed
            if (target is not None and not pool.leases and pool.parked is None
                    and not pool.slots[0].occupied and not pool.warming):
                assert not target.engine.broker.submitted
                assert target.engine.broker.account is None
                break
        time.sleep(.02)
    else:
        raise AssertionError("clean resident Gateway did not become warm after lease cleanup")
    if request is not None:assert request.get(origin+"/health").json()["gateway_ready"] is True
    return target

def run():
    with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
        root=Path(tmp);history=PrivateHistory(root/"history")
        flex=AccountFlex(root/"flex",history)
        owner=OwnBroker();owner.offline=False;owner.identity="U999";owner.nav="9999"
        app=App(SimpleNamespace(broker=owner,lock=threading.RLock()),"legacy-pass","http://127.0.0.1")
        counts={"prepare":0,"release":0}
        def prepare():
            counts["prepare"]+=1
            broker=OwnBroker();bound=BoundBroker(broker,OwnBridge(broker))
            return App(SimpleNamespace(broker=bound,lock=threading.RLock()),"unused-pass",app.origin,
                       gateway_login=bound,history_store=history,flex_sync=flex)
        def release():counts["release"]+=1
        app.tenant_pool=TenantPool([Slot("a",prepare,release),Slot("b",prepare,release)])
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(app));app.origin=f"http://127.0.0.1:{server.server_port}"
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for name in os.environ.get("RAD_TEST_BROWSERS","chromium,webkit").split(","):
                new_auth_window(app)
                browser=getattr(p,name).launch(headless=True)
                a,b,c=(browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True) for _ in range(3))
                pages=[a.new_page(),b.new_page(),c.new_page()]
                errors=[]
                for page in pages:page.on("pageerror",lambda exc:errors.append(str(exc)))
                try:
                    for ctx,page in zip((a,b,c),pages):
                        page.goto(app.origin)
                        expect(page.locator("#password")).to_be_hidden()
                        expect(page.locator("#entry-button")).to_have_text("登录 IBKR")
                        assert ctx.request.get(app.origin+"/api/dashboard").status==401
                    assert c.request.post(app.origin+"/api/login",data={"password":"legacy-pass"},headers={"Origin":app.origin}).status==405
                    for ctx,page,user,nav in ((a,pages[0],"alice","1,111.00"),(b,pages[1],"bob","2,222.00")):
                        page.locator("#entry-button").click()
                        expect(page.locator("#gateway-dialog")).to_be_visible()
                        expect(page.locator("#ibkr-connect")).to_be_enabled()
                        expect(page.locator("#ibkr-recheck")).to_have_count(0)
                        expect(page.locator("#gateway-finish")).to_be_hidden()
                        assert ctx.request.get(app.origin+"/api/dashboard").status==409
                        assert ctx.request.get(app.origin+"/api/proxy-auth").status==403
                        assert ctx.request.get(app.origin+"/api/gateway-login/status").status==200
                        assert ctx.request.get(app.origin+"/api/history").json()["portfolio"]==[]
                        page.locator("#ibkr-username").fill(user)
                        page.locator("#ibkr-password").fill("synthetic-password")
                        page.locator("#ibkr-connect").click()
                        expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=20000)
                        expect(page.locator("#nav")).to_have_text(nav)
                    assert a.request.get(app.origin+"/api/dashboard").json()["nav_nzd"]=="1111"
                    assert b.request.get(app.origin+"/api/dashboard").json()["nav_nzd"]=="2222"
                    # Real mobile polling, no explicit refresh or scroll reset.
                    page=pages[0]
                    expect(page.locator("#history-source")).to_contain_text("来源：")
                    rotor=page.locator(".header-logo .radiation-rotor")
                    assert rotor.evaluate("(e)=>getComputedStyle(e).animationIterationCount")=="infinite"
                    page.emulate_media(reduced_motion="reduce")
                    assert rotor.evaluate("(e)=>getComputedStyle(e).animationName")=="none"
                    page.emulate_media(reduced_motion="no-preference")
                    page.locator("#holdings .position").wait_for()
                    page.evaluate("window.__radTestPosition=document.querySelector('#holdings .position');const main=document.querySelector('main');main.scrollTop += document.querySelector('#holdings').getBoundingClientRect().top - main.getBoundingClientRect().top - 100")
                    start_y=page.evaluate("document.querySelector('main').scrollTop")
                    assert start_y>0
                    quote={"nav":"2223","market":"2101","fallback":False,"estimate":None,"phase":"Overnight"}
                    def live_quote(route):
                        result=route.fetch()
                        if result.ok:
                            data=result.json()
                            data["nav_nzd"]=quote["nav"]
                            data["estimated_nav_nzd"]=quote["estimate"]
                            data["market_session"]="Overnight"
                            data["holdings"][0]["value_nzd"]=quote["market"]
                            pos=data["holdings"][0]
                            price=quote.get("price") or str(int(quote["market"])/20)
                            phase=quote["phase"]
                            pos.update(market_price=price,last_price=None if quote["fallback"] else price,
                                change_percent=None if quote["fallback"] else "1.25",
                                quote_phase=phase,return_source="IBKR portfolio" if quote["fallback"] else "Streaming",
                                return_timestamp=time.time())
                            if phase=="Regular":
                                pos.update(regular_price=price,regular_change_percent="2",regular_source="Streaming")
                            else:
                                pos.update(regular_price="104",regular_change_percent="1.25",regular_source="RTH close",
                                    extended_session="After-hours" if phase=="Closed" else phase,
                                    extended_price=price,extended_change_percent=None if quote["fallback"] else "-12.34" if phase=="Early" else "0.96",
                                    extended_source="IBKR mark" if quote["fallback"] else "Last trade" if phase=="Closed" else "Streaming")
                            if quote.get("gap"):
                                pos.update(regular_price=None,regular_change_percent=None,regular_reference=None,regular_source=None,
                                    change_timestamp=None,return_timestamp=None)
                            if quote.get("valuation"):
                                mark=float(quote["valuation"])/10
                                pos.update(cost_basis_local="900",marked_value_local=quote["valuation"],marked_value_nzd=str(mark*20),value_nzd=str(mark*20),
                                    return_source="IBKR P&L",market_price=str(mark),change_percent=str(mark-100),
                                    regular_price=str(mark),regular_reference="100",regular_change_percent=str(mark-100),regular_source="IBKR mark")
                            route.fulfill(response=result,json=data)
                        else:route.fulfill(response=result)
                    page.route("**/api/dashboard",live_quote)
                    try:
                        for nav,market in (("2223","2101"),("2224","2102"),("2225","2103")):
                            quote.update(nav=nav,market=market)
                            expect(page.locator("#nav")).to_have_text(f"{int(nav):,}.00")
                            expect(page.locator("#position-market-value-100")).to_have_text(f"NZ$ {int(market):,}.00")
                            expect(page.locator("#holdings .position-change")).to_have_text("+1.25%")
                            expect(page.locator("#holdings .position-last")).to_have_text("USD 104")
                            expect(page.locator("#holdings .position-extended-price")).to_have_text(f"USD {int(market)/20:g}")
                            expect(page.locator("#holdings .position-extended-change")).to_have_text("+0.96%")
                            expect(page.locator("#holdings .position-session")).to_have_text("24h")
                            expect(page.locator("#holdings .position-quote")).to_have_text("Real-time")
                            expect(page.locator("#holdings .position-weight")).to_have_text(f"{int(market)/int(nav)*100:.2f}%")
                            assert page.evaluate("window.__radTestPosition===document.querySelector('#holdings .position')")
                            assert abs(page.evaluate("document.querySelector('main').scrollTop")-start_y)<=2
                        expect(page.get_by_role("columnheader",name="Trend")).to_have_count(0)
                        expect(page.locator("#holdings .position").first.get_by_role("cell")).to_have_count(4)
                        # Do not force the user back to an old scroll coordinate.
                        page.evaluate("document.querySelector('main').scrollTop=0")
                        quote.update(nav="2226",market="2104")
                        expect(page.locator("#nav")).to_have_text("2,226.00")
                        assert page.evaluate("document.querySelector('main').scrollTop")==0
                        quote.update(nav="2227",market="2106",fallback=True)
                        expect(page.locator("#nav")).to_have_text("2,227.00")
                        expect(page.locator("#position-market-value-100")).to_have_text("NZ$ 2,106.00")
                        expect(page.locator("#holdings .position-last")).to_have_text("USD 104")
                        expect(page.locator("#holdings .position-extended-price")).to_have_text("USD 105.3")
                        expect(page.locator("#holdings .position-extended-change")).to_have_text("+0.96%")
                        expect(page.locator("#holdings .position-quote")).to_contain_text("Last quote")
                        expect(page.locator("#holdings .position-extended-change")).to_have_attribute("title",re.compile("Last available observation"))
                        expect(page.locator("#holdings .position-trend")).to_have_count(0)
                        quote.update(nav="2227",market="2110",estimate="2232",fallback=False)
                        # IBKR Net Liq verbatim: the local estimate never replaces it.
                        expect(page.locator("#nav")).to_have_text("2,227.00")
                        expect(page.locator("#account-mode")).to_contain_text("IBKR Paper")
                        expect(page.locator("#account-mode")).to_contain_text("IBKR Net Liq")
                        expect(page.locator("#account-mode")).to_contain_text("Overnight")
                        expect(page.locator("#holdings .position-weight")).to_have_text(f"{2110/2227*100:.2f}%")
                        quote.update(phase="Regular")
                        expect(page.locator("#holdings .position-last")).to_have_text("USD 105.5")
                        expect(page.locator("#holdings .position-change")).to_have_text("+2.00%")
                        expect(page.locator("#holdings .position-extended-price")).to_be_hidden()
                        expect(page.locator("#holdings .position-extended-change")).to_be_hidden()
                        quote.update(gap=True)
                        expect(page.locator("#holdings .position-quote")).to_contain_text("Last quote")
                        expect(page.locator("#holdings .position-last")).to_have_text("USD 105.5")
                        expect(page.locator("#holdings .position-change")).to_have_text("+2.00%")
                        assert page.evaluate("window.__radTestPosition===document.querySelector('#holdings .position')")
                        # A mobile app switch pauses the poll without erasing the same
                        # document's verified snapshot or restarting the entire history load.
                        page.evaluate("""() => {
                            window.__radNavBefore=document.querySelector('#nav').textContent;
                            window.__radHoldingBefore=document.querySelector('#holdings .position');
                            Object.defineProperty(document,'hidden',{configurable:true,value:true});
                            document.dispatchEvent(new Event('visibilitychange'));
                        }""")
                        expect(page.locator("#nav")).to_have_text("2,227.00")
                        expect(page.locator("#account-mode")).to_contain_text("旧数据")
                        assert page.evaluate("window.__radHoldingBefore===document.querySelector('#holdings .position')")
                        page.evaluate("""() => {
                            delete document.hidden;
                            document.dispatchEvent(new Event('visibilitychange'));
                        }""")
                        quote.update(gap=False)
                        expect(page.locator("#account-mode")).not_to_contain_text("旧数据")
                        expect(page.locator("#holdings .position-quote")).to_have_text("Real-time")
                        assert page.evaluate("window.__radHoldingBefore===document.querySelector('#holdings .position')")
                        # Value, price, daily change and cost return share the same mark.
                        quote.update(valuation="1080")
                        expect(page.locator(".position-return")).to_have_text("+20.00%")
                        expect(page.locator(".position-change")).to_have_text("+8.00%")
                        expect(page.locator(".position-last")).to_have_text("USD 108")
                        expect(page.locator("#position-market-value-100")).to_have_text("NZ$ 2,160.00")
                        expect(page.locator(".position-quote")).to_have_text("IBKR mark")
                        expect(page.locator(".position-sources")).to_have_count(0)
                        page.set_viewport_size({"width":320,"height":874})
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                        quote.update(valuation="855")
                        expect(page.locator(".position-return")).to_have_text("−5.00%")
                        expect(page.locator(".position-last")).to_have_text("USD 85.5")
                        expect(page.locator(".position-change")).to_have_text("-14.50%")
                        assert page.evaluate("window.__radTestPosition===document.querySelector('#holdings .position')")
                        quote.update(valuation=None)
                        for width,phase,label,pct_text in ((320,"Early","24h","-12.34%"),(402,"Pre-market","盘前","+0.96%"),(402,"After-hours","盘后","+0.96%"),(320,"Closed","盘后","+0.96%")):
                            page.set_viewport_size({"width":width,"height":874})
                            quote.update(phase=phase,price="105.379")
                            change=page.locator("#holdings .position-extended-change")
                            expect(page.locator("#holdings .position-change")).to_have_text("+1.25%")
                            expect(change).to_have_text(pct_text)
                            expect(page.locator("#holdings .position-extended-price")).to_have_text("USD 105.379")
                            expect(page.locator("#holdings .position-session")).to_have_text(label)
                            if phase=="Closed":expect(page.locator("#holdings .position-quote")).to_have_text("Closed")
                            assert change.evaluate("(el)=>el.scrollWidth <= el.clientWidth + 1")
                            assert page.locator("#holdings .position-session").evaluate("(el)=>el.scrollWidth <= el.clientWidth + 1")
                            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
                        page.set_viewport_size({"width":402,"height":874})
                    finally:
                        page.unroute("**/api/dashboard",live_quote)
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    expect(pages[0].locator("#flex-form")).to_be_hidden()
                    pages[0].locator(".connection-tools > summary").click()
                    expect(pages[0].locator("#flex-form")).to_be_visible()
                    pages[0].locator("#flex-token").fill("synthetic-token")
                    pages[0].locator("#flex-query").fill("1234")
                    pages[0].locator("#flex-form button[type=submit]").click()
                    expect(pages[0].locator("#flex-status")).to_contain_text("设置已保存")
                    # The initial history read must have completed before testing persistence.
                    expect(pages[0].locator("#history-source")).to_contain_text("来源：")
                    pages[0].reload()
                    expect(pages[0].locator("#nav")).to_have_text("1,111.00")
                    expect(pages[0].locator("#flex-form")).to_be_hidden()
                    pages[0].locator(".connection-tools > summary").click()
                    expect(pages[0].locator("#flex-form")).to_be_visible()
                    expect(pages[0].locator("#flex-query")).to_have_value("1234")
                    expect(pages[0].locator("#flex-token")).to_have_value("")
                    assert b.request.get(app.origin+"/api/history").json()["flex_sync"]["status"]=="not_configured"
                    flex.disable("U123")
                    csrf=a.request.get(app.origin+"/api/session").json()["csrf"]
                    assert b.request.post(app.origin+"/api/logout",data={},headers={"Origin":app.origin,"X-CSRF-Token":csrf}).status==403
                    # Both active slots taken: a fresh visitor cannot inherit either.
                    pages[2].locator("#entry-button").click()
                    expect(pages[2].locator("#notice")).to_contain_text("正在使用")
                    assert c.request.get(app.origin+"/api/dashboard").status==401
                    expect(pages[0].locator(".connection-tools")).to_have_attribute("open","")
                    pages[0].locator("#logout").click()
                    expect(pages[0].locator("#entry-button")).to_be_visible()
                    assert a.request.get(app.origin+"/api/dashboard").status==401
                    pages[2].locator("#entry-button").click()
                    expect(pages[2].locator("#gateway-dialog")).to_be_visible()
                    assert c.request.get(app.origin+"/api/dashboard").status==409
                    assert b.request.get(app.origin+"/api/dashboard").json()["nav_nzd"]=="2222"
                    for ctx in (b,c):
                        sess=ctx.request.get(app.origin+"/api/session").json()
                        assert ctx.request.post(app.origin+"/api/logout",data={},headers={"Origin":app.origin,"X-CSRF-Token":sess["csrf"]}).status==200
                    assert not errors,errors
                    assert owner.nav=="9999"
                    print(f"{name}: broker-only entry, separate browser sessions, own login, no legacy password bypass, cross-session CSRF denial, capacity denial, fresh reallocation PASS")
                finally:
                    a.close();b.close();c.close();browser.close()
        finally:server.shutdown();server.server_close();thread.join()

def run_resident():
    # Use the same browser cookie after a simulated day offline and an app
    # restart, keeping the actual synthetic broker runtime alive.
    with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
        state=Path(tmp)/"resident.json";now=[1000];counts={"prepare":0,"release":0}
        owner=OwnBroker()
        app=App(SimpleNamespace(broker=owner,lock=threading.RLock()),"legacy-pass","http://127.0.0.1")
        runtime=[None]
        def target(bound):
            return App(SimpleNamespace(broker=bound,lock=threading.RLock()),"unused",app.origin,gateway_login=bound)
        def prepare():
            counts["prepare"]+=1
            broker=OwnBroker();runtime[0]=broker
            return target(BoundBroker(broker,OwnBridge(broker)))
        def release():counts["release"]+=1;runtime[0].close()
        def resume(account):
            bound=BoundBroker(runtime[0],OwnBridge(runtime[0]))
            bound.account=account;bound.submitted=True;bound.resident=True
            return target(bound)
        def pool():
            return ResidentPool([Slot("primary",prepare,release,resume=resume)],state,clock=lambda:now[0],wall=lambda:now[0])
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(app));app.origin=f"http://127.0.0.1:{server.server_port}"
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for name in os.environ.get("RAD_TEST_BROWSERS","chromium,webkit").split(","):
                new_auth_window(app)
                app.owner_key=None
                app.tenant_pool=pool()
                wait_warmed(app.tenant_pool)  # BEFORE any page or login request
                warmed=counts["prepare"]
                browser=getattr(p,name).launch(headless=True)
                context=browser.new_context()
                guest=browser.new_context()
                try:
                    page=context.new_page();page.goto(app.origin)
                    expect(page.locator("#entry-button")).to_be_enabled()
                    page.locator("#entry-button").click()
                    expect(page.locator("#ibkr-connect")).to_be_enabled()
                    assert counts["prepare"]==warmed
                    page.locator("#ibkr-username").fill("alice")
                    page.locator("#ibkr-password").fill("synthetic-password")
                    with page.expect_request(lambda req: req.method=="POST" and req.url.endswith("/api/gateway-login")):
                        page.locator("#ibkr-connect").click()
                    expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=20000)
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    assert state.exists()
                    expect(page.locator("#gateway-open")).to_be_hidden()
                    # A previously authenticated connection can disappear
                    # without any change to market prices or browser cookie.
                    runtime[0].offline=True
                    # This legacy ungated fixture is not the owner-resident UI.
                    expect(page.locator("#connection")).to_have_text("未连接",timeout=5000)
                    expect(page.locator("#notice")).to_contain_text("重新登录")
                    expect(page.locator("#gateway-open")).to_be_visible()
                    expect(page.locator("#nav")).to_have_text("—")
                    # Simulate automatic recovery, without any login click.
                    runtime[0].offline=False
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=8000)
                    expect(page.locator("#gateway-open")).to_be_hidden()
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    page.close()
                    now[0]+=86400
                    app.tenant_pool.reap()
                    assert len(app.tenant_pool.leases)==1
                    app.tenant_pool=pool();app.tenant_pool.warm()
                    assert counts["prepare"]==warmed
                    page=context.new_page();page.goto(app.origin)
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    assert guest.request.get(app.origin+"/api/dashboard").status==401
                    assert guest.request.post(app.origin+"/api/start",data={},headers={"Origin":app.origin}).status==409
                    # Exact regression: an expired resident lease must reach a fresh
                    # enabled login form, not a disabled Connect button.
                    bound=next(iter(app.tenant_pool.leases.values())).target.engine.broker
                    bound.verified_session=True
                    runtime[0].offline=True
                    # Do not force reauth_required: a real outage can leave the
                    # native window in a non-login state indefinitely.
                    bound.bridge.state='window_starting'
                    expect(page.locator("#gateway-open")).to_be_visible(timeout=10000)
                    expect(page.locator("#notice")).to_contain_text("重新登录")
                    # Simulate a reverse-proxy reply lost AFTER the reset commits.
                    def lose_reset_reply(route):
                        response=route.fetch(timeout=20000)
                        assert response.status==200
                        route.abort("failed")
                    page.route("**/api/gateway-login/reset",lose_reset_reply)
                    page.locator("#gateway-open").click()
                    expect(page.locator("#gateway-dialog")).to_be_visible()
                    expect(page.locator("#ibkr-reset")).to_be_visible(timeout=10000)
                    expect(page.locator("#ibkr-reset")).to_have_text("重新登录 IBKR")
                    assert not bound.reauth_required
                    assert counts["prepare"]==warmed
                    expect(page.locator("#ibkr-login-spinner")).to_be_hidden()
                    expect(page.locator("#ibkr-login-progress")).to_be_hidden()
                    expect(page.locator("#ibkr-login-status")).to_contain_text("重新登录")
                    # Manual mode must not issue additional readiness/status polls.
                    reads=[]
                    def record_read(request):
                        if request.url.endswith(("/api/gateway-login/ready","/api/gateway-login/status")):reads.append(request.url)
                    page.on("request",record_read)
                    page.wait_for_timeout(1600)
                    assert not reads, "Manual sign-in continued polling"
                    expect(page.locator("#ibkr-login-spinner")).to_be_hidden()
                    page.remove_listener("request",record_read)
                    page.locator("#ibkr-reset").click()
                    expect(page.locator("#ibkr-connect")).to_be_visible(timeout=20000)
                    expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=20000)
                    expect(page.locator("#ibkr-username")).to_be_enabled()
                    expect(page.locator("#ibkr-password")).to_be_enabled()
                    assert counts["prepare"]==warmed+1
                    page.unroute("**/api/gateway-login/reset",lose_reset_reply)
                    page.locator("#ibkr-username").fill("alice")
                    page.locator("#ibkr-password").fill("synthetic-password")
                    page.locator("#ibkr-connect").click()
                    expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=20000)
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    # With credentials already filled, one explicit re-login click
                    # prepares the runtime and submits once, without a second click.
                    bound=next(iter(app.tenant_pool.leases.values())).target.engine.broker
                    runtime[0].offline=True;bound.bridge.state="window_starting"
                    expect(page.locator("#gateway-open")).to_be_visible(timeout=10000)
                    page.locator("#gateway-open").click()
                    expect(page.locator("#ibkr-reset")).to_be_visible(timeout=10000)
                    expect(page.locator("#ibkr-login-spinner")).to_be_hidden()
                    page.locator("#ibkr-username").fill("alice")
                    page.locator("#ibkr-password").fill("synthetic-password")
                    submissions=[]
                    def record_submit(request):
                        if request.method=="POST" and request.url.endswith("/api/gateway-login"):submissions.append(True)
                    page.on("request",record_submit)
                    # The recovery and credential submit are now one explicit
                    # request. Even if the proxy loses its response, the
                    # phone/SDK state (not a second form) resolves the attempt.
                    def lose_combined_reply(route):
                        assert route.request.post_data_json["recover"] is True
                        response=route.fetch(timeout=20000)
                        assert response.status==202
                        route.abort("failed")
                    page.route("**/api/gateway-login",lose_combined_reply)
                    page.locator("#ibkr-reset").click()
                    expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=20000)
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    assert submissions==[True]
                    assert counts["prepare"]==warmed+2
                    page.unroute("**/api/gateway-login",lose_combined_reply)
                    page.remove_listener("request",record_submit)
                    # Enable the real production owner gate after the legacy
                    # recovery regression above. Logout must not restart Gateway.
                    # The owner security/reclaim scenario is a new request
                    # window, independent of the preceding offline-recovery case.
                    new_auth_window(app)
                    app.owner_key=b"x"*32
                    session=context.request.get(app.origin+"/api/session").json()
                    old_cookie=next(c["value"] for c in context.cookies() if c["name"]=="rad_session")
                    old_prepare=counts["prepare"];old_release=counts["release"]
                    locked=context.request.post(app.origin+"/api/logout",data={},headers={"Origin":app.origin,"X-CSRF-Token":session["csrf"]})
                    assert locked.status==200 and locked.json()["broker_retained"] is True
                    assert counts["prepare"]==old_prepare and counts["release"]==old_release
                    assert context.request.get(app.origin+"/api/dashboard").status==401
                    assert guest.request.get(app.origin+"/api/history",headers={"Cookie":"rad_session="+old_cookie}).status==401
                    assert guest.request.post(app.origin+"/api/start",data={},headers={"Origin":app.origin}).status==403
                    denied=context.request.post(app.origin+"/api/start",data={},headers={"Origin":app.origin})
                    assert denied.status==409 and denied.json()["code"]=="owner_reauth_required"
                    wrong=context.request.post(app.origin+"/api/start",data={"password":"wrong"},headers={"Origin":app.origin})
                    assert wrong.status==401
                    page.reload()
                    page.locator("#entry-button").click()
                    expect(page.locator("#password")).to_be_visible()
                    page.locator("#password").fill("legacy-pass")
                    page.locator("#entry-button").click()
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    assert counts["prepare"]==old_prepare and counts["release"]==old_release
                    assert next(c["value"] for c in context.cookies() if c["name"]=="rad_session")!=old_cookie
                    # Verified owner-only Live API restore, then visible
                    # existing order read. Synthetic broker; no order write.
                    lease=next(iter(app.tenant_pool.leases.values()));bound=lease.target.engine.broker
                    rb=runtime[0];rb.paper=False;rb.account="U123";rb.manual_enabled=True
                    permission=["read_only"];enable_calls=[];sdk_generation=[1]
                    rb.manual_api_generation=lambda:sdk_generation[0]
                    permission_wait=threading.Event();permission_wait.set()
                    permission_entered=threading.Event()
                    rb.manual_api_state=lambda:permission[0]
                    bound.bridge.configure_live_manual_api=lambda identity:identity=="U123"
                    def configure_live(configure,confirmation):
                        assert confirmation=="ENABLE LIVE MANUAL API" and configure("U123")
                        enable_calls.append(True);permission_entered.set()
                        if not permission_wait.wait(12):raise AssertionError("test permission gate not released")
                        sdk_generation[0]+=1;permission[0]="enabled";return True
                    rb.configure_live_manual_api=configure_live
                    def monitor():
                        enabled=permission[0]=="enabled"
                        return {"orders":[{"id":"123","symbol":"TEST","side":"BUY","quantity":"1","filled":"0","filled_verified":True,"status":"Submitted","active":True,"observed":True,"session":"REGULAR","tif":"DAY","type":"LMT","currency":"USD","price":"20"}] if enabled else [],"monitor":{"state":"verified" if enabled else "unavailable","alerts":[]},"paper":False}
                    factory=lambda broker,account:SimpleNamespace(monitor=monitor)
                    app.manual_factory=lease.target.manual_factory=factory
                    # Simulate loss of the memory-only grant (as on a web
                    # deployment) while the original trusted owner cookie,
                    # verified Live account and resident lease remain intact.
                    bound.revoke_default_live_permission()
                    original_cookie=next(c["value"] for c in context.cookies() if c["name"]=="rad_session")
                    with page.expect_request(lambda req:req.method=="POST" and req.url.endswith("/api/manual-order/enable")) as automatic:
                        page.reload()
                    assert automatic.value.post_data_json=={"confirmation":"ENABLE LIVE MANUAL API","default":True}
                    assert next(c["value"] for c in context.cookies() if c["name"]=="rad_session")==original_cookie
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    page.locator('[data-page="trade"]').click()
                    expect(page.locator("#trade-orders-list")).to_contain_text("TEST",timeout=20000)
                    expect(page.locator("#trade-enable-live")).to_have_count(0)
                    expect(page.locator("#trade-new")).to_be_enabled()
                    assert enable_calls==[True] and rb.submit_calls==0
                    # A verified, genuinely fresh local SDK for the same owner
                    # Live identity is the only recovery eligible for the
                    # default permission restore. No button/click or order
                    # action is required, and no extra native calls occur.
                    with page.expect_request(lambda req:req.method=="POST" and req.url.endswith("/api/manual-order/enable")) as recovering:
                        sdk_generation[0]+=1;permission[0]="read_only"
                    assert recovering.value.post_data_json=={"confirmation":"ENABLE LIVE MANUAL API","default":True}
                    expect(page.locator("#trade-new")).to_be_enabled(timeout=20000)
                    expect(page.locator("#connection")).to_have_text("交易 API 已核实",timeout=20000)
                    expect(page.locator("#trade-orders-list")).to_contain_text("TEST",timeout=20000)
                    assert enable_calls==[True,True] and rb.submit_calls==0
                    # Re-reading the same newly verified connection does not
                    # repeat the native operation.
                    page.reload()
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                    expect(page.locator("#trade-new")).to_be_enabled()
                    assert enable_calls==[True,True] and rb.submit_calls==0
                    page.locator('[data-page="overview"]').click()
                    app.manual_factory=lease.target.manual_factory=None
                    # Simulate the real out-of-band broker account change. The
                    # application must reject it without displaying the new NAV,
                    # or inheriting the old account's history/session.
                    runtime[0].identity="DU456";runtime[0].nav="999999"
                    expect(page.locator("#gateway-open")).to_be_visible(timeout=12000)
                    expect(page.locator("#nav")).to_have_text("—")
                    page.locator("#gateway-open").click()
                    expect(page.locator("#ibkr-step")).to_have_text("账户不一致",timeout=20000)
                    expect(page.locator("#ibkr-switch-account")).to_be_visible()
                    expect(page.locator("#nav")).to_have_text("—")
                    revoked_cookie=next(c["value"] for c in context.cookies() if c["name"]=="rad_session")
                    # Confirmation is an explicit user decision, not an
                    # automatic rebinding of the logged-in account.
                    page.once("dialog",lambda dialog:dialog.dismiss())
                    page.locator("#ibkr-switch-account").click()
                    expect(page.locator("#ibkr-switch-account")).to_be_visible()
                    assert state.exists()
                    page.once("dialog",lambda dialog:dialog.accept())
                    with page.expect_response(lambda res:res.url.endswith("/api/disconnect") and res.status==200):
                        page.locator("#ibkr-switch-account").click()
                    expect(page.locator("#entry-button")).to_be_visible(timeout=20000)
                    assert guest.request.get(app.origin+"/api/dashboard",headers={"Cookie":"rad_session="+revoked_cookie}).status==401
                    assert not state.exists()
                    assert context.request.get(app.origin+"/api/dashboard").status==401
                    wait_warmed(app.tenant_pool,guest.request,app.origin)
                    assert counts["prepare"]==warmed+3
                    page.locator("#entry-button").click()
                    expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=20000)
                    page.locator(".paper-toggle").click()
                    page.locator("#ibkr-username").fill("paper")
                    page.locator("#ibkr-password").fill("synthetic-paper-only")
                    page.locator("#ibkr-connect").click()
                    expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=20000)
                    expect(page.locator("#nav")).to_have_text("3,333.00",timeout=20000)
                    assert guest.request.get(app.origin+"/api/dashboard",headers={"Cookie":"rad_session="+revoked_cookie}).status==401
                    active=next(iter(app.tenant_pool.leases.values())).target.engine.broker
                    assert active.mode=="PAPER" and active.account=="DU789"
                    session=context.request.get(app.origin+"/api/session").json()
                    assert context.request.post(app.origin+"/api/disconnect",data={},headers={"Origin":app.origin,"X-CSRF-Token":session["csrf"]}).status==200
                    assert not state.exists()
                    # Fresh Live MFA: verify the actual browser login entrypoint
                    # automatically sends one scoped POST after identity verification.
                    new_auth_window(app)
                    fresh=wait_warmed(app.tenant_pool,guest.request,app.origin)
                    rb=runtime[0];rb.paper=False;rb.account="U123";rb.manual_enabled=True
                    permission[:]=["read_only"];enable_calls.clear()
                    permission_wait.clear();permission_entered.clear()
                    rb.manual_api_state=lambda:permission[0]
                    fresh.engine.broker.bridge.configure_live_manual_api=lambda identity:identity=="U123"
                    rb.configure_live_manual_api=configure_live
                    app.manual_factory=fresh.manual_factory=factory
                    page.reload()
                    page.locator("#entry-button").click()
                    expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=20000)
                    if page.locator("#ibkr-paper").is_checked():page.locator(".paper-toggle").click()
                    page.locator("#ibkr-username").fill("alice")
                    page.locator("#ibkr-password").fill("synthetic-password")
                    dashboard_reads=[]
                    def record_dashboard(request):
                        if request.url.endswith("/api/dashboard"):dashboard_reads.append(request.url)
                    page.on("request",record_dashboard)
                    # Synthetic first account-download timeout after verified
                    # identity. A transient initial load must stay in loading
                    # state and not open another native login or show stale NAV.
                    rejected_dashboard=[]
                    def first_dashboard_timeout(route):
                        if not rejected_dashboard:
                            rejected_dashboard.append(True)
                            route.fulfill(status=409,json={"code":"account_download_timeout","error":"synthetic first account download timeout"})
                        else:route.continue_()
                    page.route("**/api/dashboard",first_dashboard_timeout)
                    try:
                        with page.expect_request(lambda req:req.method=="POST" and req.url.endswith("/api/manual-order/enable")) as default_request:
                            page.locator("#ibkr-connect").click()
                            expect(page.locator("#connection")).to_have_text("正在加载",timeout=2000)
                            expect(page.locator("#nav")).to_have_text("—")
                            expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=2000)
                        assert default_request.value.post_data_json=={"confirmation":"ENABLE LIVE MANUAL API","default":True}
                        expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=20000)
                        # Deliberately hold the native lock longer than the
                        # ordinary quote timeout. Initial assets must already
                        # be visible; no competing read may blank the account.
                        assert permission_entered.wait(3)
                        expect(page.locator("#nav")).to_have_text("1,111.00",timeout=2000)
                        expect(page.locator("#connection")).to_have_text("已连接 · 正在核实交易权限")
                        assert len(dashboard_reads)==2
                        page.locator('[data-page="trade"]').click()
                        expect(page.locator("#trade-new")).to_be_disabled()
                        page.wait_for_timeout(4500)
                        expect(page.locator("#nav")).to_have_text("1,111.00")
                        assert len(dashboard_reads)==2 and permission[0]=="read_only"
                    finally:
                        permission_wait.set()
                        page.unroute("**/api/dashboard",first_dashboard_timeout)
                        page.remove_listener("request",record_dashboard)
                    expect(page.locator("#trade-orders-list")).to_contain_text("TEST",timeout=20000)
                    expect(page.locator("#trade-new")).to_be_enabled()
                    assert enable_calls==[True] and rb.submit_calls==0
                    session=context.request.get(app.origin+"/api/session").json()
                    assert context.request.post(app.origin+"/api/disconnect",data={},headers={"Origin":app.origin,"X-CSRF-Token":session["csrf"]}).status==200
                    app.manual_factory=None
                    print(f"{name}: resident startup before login, one-day inactivity, cookie restore after backend restart, guest denial and rewarm PASS")
                finally:context.close();guest.close();browser.close()
        finally:server.shutdown();server.server_close();thread.join()

def run_displaced():
    """Production owner mode, synthetic native login and read-only SDK."""
    from rad.tenant import TenantError
    class Displaced(OwnBroker):
        displaced=False
        upstream=False
        def snapshot(self):
            if self.upstream:raise TenantError("broker_upstream_unavailable","synthetic")
            if self.displaced:raise TenantError("account_download_timeout","stale")
            return super().snapshot()
        def authenticate(self):
            if self.offline:raise TenantError("handshake_timeout","pending")
            return super().authenticate()
    class Attended(OwnBridge):
        def login(self,body):
            result=super().login(body)
            submissions.append(True)
            # Only first sign-in succeeds immediately. All retries need approval.
            self.broker.offline=len(submissions)>1
            return result
    def submit(page,button):
        page.locator("#ibkr-username").fill("alice")
        page.locator("#ibkr-password").fill("synthetic-password")
        page.locator(button).click()
    with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
        app=App(SimpleNamespace(broker=OwnBroker(),lock=threading.RLock()),"legacy-pass","http://127.0.0.1")
        app.owner_key=b"x"*32
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(app));app.origin=f"http://127.0.0.1:{server.server_port}"
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for name in os.environ.get("RAD_TEST_BROWSERS","chromium,webkit").split(","):
                new_auth_window(app)
                now=[100];runtimes=[];submissions=[];errors=[]
                def prepare():
                    broker=Displaced();runtimes.append(broker)
                    bound=BoundBroker(broker,Attended(broker),clock=lambda:now[0])
                    return App(SimpleNamespace(broker=bound,lock=threading.RLock()),"unused",app.origin,gateway_login=bound)
                app.tenant_pool=ResidentPool([Slot("primary",prepare,lambda:None)],Path(tmp)/(name+".json"))
                app.tenant_pool.warm()
                browser=getattr(p,name).launch(headless=True)
                context=browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
                try:
                    page=context.new_page()
                    page.on("pageerror",lambda exc:errors.append(str(exc)))
                    page.goto(app.origin)
                    expect(page.locator("#entry-button")).to_have_text("解锁 Rad Trader")
                    page.locator("#password").fill("legacy-pass")
                    page.locator("#entry-button").click()
                    expect(page.locator("#ibkr-connect")).to_be_enabled()
                    submit(page,"#ibkr-connect")
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    # Open the owner's calendar during an upstream outage.
                    # A fresh page has no verified balance until recovery.
                    page.set_viewport_size({"width":390 if name=="webkit" else 1280,"height":844})
                    page.locator('[data-page="calendar"]').click()
                    runtimes[-1].upstream=True
                    expect(page.locator("#notice")).to_contain_text("IBKR 服务器连接中断")
                    expect(page.locator("#account-mode")).to_contain_text("旧数据")
                    page.reload()
                    expect(page.locator('[data-view="calendar"]')).to_be_visible()
                    expect(page.locator("#notice")).to_contain_text("IBKR 服务器连接中断")
                    expect(page.locator("#nav")).to_have_text("—")
                    expect(page.locator("#account-mode")).not_to_contain_text("旧数据")
                    expect(page.locator("#trade-new")).to_be_disabled()
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    runtimes[-1].upstream=False
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=8000)
                    expect(page.locator("#notice")).to_be_hidden()
                    assert len(runtimes)==len(submissions)==1
                    page.locator('[data-page="overview"]').click()
                    page.set_viewport_size({"width":402,"height":874})
                    # Owner-gated production UI: an untyped resident snapshot
                    # rejection is unresolved, not proof of logout. The fake
                    # broker's offline read raises the generic Rejected.
                    runtimes[-1].offline=True
                    expect(page.locator("#connection")).to_have_text("正在检查",timeout=5000)
                    expect(page.locator("#notice")).to_contain_text("60 秒")
                    expect(page.locator("#gateway-open")).to_be_visible()
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    expect(page.locator("#account-mode")).to_contain_text("旧数据")
                    expect(page.locator("#trade-new")).to_be_disabled()
                    runtimes[-1].offline=False
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=8000)
                    expect(page.locator("#notice")).to_be_hidden()
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    assert len(runtimes)==len(submissions)==1
                    # The stale SDK still has a matching identity, but no account read.
                    runtimes[-1].displaced=True
                    expect(page.locator("#notice")).to_contain_text("60 秒")
                    now[0]+=61
                    # A stale server outage age is not proof that the new
                    # foreground attempt has failed. It may recover by itself.
                    page.reload()
                    expect(page.locator("#connection")).to_have_text("正在加载")
                    expect(page.locator("#notice")).to_contain_text("60 秒")
                    expect(page.locator("#nav")).to_have_text("—")
                    runtimes[-1].displaced=False
                    expect(page.locator("#nav")).to_have_text("1,111.00",timeout=8000)
                    expect(page.locator("#notice")).to_be_hidden()
                    expect(page.locator("#gateway-dialog")).to_be_hidden()
                    assert len(runtimes)==len(submissions)==1
                    # Exercise a real browser transport failure and a follow-up
                    # read still pending after the old independent timer would
                    # have expired. An authenticated result may still arrive.
                    probe=context.browser.new_context(
                        storage_state=context.storage_state(),
                        viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
                    try:
                        checking=probe.new_page()
                        checking.on("pageerror",lambda exc:errors.append(str(exc)))
                        checking.clock.install()
                        checking.goto(app.origin)
                        expect(checking.locator("#nav")).to_have_text("1,111.00")
                        # Pause the clock before intercepting the next poll so a
                        # pending query begins near, not before, the deadline.
                        checking.clock.pause_at(checking.evaluate("Date.now()")/1000+0.5)
                        failed=[];held=[]
                        def transport_then_pending(route):
                            if not failed:
                                failed.append(True)
                                route.abort("failed")
                            else:held.append(route)
                        checking.route("**/api/dashboard",transport_then_pending)
                        checking.clock.fast_forward(1000)
                        expect(checking.locator("#notice")).to_contain_text("60 秒")
                        expect(checking.locator("#connection")).to_have_text("正在检查")
                        expect(checking.locator("#nav")).to_have_text("1,111.00")
                        expect(checking.locator("#account-mode")).to_contain_text("旧数据")
                        with checking.expect_request("**/api/dashboard"):
                            checking.clock.fast_forward(56000)
                        checking.evaluate("0")
                        assert len(held)==1
                        checking.clock.fast_forward(5000)
                        expect(checking.locator("#connection")).to_have_text("正在检查")
                        expect(checking.locator("#notice")).not_to_contain_text("自动检查已暂停")
                        expect(checking.locator("#nav")).to_have_text("1,111.00")
                        expect(checking.locator("#account-mode")).to_contain_text("旧数据")
                        held[0].continue_()
                        checking.unroute("**/api/dashboard",transport_then_pending)
                        expect(checking.locator("#nav")).to_have_text("1,111.00")
                        expect(checking.locator("#notice")).to_be_hidden()
                        expect(checking.locator("#gateway-dialog")).to_be_hidden()
                        assert len(runtimes)==len(submissions)==1
                    finally:probe.close()
                    # A freshly observed, sustained failure still stops automatic
                    # reads after the budget, but must not claim auth was lost.
                    runtimes[-1].displaced=True
                    expect(page.locator("#notice")).to_contain_text("60 秒")
                    page.evaluate("() => { window.recoveryTestNow=Date.now; Date.now=()=>window.recoveryTestNow()+61000; }")
                    expect(page.locator("#notice")).to_contain_text("自动检查已暂停")
                    expect(page.locator("#connection")).to_have_text("待确认")
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    expect(page.locator("#account-mode")).to_contain_text("旧数据")
                    page.evaluate("() => { Date.now=window.recoveryTestNow; delete window.recoveryTestNow; }")
                    page.locator("#gateway-open").click()
                    expect(page.locator("#ibkr-reset")).to_be_visible()
                    assert len(runtimes)==len(submissions)==1
                    submit(page,"#ibkr-reset")
                    expect(page.locator("#ibkr-login-status")).to_contain_text("IBKR Mobile")
                    expect(page.locator("#ibkr-login-form")).to_be_hidden()
                    expect(page.locator("#ibkr-retry")).to_be_hidden()
                    expect(page.locator("#ibkr-time")).to_contain_text("秒后可重试")
                    with page.expect_response("**/api/gateway-login/ready") as pending:
                        page.wait_for_timeout(550)
                    assert pending.value.json()["code"]=="handshake_timeout"
                    expect(page.locator("#ibkr-step")).to_have_text("等待手机验证")
                    now[0]+=16
                    page.reload()
                    expect(page.locator("#ibkr-retry")).to_be_visible()
                    expect(page.locator("#ibkr-password")).to_have_value("")
                    assert len(runtimes)==len(submissions)==2
                    page.set_viewport_size({"width":320,"height":700})
                    assert page.locator("#gateway-auth").evaluate("e=>e.scrollWidth<=e.clientWidth")
                    page.locator("#ibkr-retry").click()
                    expect(page.locator("#ibkr-connect")).to_be_enabled()
                    assert len(runtimes)==3 and len(submissions)==2
                    expect(page.locator("#ibkr-username")).to_have_value("")
                    submit(page,"#ibkr-connect")
                    expect(page.locator("#ibkr-wait")).to_be_visible()
                    # Simulate iOS suspension past the deadline. No new challenge.
                    now[0]+=91
                    page.evaluate("""() => {
                        const original=Date.now;
                        Date.now=()=>original()+91000;
                        document.dispatchEvent(new Event('visibilitychange'));
                    }""")
                    expect(page.locator("#ibkr-login-status")).to_contain_text("超时")
                    expect(page.locator("#ibkr-login-spinner")).to_be_hidden()
                    expect(page.locator("#ibkr-reset")).to_be_enabled()
                    expect(page.locator("#ibkr-retry")).to_contain_text("检查连接")
                    page.locator("#ibkr-retry").click()
                    expect(page.locator("#ibkr-login-status")).to_contain_text("未能恢复")
                    assert len(runtimes)==len(submissions)==3
                    submit(page,"#ibkr-reset")
                    expect(page.locator("#ibkr-login-status")).to_contain_text("IBKR Mobile")
                    runtimes[-1].offline=False
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                    expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=5000)
                    expect(page.locator("#nav")).to_have_text("1,111.00")
                    assert len(runtimes)==len(submissions)==4
                    assert not errors,errors
                    print(f"{name}: displaced account, stalled phone approval, bounded recovery, reload, deliberate retry and foreground approval PASS")
                finally:context.close();browser.close()
        finally:server.shutdown();server.server_close();thread.join()

def run_captcha():
    # Real HTTP and both browser engines; deterministic Cloudflare stand-in.
    # Production acceptance separately requires the real challenge iframe.
    from rad.captcha import Turnstile
    with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p:
        app=App(SimpleNamespace(broker=OwnBroker(),lock=threading.RLock()),"legacy-pass","http://127.0.0.1")
        app.owner_key=b"x"*32
        counts={"prepare":0,"release":0}
        def prepare():
            counts["prepare"]+=1
            broker=OwnBroker();bound=BoundBroker(broker,OwnBridge(broker))
            return App(SimpleNamespace(broker=bound,lock=threading.RLock()),"unused",app.origin,gateway_login=bound)
        def release():counts["release"]+=1
        app.tenant_pool=ResidentPool([Slot("primary",prepare,release)],Path(tmp)/"resident.json")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(app));app.origin=f"http://127.0.0.1:{server.server_port}"
        redeemed=set()
        def verify(token):
            if token=="server-rejected":return {"success":False,"error-codes":["invalid-input-secret"]}
            if token in redeemed:return {"success":False,"error-codes":["timeout-or-duplicate"]}
            redeemed.add(token)
            return {"success":token.startswith("synthetic-token"),"hostname":"127.0.0.1","action":"owner_login"}
        app.captcha=Turnstile("synthetic_sitekey","synthetic_secret",app.origin,verify)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for name in os.environ.get("RAD_TEST_BROWSERS","chromium,webkit").split(","):
                new_auth_window(app)
                browser=getattr(p,name).launch(headless=True);context=browser.new_context(viewport={"width":402,"height":874})
                wait_warmed(app.tenant_pool)
                page=context.new_page();attempts=[];errors=[]
                redeemed.clear()
                page.on("pageerror",lambda error:errors.append(str(error)))
                script="""window.turnstile={render:(selector,opts)=>{window.challenge=opts;const frame=document.createElement('iframe');frame.title='synthetic challenge';document.querySelector(selector).append(frame);return 'widget';},remove:()=>{document.querySelector('#captcha-widget').replaceChildren();}};window.radTurnstileLoaded();"""
                def route_script(route):
                    attempts.append(1)
                    if len(attempts)==1:route.abort("failed")
                    else:route.fulfill(status=200,content_type="text/javascript",body=script)
                page.route("https://challenges.cloudflare.com/turnstile/v0/api.js?*",route_script)
                page.goto(app.origin)
                expect(page.locator("#password")).to_be_visible()
                expect(page.locator("#captcha-box")).to_be_visible()
                expect(page.locator("#captcha-retry")).to_be_visible()
                expect(page.locator("#entry-button")).to_be_disabled()
                page.locator("#captcha-retry").click()
                expect(page.locator("#captcha-widget iframe")).to_be_visible()
                expect(page.locator("#entry-button")).to_be_disabled()
                page.evaluate("window.challenge.callback('synthetic-token')")
                expect(page.locator("#entry-button")).to_be_enabled()
                page.evaluate("window.challenge['expired-callback']()")
                expect(page.locator("#entry-button")).to_be_disabled()
                expect(page.locator("#captcha-retry")).to_be_visible()
                page.locator("#captcha-retry").click()
                page.evaluate("window.challenge.callback('synthetic-token')")
                page.locator("#password").fill("wrong")
                page.locator("#entry-button").click()
                expect(page.locator("#notice")).to_contain_text("设备授权密码错误")
                expect(page.locator("#entry-button")).to_be_disabled()
                assert context.request.get(app.origin+"/api/dashboard").status==401
                # A green client widget must not mask server rejection.
                page.evaluate("window.challenge.callback('server-rejected')")
                page.locator("#password").fill("legacy-pass")
                page.locator("#entry-button").click()
                expect(page.locator("#captcha-status")).to_contain_text("invalid-input-secret")
                expect(page.locator("#captcha-retry")).to_be_visible()
                expect(page.locator("#entry-button")).to_be_disabled()
                assert context.request.get(app.origin+"/api/dashboard").status==401
                page.locator("#captcha-retry").click()
                page.evaluate("window.challenge.callback('synthetic-token-fresh')")
                page.locator("#password").fill("legacy-pass")
                # Fresh leases must open the login form without first waiting
                # for a full dashboard read (including an unavailable SDK).
                premature_dashboard=[]
                def reject_premature_dashboard(route):
                    premature_dashboard.append(True)
                    route.abort("failed")
                page.route("**/api/dashboard",reject_premature_dashboard)
                page.locator("#entry-button").click()
                expect(page.locator("#gateway-dialog")).to_be_visible(timeout=5000)
                expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=5000)
                assert not premature_dashboard
                page.unroute("**/api/dashboard",reject_premature_dashboard)
                page.locator("#ibkr-username").fill("alice")
                page.locator("#ibkr-password").fill("synthetic-password")
                page.locator("#ibkr-connect").click()
                expect(page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                # A trusted device with a lost/different browser session must be
                # offered fresh owner proof; its device cookie cannot take over.
                old_context=context;old_csrf=context.request.get(app.origin+"/api/session").json()["csrf"]
                before=counts.copy()
                recovered=browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
                recovered.add_cookies([cookie for cookie in context.cookies() if cookie["name"]=="rad_device"])
                next_page=recovered.new_page()
                next_page.on("pageerror",lambda error:errors.append(str(error)))
                next_page.route("https://challenges.cloudflare.com/turnstile/v0/api.js?*",lambda route:route.fulfill(status=200,content_type="text/javascript",body=script))
                next_page.goto(app.origin)
                expect(next_page.locator("#password")).to_be_hidden()
                next_page.locator("#entry-button").click()
                expect(next_page.locator("#password")).to_be_visible()
                expect(next_page.locator("#captcha-widget iframe")).to_be_visible()
                expect(next_page.locator("#notice")).to_contain_text("旧浏览器会话将退出")
                expect(next_page.locator("#entry-button")).to_be_disabled()
                assert old_context.request.get(app.origin+"/api/dashboard").status==200
                replay=recovered.request.post(app.origin+"/api/start",data={"password":"legacy-pass","captcha":"synthetic-token-fresh"},headers={"Origin":app.origin})
                assert replay.status==409 and replay.json()["code"]=="captcha_required"
                assert old_context.request.get(app.origin+"/api/dashboard").status==200
                assert counts==before
                next_page.evaluate("window.challenge.callback('synthetic-token-owner-wrong')")
                next_page.locator("#password").fill("wrong")
                next_page.locator("#entry-button").click()
                expect(next_page.locator("#notice")).to_contain_text("设备授权密码错误")
                assert old_context.request.get(app.origin+"/api/dashboard").status==200
                next_page.evaluate("window.challenge.callback('synthetic-token-owner-recover')")
                next_page.locator("#password").fill("legacy-pass")
                next_page.locator("#entry-button").click()
                expect(next_page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                assert old_context.request.get(app.origin+"/api/dashboard").status==401
                assert old_context.request.post(app.origin+"/api/logout",data={},headers={"Origin":app.origin,"X-CSRF-Token":old_csrf}).status==401
                assert recovered.request.get(app.origin+"/api/dashboard").status==200
                assert counts==before,"Owner recovery restarted the resident Gateway"
                old_context.close();context=recovered;page=next_page
                session=context.request.get(app.origin+"/api/session").json()
                assert context.request.post(app.origin+"/api/logout",data={},headers={"Origin":app.origin,"X-CSRF-Token":session["csrf"]}).json()["broker_retained"] is True
                page.reload()
                expect(page.locator("#entry-button")).to_be_enabled()
                page.locator("#entry-button").click()
                expect(page.locator("#captcha-widget iframe")).to_be_visible()
                page.evaluate("window.challenge.callback('synthetic-token-recovery')")
                page.locator("#password").fill("legacy-pass")
                page.locator("#entry-button").click()
                expect(page.locator("#nav")).to_have_text("1,111.00",timeout=20000)
                assert redeemed=={"synthetic-token","synthetic-token-fresh","synthetic-token-owner-wrong","synthetic-token-owner-recover","synthetic-token-recovery"}
                session=context.request.get(app.origin+"/api/session").json()
                assert context.request.post(app.origin+"/api/disconnect",data={},headers={"Origin":app.origin,"X-CSRF-Token":session["csrf"]}).status==200
                assert not errors,errors
                context.close();browser.close()
                print(f"{name}: CAPTCHA denial, fresh owner recovery across mobile browsers, old cookie revocation and parked unlock PASS")
        finally:server.shutdown();server.server_close();thread.join()

if __name__=="__main__":
    run()
    run_resident()
    run_displaced()
    run_captcha()
