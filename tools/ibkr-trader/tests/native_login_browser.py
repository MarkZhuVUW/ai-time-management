"""Native broker form over real HTTP; synthetic bridge and broker data only."""
import json
import os
from pathlib import Path
import tempfile
import threading
from http.server import ThreadingHTTPServer
from playwright.sync_api import sync_playwright, expect
from rad.server import App, handler
from rad.engine import Engine
from rad.journal import Journal
from rad.gateway_login import response
from fakes import FakeBroker


class SyntheticLogin:
    def __init__(self):self.state='login_ready';self.calls=[]
    def status(self):return response(self.state)
    def login(self,body):
        self.calls.append(dict(body));self.state='awaiting_confirmation'
        return response(self.state)


def run():
    with tempfile.TemporaryDirectory() as folder,sync_playwright() as p:
        broker=FakeBroker();engine=Engine(broker,Journal(Path(folder)/'state'),{})
        bridge=SyntheticLogin();app=App(engine,'test-pass','http://127.0.0.1',gateway_login=bridge)
        server=ThreadingHTTPServer(('127.0.0.1',0),handler(app));app.origin=f'http://127.0.0.1:{server.server_port}'
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for name in os.environ.get('RAD_TEST_BROWSERS','chromium,webkit').split(','):
                broker.offline=True;bridge.state='login_ready';bridge.calls.clear()
                browser=getattr(p,name).launch(headless=True)
                context=browser.new_context(viewport={'width':402,'height':874},is_mobile=True,has_touch=True)
                page=context.new_page();errors=[];requests=[]
                page.on('pageerror',lambda error:errors.append(str(error)))
                page.on('request',lambda request:requests.append(request))
                page.goto(app.origin);page.locator('#password').fill('test-pass');page.locator('#entry-button').click()
                expect(page.locator('#gateway-open')).to_be_visible()
                # When status is unavailable, permit typing without sending credentials.
                bridge.state='window_starting'
                page.locator('#gateway-open').click()
                expect(page.locator('#ibkr-username')).to_be_enabled()
                expect(page.locator('#ibkr-username')).to_have_attribute('autocomplete','username')
                expect(page.locator('#ibkr-username')).to_have_attribute('name','username')
                expect(page.locator('#ibkr-password')).to_have_attribute('autocomplete','current-password')
                expect(page.locator('#ibkr-password')).to_have_attribute('name','password')
                expect(page.locator('#ibkr-login-form')).to_have_attribute('method','post')
                expect(page.locator('#ibkr-password')).to_be_enabled()
                expect(page.locator('#ibkr-connect')).to_be_disabled()
                page.locator('#ibkr-username').fill('draft-user')
                page.locator('#ibkr-password').fill('draft-password')
                expect(page.locator('#ibkr-login-status')).to_contain_text('正在连接',timeout=15000)
                expect(page.locator('#ibkr-recheck')).to_have_count(0)
                expect(page.locator('#ibkr-error-detail')).to_have_count(0)
                expect(page.locator('#ibkr-log-refresh')).to_have_count(0)
                assert not bridge.calls
                bridge.state='unsupported_layout'
                expect(page.locator('#ibkr-login-status')).to_contain_text('官方登录窗口暂不兼容')
                expect(page.locator('#ibkr-login-spinner')).to_be_hidden()
                bridge.state='unavailable'
                expect(page.locator('#ibkr-login-status')).to_contain_text('登录服务暂不可用')
                expect(page.locator('#ibkr-connect')).to_be_disabled()
                bridge.state='login_ready'
                # Readiness is polled automatically; no manual button.

                expect(page.locator('#ibkr-connect')).to_be_enabled(timeout=15000)
                expect(page.locator('#ibkr-username')).to_have_value('draft-user')
                expect(page.locator('#ibkr-password')).to_have_value('draft-password')
                for width,height in [(320,740),(402,874),(874,402),(1440,900)]:
                    page.set_viewport_size({'width':width,'height':height})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    assert page.locator('#gateway-auth').evaluate('e=>e.scrollWidth<=e.clientWidth')
                page.set_viewport_size({'width':402,'height':874})
                expect(page.locator('#gateway-frame')).to_be_hidden()
                assert not any('/gateway/' in request.url for request in requests)
                user='synthetic-user';password=' Bookkeeper1122!$\\"汉😀 '
                page.locator('#ibkr-username').fill(user);page.locator('#ibkr-password').fill(password)
                assert bridge.calls==[]
                page.locator('#ibkr-connect').click()
                expect(page.locator('#ibkr-login-status')).to_contain_text('IBKR Mobile')
                expect(page.locator('#ibkr-username')).to_have_value('');expect(page.locator('#ibkr-password')).to_have_value('')
                expect(page.locator('#ibkr-connect')).to_be_disabled()
                assert len(bridge.calls)==1 and bridge.calls[0]['username']==user and bridge.calls[0]['password']==password
                assert len(bridge.calls[0]['attempt_id'])==36
                assert not any('/gateway/' in request.url for request in requests)
                expect(page.locator('#connection')).to_have_text('未连接')
                # Simulate the owner approving the phone factor; only actual
                # account snapshot success can close the modal/mark connected.
                # The official Swing window can disappear before the API is
                # available. A background/foreground cycle or page reload
                # must not require another credential submission.
                bridge.state='window_starting'
                expect(page.locator('#ibkr-login-spinner')).to_be_visible()
                before=len([r for r in requests if r.url.endswith('/api/gateway-login/status')])
                page.wait_for_timeout(2500)
                assert len([r for r in requests if r.url.endswith('/api/gateway-login/status')])>before
                expect(page.locator('#ibkr-login-status')).to_contain_text('IBKR Mobile')
                assert len(bridge.calls)==1
                # Phone approval alone must trigger the transition.
                broker.offline=False
                expect(page.locator('#gateway-dialog')).to_be_hidden(timeout=15000)
                expect(page.locator('#nav')).to_have_text('4,000.00')
                expect(page.locator('#connection')).to_have_text('只读已连接')
                assert len(bridge.calls)==1 and broker.submit_calls==0
                assert page.evaluate('localStorage.length===0&&sessionStorage.length===0')
                bridge.state='login_ready';broker.offline=True
                page.locator('#gateway-open').click();expect(page.locator('#ibkr-connect')).to_be_enabled()
                # A network failure must not automatically replay credentials.
                page.route('**/api/gateway-login',lambda route:route.abort('failed'))
                page.locator('#ibkr-username').fill('synthetic-user');page.locator('#ibkr-password').fill('synthetic-only')
                page.locator('#ibkr-connect').click()
                expect(page.locator('#ibkr-login-status')).to_contain_text('不会自动重发')
                page.wait_for_timeout(4000)
                expect(page.locator('#ibkr-login-status')).to_contain_text('不会自动重发')
                expect(page.locator('#ibkr-connect')).to_be_disabled();assert len(bridge.calls)==1
                expect(page.locator('#ibkr-password')).to_have_value('')
                assert not errors,errors
                context.close()
                # Paper may authenticate without a phone prompt. The UI
                # must not imply IB Key was sent, and SDK readiness still
                # completes the login without a second credential submit.
                broker.offline=True;bridge.state='login_ready';bridge.calls.clear()
                paper_context=browser.new_context(viewport={'width':402,'height':874},is_mobile=True,has_touch=True)
                paper_page=paper_context.new_page()
                paper_page.on('pageerror',lambda error:errors.append(str(error)))
                paper_page.goto(app.origin)
                paper_page.locator('#password').fill('test-pass')
                paper_page.locator('#entry-button').click()
                expect(paper_page.locator('#gateway-open')).to_be_visible()
                paper_page.locator('#gateway-open').click()
                expect(paper_page.locator('#ibkr-connect')).to_be_enabled()
                paper_page.locator('.paper-toggle').click()
                paper_page.locator('#ibkr-username').fill('synthetic-paper')
                paper_page.locator('#ibkr-password').fill('synthetic-only')
                paper_page.locator('#ibkr-connect').click()
                expect(paper_page.locator('#ibkr-step')).to_have_text('等待 Paper 连接')
                expect(paper_page.locator('#ibkr-intro')).to_contain_text('模拟盘可能无需手机验证')
                assert len(bridge.calls)==1 and bridge.calls[0]['paper'] is True
                broker.offline=False
                expect(paper_page.locator('#gateway-dialog')).to_be_hidden(timeout=15000)
                assert len(bridge.calls)==1 and not errors,errors
                paper_context.close();browser.close()
                print(f'{name}: native form, no iframe needed, exact one credential transfer, phone wait, real snapshot gate, no replay/storage, mobile layout PASS')
        finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':run()
