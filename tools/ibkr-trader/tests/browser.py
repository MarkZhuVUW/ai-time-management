"""Real HTTP + mobile browser tests using exclusively synthetic broker data."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import threading
from http.server import ThreadingHTTPServer
from playwright.sync_api import sync_playwright, expect
from rad.server import App, handler
from rad.engine import Engine
from rad.journal import Journal
from rad.gateway_login import response as login_response
from rad.strategy_store import StrategyStore
from types import SimpleNamespace
from unittest.mock import patch
from fakes import FakeBroker, history_fixture


def run():
    release=['a'*40]
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p, patch('rad.server.site_revision',side_effect=lambda:release[0]):
        history=Path(tmp)/'history.json';history.write_text(json.dumps(history_fixture()))
        broker=FakeBroker();broker.account='DU123';engine=Engine(broker,Journal(Path(tmp)/'state'),{'USD':'2'})
        app=App(engine,'test-pass','http://127.0.0.1',str(history),gateway_login=SimpleNamespace(status=lambda:login_response('login_ready')),
                strategy_store=StrategyStore(Path(tmp)/'strategies.sqlite3'))
        server=ThreadingHTTPServer(('127.0.0.1',0),handler(app));app.origin=f'http://127.0.0.1:{server.server_port}'
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for browser_name in os.environ.get('RAD_TEST_BROWSERS','chromium,webkit').split(','):
                engine.halt(True);broker.offline=False;release[0]='a'*40
                executable=os.environ.get('RAD_CHROMIUM_PATH') if browser_name=='chromium' else None
                # WPE headless binary avoids unused GTK desktop dependencies on Linux.
                if browser_name=='webkit' and sys.platform=='linux':
                    candidate=Path.home()/'.cache/ms-playwright/webkit-2336/pw_run.sh'
                    if candidate.exists():executable=str(candidate)
                browser=getattr(p,browser_name).launch(headless=True,executable_path=executable)
                context=browser.new_context(viewport={'width':402,'height':874},is_mobile=True,has_touch=True,device_scale_factor=3)
                page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                gateway_requests=[]
                def gateway_fixture(route):
                    gateway_requests.append(route.request.url)
                    route.fulfill(status=200,content_type='text/html',body='<html><body><h1>Synthetic gateway fixture</h1></body></html>')
                page.route('**/gateway/**',gateway_fixture)
                page.goto(app.origin)
                # Native iOS compositing needs a real device; assert the edge
                # surface contract and its lack of interaction in both engines.
                edge=page.locator('.ios-status-edge')
                expect(edge).to_have_count(1)
                expect(edge).to_have_attribute('aria-hidden','true')
                expect(edge).to_be_hidden()
                edge_rule=page.evaluate("""()=>{
                    function find(rules){for(const r of rules){
                        if(r.selectorText==='.ios-status-edge' && r.style.position==='fixed') return r.cssText;
                        if(r.cssRules){const nested=find(r.cssRules);if(nested)return nested;}
                    }return null;}
                    for(const sheet of document.styleSheets){const rule=find(sheet.cssRules);if(rule)return rule;}
                    return null;
                }""")
                assert edge_rule, 'missing standalone edge surface'
                # Exercise the existing same-origin stylesheet through CSSOM. Do not
                # inject an inline <style> or bypass the production CSP.
                forced_edge=page.evaluate("""rule=>{
                    const sheet=document.querySelector('link[href="./style.css"]').sheet;
                    return sheet.insertRule(rule,sheet.cssRules.length);
                }""",edge_rule)
                assert edge.evaluate("""e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();
                    return e.childNodes.length===0 && s.position==='fixed' && s.pointerEvents==='none' &&
                        s.backgroundClip==='text' && s.backgroundColor!=='rgba(0, 0, 0, 0)' &&
                        r.top===0 && r.left===0 && r.width===innerWidth && r.height>10 &&
                        document.elementFromPoint(innerWidth/2,4)!==e;
                }"""), 'edge must be full-width, non-interactive and non-painting'
                page.evaluate("""index=>document.querySelector('link[href="./style.css"]').sheet.deleteRule(index)""",forced_edge)
                expect(edge).to_be_hidden()
                expect(page.locator('#gateway-open')).to_be_hidden()
                assert page.locator('#gateway-frame').get_attribute('src') in (None,'about:blank')
                assert not gateway_requests
                expect(page.locator('#startup-status')).to_be_hidden()
                expect(page.locator('#password')).to_be_editable()
                page.locator('#password').fill('test-pass');page.get_by_role('button',name='进入终端').click()
                expect(page.locator('#nav')).to_have_text('4,000.00');expect(page.locator('#leverage')).to_have_text('0.50×')
                # Simulate a hot static release while the mobile app stays open.
                # Its next normal read reloads the page, preserving authentication.
                with page.expect_navigation(timeout=15000):
                    release[0]='b'*40
                expect(page.locator('#nav')).to_have_text('4,000.00')
                expect(page.locator('#login-card')).to_be_hidden()

                # A steady NAV must still show a polling indicator, not a fake price move.
                expect(page.locator('#auto-refresh-status')).to_be_visible()
                assert page.locator('#auto-refresh-status i').evaluate("(e)=>getComputedStyle(e,'::after').animationName")=='refresh-pulse'
                page.emulate_media(reduced_motion='reduce')
                assert page.locator('#auto-refresh-status i').evaluate("(e)=>getComputedStyle(e,'::after').animationName")=='none'
                expect(page.locator('#auto-refresh-status')).to_be_visible()
                page.emulate_media(reduced_motion='no-preference')
                expect(page.locator('#holding-count')).to_have_text('1')
                expect(page.locator('#live-position-value')).to_have_count(0)
                expect(page.locator('.nav-card')).not_to_contain_text('Market Value')
                expect(page.get_by_role('table',name='Positions sorted by market value')).to_be_visible()
                expect(page.get_by_role('columnheader',name='Value ↓')).to_be_visible()
                expect(page.locator('.position-return-label')).to_have_text('USD return')
                expect(page.locator('.position-return')).to_have_text('+25.00%')
                expect(page.locator('#daily-pnl-amount')).to_have_text('—')
                expect(page.locator('#daily-pnl-return')).to_be_visible()
                # One-click local-only privacy across refresh and all navigation.
                toggle=page.get_by_role('button',name='Hide amounts')
                weight=page.locator('.position-weight').inner_text()
                toggle.click()
                expect(toggle).to_have_attribute('aria-pressed','true')
                for selector in ('#nav','#cash','#daily-pnl-amount','#profit','#profit-flow','.position-quantity','.position-valuation','.position-average-cost','.position-effective-cost'):
                    expect(page.locator(selector)).to_be_hidden()
                expect(page.locator('.nav-card .mask-value')).to_be_visible()
                expect(page.locator('.position-weight')).to_have_text(weight)
                expect(page.locator('.position-return')).to_have_text('+25.00%')
                expect(page.locator('#daily-pnl-return')).to_be_visible()
                expect(page.locator('#profit-return')).to_be_visible()
                expect(page.locator('#profit-detail')).not_to_contain_text('NZ$')
                for width in (320,402,1440):
                    page.set_viewport_size({'width':width,'height':874})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),width
                    box=toggle.bounding_box()
                    assert box and box['width']>=44 and box['height']>=44
                page.set_viewport_size({'width':402,'height':874})
                page.reload()
                expect(toggle).to_have_attribute('aria-pressed','true')
                expect(page.locator('.position-weight')).to_have_text(weight)
                expect(page.locator('#nav')).to_be_hidden()
                toggle.click()
                expect(page.locator('#nav')).to_be_visible()
                expect(page.locator('#nav')).to_have_text('4,000.00')
                expect(page.locator('.position-weight')).to_have_text(weight)

                # Headline uses verified net deposits, not total account NAV.
                principal_history={**history_fixture(),'inception':True,'confirmed_through':'2026-03-01',
                    'portfolio':[{'date':'2026-02-28','value':'4000','deposits':'2000'},
                                 {'date':'2026-03-01','value':'4100','deposits':'2000'}]}
                history.write_text(json.dumps(principal_history))
                def principal_dashboard(route):
                    response=route.fetch()
                    if not response.ok:return route.fulfill(response=response)
                    payload=response.json()
                    payload['daily_pnl_nzd']='100'
                    payload['daily_pnl_timestamp']=__import__('time').time()
                    payload['nav_timestamp']=__import__('datetime').datetime.fromisoformat('2026-03-02T17:00:00+00:00').timestamp()
                    route.fulfill(response=response,json=payload)
                page.route('**/api/dashboard',principal_dashboard)
                try:
                    with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                        page.locator('#refresh').click()
                    expect(page.locator('#daily-pnl-amount')).to_have_text('NZ$ −100.00')
                    expect(page.locator('#daily-pnl-return')).to_have_text('−5.00%')
                    expect(page.locator('#daily-pnl-detail')).to_contain_text('Intraday estimate')
                    expect(page.locator('#daily-pnl-detail')).to_contain_text('confirmed net deposits')
                finally:
                    page.unroute('**/api/dashboard',principal_dashboard)
                    history.write_text(json.dumps(history_fixture()))
                    with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                        page.locator('#refresh').click()

                expect(page.locator('.methodology')).not_to_have_attribute('open','')
                for control in ('#refresh','[data-page="overview"]'):
                    bounds=page.locator(control).bounding_box()
                    assert bounds['width']>=43.99 and bounds['height']>=43.99,bounds
                expect(page.locator('#gateway-open')).to_be_visible();expect(page.locator('#gateway-help')).to_be_hidden()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                for width in [320,1440,402]:
                    page.set_viewport_size({'width':width,'height':874})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
                    page.locator('#gateway-open').click();expect(page.locator('#gateway-dialog')).to_be_visible()
                    expect(page.locator('#ibkr-username')).to_be_visible()
                    expect(page.locator('#ibkr-paper')).not_to_be_checked()
                    page.locator('.paper-toggle').click()
                    expect(page.locator('#ibkr-paper')).to_be_checked()
                    expect(page.locator('#ibkr-intro')).to_contain_text('Paper Trading')
                    page.locator('.paper-toggle').click()
                    expect(page.locator('#ibkr-paper')).not_to_be_checked()
                    expect(page.locator('#gateway-frame')).to_be_hidden()
                    page.locator('#gateway-advanced summary').click()
                    expect(page.frame_locator('#gateway-frame').get_by_role('heading')).to_have_text('Synthetic gateway fixture')
                    assert gateway_requests[-1]==app.origin+'/gateway/vnc.html?autoconnect=1&resize=scale&path=gateway/websockify'
                    assert page.url==app.origin+'/'
                    bounds=page.locator('#gateway-dialog').bounding_box()
                    assert bounds['width']<=width and bounds['height']<=874,bounds
                    with page.expect_request(app.origin+'/api/dashboard'), page.expect_response(app.origin+'/api/history') as refreshed:
                        page.locator('#gateway-close' if width==1440 else '#gateway-finish').click()
                    refreshed.value.finished()
                    expect(page.locator('#gateway-dialog')).to_be_hidden()
                    expect(page.locator('#gateway-frame')).to_have_attribute('src','about:blank')
                if os.environ.get('RAD_SCREENSHOTS'):
                    out=Path(os.environ['RAD_SCREENSHOTS']);out.mkdir(parents=True,exist_ok=True)
                    page.screenshot(path=str(out/f'{browser_name}-synthetic-overview.png'),full_page=True)
                expect(page.locator('[data-page]')).to_have_count(5)
                expect(page.locator('[data-view]')).to_have_count(6)
                expect(page.locator('[data-page="trade-history"]')).to_be_visible()
                expect(page.locator('[data-page="trade"]')).to_have_count(0)
                page.locator('[data-page="calendar"]').click()
                expect(page.locator('[data-view="calendar"]')).to_be_visible()
                for control in ('#pnl-prev','#pnl-next','[data-calendar-view="month"]'):
                    bounds=page.locator(control).bounding_box()
                    assert bounds['width']>=43.99 and bounds['height']>=43.99,bounds
                expect(page.locator('[data-view="overview"]')).to_be_hidden()
                # Reduced motion disables both CSS and application motion.
                page.emulate_media(reduced_motion='reduce')
                page.locator('[data-page="overview"]').click()
                page.locator('[data-page="calendar"]').click()
                assert page.locator('[data-view="calendar"]').evaluate("(e)=>getComputedStyle(e).animationName")=='none'
                expect(page.locator('[data-view="calendar"] .card').first).to_be_visible()
                assert page.locator('[data-view="calendar"] .card').first.evaluate("(e)=>e.getAnimations().every(a=>a.playState!=='running')")
                page.emulate_media(reduced_motion='no-preference')
                expect(page.locator('#pnl-period')).to_have_value('2026-03')
                # Sparse month-to-month statements cannot prove a daily/monthly P&L.
                expect(page.locator('#pnl-total')).to_have_text('—')
                expect(page.locator('#pnl-coverage')).to_be_hidden()
                page.locator('#pnl-coverage-summary').click()
                expect(page.locator('#pnl-coverage')).to_be_visible()
                expect(page.locator('#pnl-coverage')).to_contain_text('cross-period interval')
                expect(page.locator('[data-date="2026-03-01"]')).to_be_disabled()
                page.locator('[data-calendar-view="year"]').click()
                expect(page.locator('#pnl-grid .pnl-cell')).to_have_count(12)
                expect(page.locator('#pnl-total')).to_have_text('+1,000.00')
                expect(page.locator('[data-date="2026-03"]')).to_be_disabled()
                # Exercise realistic consecutive closes, deposit and withdrawal.
                daily=history_fixture()
                daily['confirmed_through']='2026-03-04'
                daily['ranking_days']=[
                    {'date':'2026-03-01','rows':[{'conid':'101','symbol':'AAA','amount':'500'},{'conid':'102','symbol':'BBB','amount':'-100'}]},
                    {'date':'2026-03-02','rows':[{'conid':'101','symbol':'AAA','amount':'-50'},{'conid':'103','symbol':'CCC','amount':'-200'}]}]
                daily['portfolio']=[
                    {'date':'2026-02-28','value':'10000','deposits':'0'},
                    {'date':'2026-03-01','value':'12500','deposits':'2000'},
                    {'date':'2026-03-02','value':'11300','deposits':'1000'},
                    {'date':'2026-03-04','value':'11300','deposits':'1000'}]
                history.write_text(json.dumps(daily))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                page.locator('[data-calendar-view="month"]').click()
                expect(page.locator('#pnl-total')).to_have_text('+300.00')
                expect(page.locator('#pnl-return')).to_have_text('—') # full deposited principal unavailable
                page.locator('[data-calendar-view="all"]').click()
                expect(page.locator('#pnl-prev')).to_be_hidden()
                expect(page.locator('#pnl-period-label')).to_contain_text('Available history')
                expect(page.locator('#pnl-total')).to_have_text('+300.00')
                expect(page.locator('[data-date="2026"] .pnl-cell-mover')).to_have_text('▲ AAA')
                page.locator('[data-date="2026"]').click()
                expect(page.locator('#pnl-detail')).to_contain_text('NZ$ +300.00')
                page.locator('#calendar-reconciliation summary').click()
                expect(page.locator('#calendar-reconciliation .recon-rows')).to_contain_text('Ranking net NZ$ +150.00')
                for width in [320,402]:
                    page.set_viewport_size({'width':width,'height':874})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
                page.locator('[data-calendar-view="month"]').click()
                expect(page.locator('[data-date="2026-03-01"]')).to_have_class(__import__('re').compile('pnl-positive'))
                expect(page.locator('[data-date="2026-03-02"]')).to_have_class(__import__('re').compile('pnl-negative'))
                expect(page.locator('[data-date="2026-03-03"]')).to_be_disabled()
                expect(page.locator('[data-date="2026-03-04"] .pnl-day')).to_have_text('4*')
                page.locator('[data-date="2026-03-01"]').click()
                expect(page.locator('#pnl-detail')).to_contain_text('NZ$ +500.00')
                expect(page.locator('#pnl-detail')).to_contain_text('NZ$ +2,000.00')
                page.locator('[data-date="2026-03-02"]').click()
                expect(page.locator('#pnl-detail')).to_contain_text('NZ$ −200.00')
                expect(page.locator('#pnl-detail')).to_contain_text('NZ$ −1,000.00')
                page.locator('[data-calendar-metric="return"]').click()
                expect(page.locator('.pnl-cell-amount')).to_have_count(0)
                expect(page.locator('[data-date="2026-03-01"] .pnl-cell-return')).to_have_text('—') # no verified inception
                page.locator('[data-calendar-metric="amount"]').click()
                expect(page.locator('[data-date="2026-03-01"] .pnl-cell-return')).to_have_count(0)
                toggle.click()
                expect(page.locator('.pnl-cell-amount')).to_have_count(0)
                expect(page.locator('[data-date="2026-03-01"] .pnl-cell-return')).to_be_visible()
                expect(page.locator('#pnl-total')).to_be_hidden()
                expect(page.locator('#calendar-reconciliation')).to_be_hidden()
                expect(page.locator('#pnl-detail')).not_to_contain_text('NZ$')
                assert 'NZD' not in page.locator('[data-date="2026-03-01"]').get_attribute('aria-label')
                toggle.click()
                expect(page.locator('[data-date="2026-03-01"] .pnl-cell-amount')).to_be_visible()
                expect(page.locator('[data-date="2026-03-01"] .pnl-cell-return')).to_have_count(0)
                page.locator('[data-calendar-metric="both"]').click()
                expect(page.locator('[data-date="2026-03-01"] .pnl-cell-return')).to_be_visible()
                page.locator('#pnl-prev').click()
                expect(page.locator('#pnl-period')).to_have_value('2026-02')
                expect(page.locator('#pnl-total')).to_have_text('—')
                expect(page.locator('#pnl-detail')).to_be_hidden()
                page.locator('#pnl-next').click()
                expect(page.locator('#pnl-total')).to_have_text('+300.00')
                page.locator('[data-calendar-view="year"]').click()
                expect(page.locator('[data-date="2026-03"]')).to_be_enabled()
                page.locator('[data-date="2026-03"]').click()
                expect(page.locator('#pnl-detail')).to_contain_text('NZ$ +300.00')
                page.locator('#pnl-prev').click()
                expect(page.locator('#pnl-year')).to_have_value('2025')
                expect(page.locator('#pnl-total')).to_have_text('—')
                page.locator('#pnl-next').click()
                expect(page.locator('#pnl-year')).to_have_value('2026')
                page.locator('[data-page="ranking"]').click()
                page.locator('#ranking-period').select_option('OPEN')
                expect(page.locator('#ranking-profit')).to_have_text('+150.00')
                expect(page.locator('#ranking-coverage-summary')).to_contain_text('Current holdings')
                expect(page.locator('#pnl-reconciliation')).to_be_hidden()
                page.locator('#ranking-coverage-summary').click()
                expect(page.locator('#ranking-coverage')).to_be_visible()
                expect(page.locator('#ranking-coverage')).to_contain_text('Current holdings')
                # Unchanged quote polls must not tear down or replay ranking rows.
                first=page.locator('#ranking-list .ranking-row').first.element_handle()
                with page.expect_response(lambda resp:resp.url.endswith('/api/dashboard') and resp.status==200):
                    page.locator('#refresh').click()
                assert first.evaluate('(e)=>e.isConnected')
                page.locator('#ranking-period').select_option('ALL')
                expect(page.locator('#ranking-profit')).to_have_text('+450.00')
                expect(page.locator('#ranking-net')).to_have_text('+300.00')
                expect(page.locator('#ranking-unattributed-value')).to_have_text('+150.00')
                expect(page.locator('#ranking-loss')).to_have_text('−300.00')
                expect(page.locator('#ranking-list .ranking-symbol')).to_have_text('AAA')
                expect(page.locator('#ranking-coverage')).to_contain_text('report days missing')
                toggle.click()
                for selector in ('#ranking-net','#ranking-profit','#ranking-loss','#ranking-principal','#ranking-unattributed','#ranking-fx','#pnl-reconciliation'):
                    expect(page.locator(selector)).to_be_hidden()
                expect(page.locator('.ranking-row .private-amount').first).to_be_hidden()
                expect(page.locator('.ranking-symbol').first).to_be_visible()
                expect(page.locator('#ranking-return')).to_be_visible()
                assert page.locator('.ranking-bar').first.evaluate('(e)=>e.max===100 && e.value<=100')
                expect(page.locator('#ranking-coverage-summary')).not_to_contain_text('+150.00')
                toggle.click()
                expect(page.locator('#ranking-net')).to_be_visible()
                expect(page.locator('#ranking-net')).to_have_text('+300.00')
                page.locator('#pnl-reconciliation summary').click()
                expect(page.locator('#pnl-reconciliation .recon-rows')).to_contain_text('Ranking net NZ$ +150.00')
                expect(page.locator('#pnl-reconciliation .recon-rows')).to_be_visible()
                # One live amount must update All automatically without a
                # separate daily ranking and without a manual refresh.
                from datetime import datetime
                from zoneinfo import ZoneInfo
                live_amount=["25"]
                live_day=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
                def ranking_live(route):
                    response=route.fetch()
                    if response.ok:
                        payload=response.json()
                        payload["holdings"][0].update(daily_pnl_nzd=live_amount[0],
                            daily_pnl_date=live_day,daily_pnl_timestamp=datetime.now().timestamp())
                        route.fulfill(response=response,json=payload)
                    else:route.fulfill(response=response)
                page.route("**/api/dashboard",ranking_live)
                try:
                    expect(page.locator('#ranking-profit')).to_have_text('+475.00')
                    expect(page.locator('#ranking-coverage')).to_contain_text('Today estimated')
                    live_amount[0]="-7"
                    expect(page.locator('#ranking-loss')).to_have_text('−307.00')
                finally:page.unroute("**/api/dashboard",ranking_live)
                expect(page.locator('#ranking-loss')).to_have_text('−300.00')
                # After the session ends, the cached observation is still
                # included automatically; an official interval supersedes it.
                from datetime import timedelta
                prior=datetime.now(ZoneInfo("America/New_York"))-timedelta(days=1)
                prior_day=prior.date().isoformat()
                settled=[False]
                def ranking_pending(route):
                    response=route.fetch()
                    if not response.ok:return route.fulfill(response=response)
                    payload=response.json()
                    rows=[{"conid":"101","symbol":"AAA","amount":"25"}]
                    payload["ranking_estimates"]=[{"date":prior_day,"as_of":prior.timestamp(),"missing":0,"rows":rows}]
                    if settled[0]:
                        payload["ranking_days"].append({"date":prior_day,"rows":[{**rows[0],"amount":"30"}]})
                    route.fulfill(response=response,json=payload)
                page.route("**/api/history",ranking_pending)
                try:
                    page.locator('#refresh').click()
                    expect(page.locator('#ranking-profit')).to_have_text('+475.00')
                    expect(page.locator('#ranking-coverage')).to_contain_text('Estimated · '+prior_day)
                    settled[0]=True
                    page.locator('#refresh').click()
                    expect(page.locator('#ranking-profit')).to_have_text('+480.00')
                    expect(page.locator('#ranking-coverage')).not_to_contain_text('Estimated · '+prior_day)
                finally:page.unroute("**/api/history",ranking_pending)
                page.locator('#refresh').click()
                expect(page.locator('#ranking-profit')).to_have_text('+450.00')
                page.locator('[data-ranking-mode="losses"]').click()
                expect(page.locator('#ranking-list .ranking-symbol')).to_have_text(['CCC','BBB'])

                # Real account-level categories enter the same sorted list,
                # without adding dividends/commissions already in stock Total.
                ranked_history={**daily,'pnl_bridge':[{'date':'2026-03-01','components':{
                    'mtm':'490','dividends':'20','commissions':'-10',
                    'fx_translation':'-25','interest':'7','fees':'-5'}}]}
                history.write_text(json.dumps(ranked_history))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                expect(page.locator('#ranking-loss')).to_have_text('−330.00')
                expect(page.locator('#ranking-list .ranking-symbol')).to_have_text(['CCC','BBB','FX translation','Other fees'])
                page.locator('[data-ranking-mode="gains"]').click()
                expect(page.locator('#ranking-profit')).to_have_text('+457.00')
                expect(page.locator('#ranking-list .ranking-symbol')).to_have_text(['AAA','Cash interest'])
                history.write_text(json.dumps(daily))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                page.locator('[data-ranking-mode="losses"]').click()

                page.locator('#ranking-period').select_option('MTD')
                # MTD means the actual New York calendar month, not the last
                # archived report month. The fixed March fixture may be older.
                current_month=page.evaluate("new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit'}).format(new Date())")
                expect(page.locator('#ranking-loss')).to_have_text('−300.00' if current_month=='2026-03' else '—')
                expect(page.locator('#ranking-live-shortcut')).to_have_count(0)
                expect(page.locator('#ranking-period option[value=LIVE]')).to_have_count(0)
                for width in (320,402,1440):
                    page.set_viewport_size({'width':width,'height':874})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                # Restore the original overview fixture for existing tests.
                history.write_text(json.dumps(history_fixture()))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                for width in (320,402,1440):
                    page.set_viewport_size({'width':width,'height':874})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                page.locator('[data-page="overview"]').click()
                expect(page.locator('[data-view="overview"]')).to_be_visible()
                # Strategy loading/empty/error states use synthetic route
                # failures only; no broker or Paper account is involved.
                strategy_fail=[True]
                def strategy_route(route):
                    if strategy_fail[0] and route.request.method=='GET':
                        route.fulfill(status=503,json={'error':'Synthetic strategy failure'})
                    else:route.continue_()
                page.route('**/api/strategies',strategy_route)
                page.locator('[data-page="strategies"]').click()
                expect(page.locator('[data-view="strategies"]')).to_be_visible()
                expect(page.locator('#strategy-status')).to_contain_text("Couldn't load strategies")
                expect(page.locator('#strategy-safety')).to_contain_text('Strategy status unavailable')
                expect(page.locator('#strategy-list')).to_contain_text('Strategies are unavailable')
                expect(page.locator('#strategy-add')).to_be_disabled()
                strategy_fail[0]=False
                page.locator('#strategy-status').get_by_role('button',name='Retry').click()
                expect(page.locator('#strategy-list')).to_contain_text('No strategies saved yet')
                expect(page.locator('#strategy-status')).to_contain_text('Last updated')
                expect(page.locator('#strategy-safety')).to_contain_text('PAPER execution is not configured')
                expect(page.locator('#strategy-add')).to_be_enabled()
                # Hold the next refresh in flight to observe the loading state.
                page.locator('[data-page="overview"]').click()
                page.evaluate("""()=>{const orig=window.fetch;window.__strategyFetch=orig;
                    window.fetch=(...args)=>String(args[0]).startsWith('/api/strategies')
                        ?new Promise(resolve=>{window.__releaseStrategies=()=>resolve(orig(...args));})
                        :orig(...args);}""")
                page.locator('[data-page="strategies"]').click()
                expect(page.locator('#strategy-status')).to_contain_text('Refreshing strategies')
                expect(page.locator('#strategy-list')).to_have_attribute('aria-busy','true')
                expect(page.locator('#strategy-add')).to_be_disabled()
                page.evaluate("()=>{const release=window.__releaseStrategies;window.fetch=window.__strategyFetch;release();}")
                expect(page.locator('#strategy-status')).to_contain_text('Last updated')
                expect(page.locator('#strategy-list')).to_have_attribute('aria-busy','false')
                expect(page.locator('#strategy-count')).to_have_text('0 / 10 Strategies')
                page.locator('#strategy-add').click()
                expect(page.locator('#strategy-dialog')).to_be_visible()
                page.locator('#strategy-name').fill('Browser fixture')
                page.locator('#strategy-currency').fill('ZZZ')
                options=page.locator('#strategy-options')
                expect(options).to_be_visible()
                options.locator('summary').click()
                days=page.locator('#strategy-weekdays input')
                expect(page.locator('#strategy-weekdays input:checked')).to_have_count(5)
                expect(page.locator('#strategy-weekend')).to_be_checked()
                expect(page.locator('#strategy-reinvest')).not_to_be_checked()
                for day in days.all():
                    day.uncheck()
                page.locator('#strategy-save').click()
                expect(page.locator('#strategy-day-error')).to_contain_text('at least one')
                page.get_by_role('checkbox',name='Friday').check()
                page.locator('#strategy-weekend').uncheck()
                page.locator('#strategy-save').click()
                expect(page.locator('#strategy-day-error')).to_contain_text('another entry day')
                page.get_by_role('checkbox',name='Monday').check()
                page.locator('#strategy-reinvest').check()
                expect(page.locator('#strategy-day-error')).to_be_hidden()
                assert options.evaluate('el => el.scrollWidth <= el.clientWidth')
                page.locator('#strategy-form button[type=submit]').click()
                card=page.locator('.strategy-card')
                expect(card).to_have_count(1)
                expect(page.locator('#strategy-count')).to_have_text('1 / 10 Strategies')
                expect(card).to_contain_text('MU')
                expect(card).to_contain_text('Disabled')
                expect(card).to_contain_text('ZZZ 1,000.00')
                expect(card.locator('.strategy-more')).not_to_have_attribute('open','')
                card.locator('.strategy-more summary').click()
                page.get_by_role('button',name='Capital',exact=True).click()
                page.locator('#strategy-capital-amount').fill('250')
                page.locator('#strategy-capital-form button[type=submit]').click()
                expect(card).to_contain_text('1,250')
                page.get_by_role('button',name='Capital History').click()
                expect(card.locator('.strategy-history-row')).to_have_count(2)
                page.get_by_role('button',name='Performance').click()
                expect(card.locator('.strategy-history')).to_contain_text('Strategy Equity')
                expect(card.locator('.strategy-history')).to_contain_text('ZZZ 1,250.00')
                expect(page.locator('#strategy-total-equity')).to_have_text('ZZZ 1,250.00')
                expect(page.locator('#strategy-combined-return')).to_have_text('0.00%')
                # A failed refresh keeps loaded rows, explicitly marked stale.
                strategy_fail[0]=True
                page.locator('[data-page="overview"]').click()
                page.locator('[data-page="strategies"]').click()
                expect(page.locator('#strategy-status')).to_contain_text("Couldn't refresh strategies")
                expect(page.locator('#strategy-status')).to_contain_text('may be stale')
                expect(card).to_have_count(1)
                expect(card.get_by_role('button',name='Edit')).to_be_disabled()
                expect(card.get_by_role('button',name='Archive')).to_be_disabled()
                expect(page.locator('#strategy-add')).to_be_disabled()
                strategy_fail[0]=False
                page.locator('#strategy-status').get_by_role('button',name='Retry').click()
                expect(page.locator('#strategy-status')).to_contain_text('Last updated')
                expect(card).to_have_count(1)
                expect(page.locator('#strategy-add')).to_be_enabled()
                # Offline marks the loaded strategies disconnected/stale;
                # reconnecting reloads them without a manual retry.
                context.set_offline(True)
                expect(page.locator('#strategy-status')).to_contain_text('Offline — showing strategies last loaded')
                expect(page.locator('#strategy-add')).to_be_disabled()
                expect(page.locator('#strategy-status').get_by_role('button',name='Retry')).to_be_disabled()
                expect(card.get_by_role('button',name='Capital',exact=True)).to_be_disabled()
                context.set_offline(False)
                expect(page.locator('#strategy-status')).to_contain_text('Last updated')
                expect(page.locator('#strategy-add')).to_be_enabled()
                page.unroute('**/api/strategies',strategy_route)
                with page.expect_download() as exported:
                    page.get_by_role('button',name='CSV Export').click()
                assert exported.value.suggested_filename=='mu-strategy.csv'
                page.get_by_role('button',name='Edit').click()
                expect(page.locator('#strategy-capital')).to_be_disabled()
                options.locator('summary').click()
                expect(page.locator('#strategy-weekdays input:checked')).to_have_count(2)
                expect(page.get_by_role('checkbox',name='Monday')).to_be_checked()
                expect(page.get_by_role('checkbox',name='Friday')).to_be_checked()
                expect(page.locator('#strategy-weekend')).not_to_be_checked()
                expect(page.locator('#strategy-reinvest')).to_be_checked()
                page.locator('#strategy-symbol').fill('NVDA')
                page.locator('#strategy-form button[type=submit]').click()
                expect(card).to_contain_text('NVDA')
                page.get_by_role('button',name='Edit',exact=True).click()
                options.locator('summary').click()
                expect(page.locator('#strategy-weekdays input:checked')).to_have_count(2)
                expect(page.locator('#strategy-weekend')).not_to_be_checked()
                expect(page.locator('#strategy-reinvest')).to_be_checked()
                page.locator('#strategy-close').click()
                page.once('dialog',lambda dialog:dialog.accept())
                page.get_by_role('button',name='Archive').click()
                expect(page.locator('.strategy-card')).to_have_count(0)
                expect(page.locator('#strategy-count')).to_have_text('0 / 10 Strategies')
                # Synthetic open lot and stop controls. Never forward a real control request.
                position={'conid':'100','quantity':'2','average_cost':'60','realized_pnl':'0','total_fees':'0'}
                row={'id':'mock','name':'Marked','type':'Overnight','exchange':'NASDAQ','symbol':'TEST',
                     'currency':'ZZZ','status':'HALTED','trading_mode':'PAPER','net_allocated_capital':'200',
                     'cash_balance':'80','position':position}
                control={'global_halt':True,'halt_reason':'reconciliation_mismatch','halted_at':1797855410.0}
                actions=[]
                def simulated_control(route):
                    actions.append(route.request.post_data_json)
                    route.fulfill(json={'control':control})
                def simulated_list(route):
                    route.fulfill(json={'strategies':[row],'mode':'PAPER','control':control,'execution_enabled':True})
                def simulated_mark(route):
                    current={'equity':'220','cash_balance':'80','net_allocated_capital':'200',
                             'mark_price':'70','as_of':str(time.time()),'position_market_value':'140',
                             'capital_return':'10','net_pnl':'20'}
                    route.fulfill(json={'verified_mark':True,'current':current,'position':position,'history':[]})
                page.route('**/api/strategy-control',simulated_control)
                page.route('**/api/strategies',simulated_list)
                page.route('**/api/strategies/mock/performance',simulated_mark)
                page.locator('[data-page="overview"]').click()
                page.locator('[data-page="strategies"]').click()
                expect(card).to_contain_text('Marked')
                expect(page.locator('#strategy-safety')).to_contain_text('Broker orders / executions could not be reconciled')
                expect(page.locator('#strategy-safety')).to_contain_text('First stopped')
                expect(page.locator('#strategy-combined-return')).to_have_text('N/A')
                expect(page.locator('#strategy-valuation-note')).to_be_visible()
                card.locator('.strategy-more summary').click()
                page.get_by_role('button',name='Performance').click()
                expect(card.locator('[data-capital-return]')).to_have_text('+10.00%')
                expect(page.locator('#strategy-combined-return')).to_have_text('+10.00%')
                expect(page.locator('#strategy-total-equity')).to_have_text('ZZZ 220.00')
                expect(page.locator('#strategy-valuation-note')).to_be_hidden()
                expect(page.get_by_role('button',name='Clear Global Stop')).to_have_count(0)
                enable=card.get_by_role('button',name='Enable',exact=True)
                page.once('dialog',lambda dialog:dialog.dismiss())
                enable.click()
                expect(card.locator('.strategy-state')).to_have_text('Halted')
                # A successful background poll must not erase a rejected action.
                with page.expect_response(lambda response:'/api/dashboard' in response.url and response.ok) as polled:
                    pass
                polled.value.finished()
                expect(card.locator('.strategy-state')).to_have_text('Halted')
                assert actions==[]
                # An asynchronous confirmation never blocks the dashboard event loop.
                # Hold the real mocked control POST longer than the polling budget.
                # A failed broker reconciliation must leave global stop active and
                # preserve the precise rejection instead of displaying a fake outage.
                page.evaluate("""()=>{const orig=window.fetch;window.__reconcileFetch=orig;
                    window.__dashReads=0;
                    window.fetch=(url,...args)=>{
                      if(String(url)==='/api/dashboard')window.__dashReads++;
                      if(String(url)==='/api/strategies/mock/lifecycle')return new Promise(resolve=>{
                        window.__resolveReconciliation=()=>resolve(new Response(JSON.stringify({
                          error:'Broker reconciliation rejected',code:'broker_rejected'
                        }),{status:409,headers:{'Content-Type':'application/json'}}));
                      });
                      return orig(url,...args);
                    };}""")
                page.once('dialog',lambda dialog:dialog.accept())
                enable.click()
                expect(page.locator('#strategy-status')).to_contain_text('Reconciling IBKR orders and positions')
                expect(page.locator('#connection')).to_have_text('正在核对')
                expect(enable).to_be_disabled()
                expect(page.locator('#strategy-add')).to_be_disabled()
                reads=page.evaluate('window.__dashReads')
                page.wait_for_timeout(4500)
                assert page.evaluate('window.__dashReads')==reads, 'Dashboard polling must not contend with the active reconciliation'
                expect(page.locator('#connection')).to_have_text('正在核对')
                page.evaluate('window.__resolveReconciliation()')
                expect(page.locator('#notice')).to_contain_text('Broker reconciliation rejected')
                expect(page.locator('#connection')).to_have_text('只读已连接')
                expect(enable).to_be_enabled()
                expect(page.locator('#strategy-safety')).to_contain_text('Global emergency stop is active')
                assert actions==[], 'No actual strategy-control HTTP write was permitted'
                page.evaluate('window.fetch=window.__reconcileFetch')
                # Successful reconciliation must also reload the authoritative
                # halted flag. The simulated route never reaches the broker.
                def simulated_resume(route):
                    actions.append(route.request.post_data_json)
                    control['global_halt']=False
                    row['status']='ENABLED'
                    route.fulfill(json={'control':control,'mode':'PAPER'})
                page.unroute('**/api/strategy-control',simulated_control)
                page.route('**/api/strategies/mock/lifecycle',simulated_resume)
                page.once('dialog',lambda dialog:dialog.accept())
                enable.click()
                expect(page.locator('#strategy-safety')).to_contain_text('PAPER strategy execution is armed')
                expect(page.locator('#connection')).to_have_text('只读已连接')
                expect(page.get_by_role('button',name='Stop All Strategies')).to_be_visible()
                expect(card.locator('.strategy-state')).to_have_text('Enabled')
                assert actions==[{'action':'START'}]
                def simulated_stop(route):
                    actions.append(route.request.post_data_json)
                    control['global_halt']=True
                    row['status']='HALTED'
                    route.fulfill(json={'control':control,'mode':'PAPER'})
                page.route('**/api/strategy-control',simulated_stop)
                page.once('dialog',lambda dialog:dialog.accept())
                page.get_by_role('button',name='Stop All Strategies').click()
                expect(card.locator('.strategy-state')).to_have_text('Halted')
                expect(card.get_by_role('button',name='Enable',exact=True)).to_be_visible()
                assert actions==[{'action':'START'},{'halted':True}]
                # Real CAP warning is longer than a manual-stop notice. It
                # must not enlarge the mobile viewport or cover bottom tabs.
                control['halt_reason']='leverage_limit'
                control['alert']='Strategy order would exceed available cash / allocated capital; all strategies terminated. No margin or leverage is permitted.'
                page.reload(wait_until='domcontentloaded')
                nav=page.locator('[data-page="strategies"]')
                expect(nav).to_have_attribute('aria-current','page')
                expect(page.locator('[data-view="strategies"]')).to_be_visible()
                expect(page.locator('#strategy-safety')).to_contain_text('No margin or leverage')
                expect(card.locator('.strategy-state')).to_have_text('Halted')
                assert page.evaluate('document.documentElement.scrollWidth<=document.documentElement.clientWidth'), 'CAP warning overflowed mobile viewport'
                page.locator('[data-page="overview"]').click()
                nav.click()
                expect(card.locator('.strategy-state')).to_have_text('Halted')
                page.unroute('**/api/strategy-control',simulated_stop)
                page.unroute('**/api/strategies/mock/lifecycle',simulated_resume)
                page.unroute('**/api/strategies/mock/performance',simulated_mark)
                page.unroute('**/api/strategies',simulated_list)
                page.locator('[data-page="overview"]').click()
                expect(page.locator('[data-view="overview"]')).to_be_visible()
                expect(page.locator('[data-range="ALL"]')).to_have_text('Since Inception')
                expect(page.locator('#performance-title')).to_have_text('Investment P&L — Available History')
                expect(page.locator('#profit-detail')).to_contain_text('Lifetime net deposits unverified')
                expect(page.locator('#profit')).to_have_text('NZ$ 1,000.00')
                page.locator('#benchmark').select_option('sp500');expect(page.locator('#benchmark-path')).to_have_attribute('d',__import__('re').compile('M'))
                page.locator('#chart').scroll_into_view_if_needed();box=page.locator('#chart').bounding_box();page.touchscreen.tap(box['x']+box['width']*.8,box['y']+80)
                expect(page.locator('#chart-tooltip')).to_contain_text('2026-03-01')
                page.locator('[data-range="30"]').click();expect(page.locator('#profit')).to_have_text('NZ$ 500.00')
                page.locator('[data-range="ALL"]').click()
                # Regression: a full withdrawal after an index loss must not
                # permanently cut off any benchmark, even after years without capital.
                dates=['2023-01-03','2023-01-04','2023-01-05','2023-01-06','2024-06-03','2025-01-02','2025-01-03']
                ids=['sp500','nasdaq100','dax','csi300','hsi','nikkei225','kospi','asx200','nzx50']
                recovery=history_fixture()
                recovery.update(inception=True,confirmed_through=dates[-1],portfolio=[
                    dict(date=d,value=str(v),deposits=str(c)) for d,v,c in zip(dates,[0,1000,1000,0,0,2000,2400],[0,1000,1000,0,0,2000,2000])],benchmarks=[
                    dict(id=key,source='SYNTHETIC TEST ONLY',method='TOTAL_RETURN_NZD',points=[
                        dict(date=d,value=str(v)) for d,v in zip(dates,[100,100,90,90,300,200,220])]) for key in ids])
                history.write_text(json.dumps(recovery))
                page.set_viewport_size({'width':402,'height':874})
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                expect(page.locator('#profit-return')).to_have_text('+20.00%')
                for key in ids:
                    page.locator('#benchmark').select_option(key)
                    expect(page.locator('#matched-portfolio-return')).to_have_text('+20.00%')
                    expect(page.locator('#benchmark-return')).to_have_text('+120.00%')
                    expect(page.locator('#benchmark-summary-period')).to_contain_text('2023-01-04 — 2025-01-03')
                    expect(page.locator('#benchmark-summary-period')).to_contain_text('NZD time-weighted return (TWR)')
                    path=page.locator('#benchmark-path').get_attribute('d')
                    assert path.count('M')==2 and 'L880.00,' in path,path
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                page.locator('#chart').scroll_into_view_if_needed();box=page.locator('#chart').bounding_box()
                page.touchscreen.tap(box['x']+box['width']*.60,box['y']+80)
                expect(page.locator('#chart-tooltip')).to_have_text('2024-06-03 · Portfolio —')
                recovery['portfolio']=[
                    dict(date=d,value=str(v),deposits=str(c)) for d,v,c in zip(
                        dates,[0,1000,1000,5,5,2005,2406],[0,1000,1000,5,5,2005,2005])]
                history.write_text(json.dumps(recovery))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                for key in ids:
                    page.locator('#benchmark').select_option(key)
                    expect(page.locator('#matched-portfolio-return')).to_have_text('+20.00%')
                    expect(page.locator('#benchmark-return')).to_have_text('+120.00%')
                    expect(page.locator('#portfolio-label')).to_have_text('Portfolio · TWR')
                    path=page.locator('#benchmark-path').get_attribute('d')
                    assert path.count('M')==1 and 'L880.00,' in path,path
                history.write_text(json.dumps(history_fixture()))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                expect(page.locator('#profit')).to_have_text('NZ$ 1,000.00')
                page.locator('#benchmark').select_option('sp500')
                # Distinguish contributed-capital return from the broker's
                # official statement TWR even when the two disagree.
                reported=history_fixture()
                reported['twr_intervals']=[dict(start='2026-01-01',date='2026-03-01',percent='11.25')]
                history.write_text(json.dumps(reported))
                with page.expect_response(lambda resp:resp.url.endswith('/api/history') and resp.status==200):
                    page.locator('#refresh').click()
                expect(page.locator('#profit')).to_have_text('NZ$ 1,000.00')
                expect(page.locator('#profit-return')).to_have_text('+8.33%')
                expect(page.locator('#profit-summary')).to_contain_text('Capital return')
                expect(page.locator('#matched-portfolio-return')).to_have_text('+11.25%')
                expect(page.locator('#benchmark-summary-period')).to_contain_text('IBKR confirmed TWR')
                expect(page.locator('#order-form')).to_have_count(0)
                expect(page.locator('#submit-order')).to_have_count(0)
                expect(page.locator('#holdings')).to_contain_text('TEST')
                saved_cash=broker.cash
                try:
                    broker.cash={}
                    page.locator('#refresh').click()
                    expect(page.locator('#cash')).to_have_text('Cash unavailable')
                    expect(page.locator('#nav')).to_have_text('4,000.00')
                    expect(page.locator('#connection')).to_have_text('只读已连接')
                finally:
                    broker.cash=saved_cash
                # Authenticated forged requests must not revive removed write APIs.
                statuses=page.evaluate("""async()=>{const s=await(await fetch('/api/session')).json();return await Promise.all(['submit','cancel','halt','preview','warning','reconcile'].map(x=>fetch('/api/'+x,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':s.csrf},body:'{}'}).then(r=>r.status)));}""")
                assert statuses==[405]*6,statuses
                assert broker.submit_calls==0
                context.set_offline(True);expect(page.locator('#connection')).to_have_text('未连接')
                context.set_offline(False);page.locator('#refresh').click();expect(page.locator('#connection')).to_contain_text('已连接')
                page.locator('.connection-tools > summary').click();page.locator('#logout').click();expect(page.locator('#login-card')).to_be_visible()
                expect(page.locator('#nav')).to_have_text('—');expect(page.locator('#profit')).to_have_text('—')
                expect(page.locator('#gateway-open')).to_be_hidden();expect(page.locator('#gateway-frame')).to_have_attribute('src','about:blank')
                assert page.evaluate("Object.keys(localStorage).every(k=>k==='rad-trader-ui-v1')")
                cached=page.evaluate("JSON.parse(localStorage.getItem('rad-trader-ui-v1'))")
                assert cached["benchmark"]=="sp500" and cached["range"]=="ALL"
                assert cached["privacy"]=="show"
                assert set(cached)<= {"range","benchmark","page","calendarDate","calendarSelected","calendarView","calendarMetric","rankingPeriod","rankingMode","privacy"}
                assert not errors,errors
                # Empty data must remain empty, including benchmark choices.
                app.history_path=None;broker.offline=True
                page.locator('#password').fill('test-pass');page.get_by_role('button',name='进入终端').click()
                expect(page.locator('#workspace')).to_be_visible();expect(page.locator('#connection')).to_have_text('未连接')
                expect(page.locator('#gateway-help')).to_be_visible()
                page.locator('#gateway-connect').click();expect(page.locator('#gateway-dialog')).to_be_visible()
                expect(page.locator('#ibkr-username')).to_be_visible()
                expect(page.locator('#gateway-frame')).to_be_hidden()
                with page.expect_request(app.origin+'/api/dashboard'), page.expect_response(app.origin+'/api/history') as refreshed:
                    page.locator('#gateway-finish').click()
                refreshed.value.finished()
                expect(page.locator('#gateway-help')).to_be_visible();expect(page.locator('#connection')).to_have_text('未连接')
                page.locator('[data-page="overview"]').click();expect(page.locator('#chart-empty')).to_be_visible();expect(page.locator('#profit')).to_have_text('—')
                page.locator('#gateway-open').click();expect(page.locator('#gateway-dialog')).to_be_visible()
                expect(page.locator('#ibkr-username')).to_be_enabled()
                page.locator('#ibkr-username').fill('synthetic-unsent-user');page.locator('#ibkr-password').fill('synthetic-unsent-password')
                with app.auth_lock:app.sessions.clear()
                # Continuous login polling detects revoked session without a click.
                expect(page.locator('#login-card')).to_be_visible(timeout=15000)
                expect(page.locator('#gateway-dialog')).to_be_hidden();expect(page.locator('#gateway-open')).to_be_hidden()
                expect(page.locator('#gateway-frame')).to_have_attribute('src','about:blank')
                expect(page.locator('#ibkr-username')).to_have_value('');expect(page.locator('#ibkr-password')).to_have_value('')
                assert not errors,errors
                app.history_path=str(history);broker.offline=False
                # The retired production build never exposes a Strategies tab,
                # even if the owner previously saved it as the selected page.
                legacy_store=app.strategy_store
                app.strategy_store=None
                try:
                    page.evaluate("localStorage.setItem('rad-trader-ui-v1',JSON.stringify({page:'strategies'}))")
                    page.reload()
                    expect(page.locator('[data-page="strategies"]')).to_have_count(0)
                    page.locator('#password').fill('test-pass')
                    page.get_by_role('button',name='进入终端').click()
                    expect(page.locator('[data-view="overview"]')).to_be_visible()
                    expect(page.locator('[data-view="strategies"]')).to_be_hidden()
                    expect(page.locator('#nav')).not_to_have_text('—')
                    assert context.request.get(app.origin+'/api/strategies').status==409
                    assert broker.submit_calls==0
                    assert not errors,errors
                finally:
                    app.strategy_store=legacy_store
                context.close();browser.close();print(f'{browser_name}: readonly HTTP, forged-write denial, chart touch, embedded Gateway, mobile sizing, expiry, offline, logout, empty state PASS')
        finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':run()

