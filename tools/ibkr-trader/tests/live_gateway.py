"""Post-setup smoke: existing website credential, real iframe/WSS, no broker input.

No screenshots, tracing, cookies, DOM dumps, account data or credential-bearing
Playwright errors are emitted. The existing Secret stays in this setup runner.
"""
import ipaddress
import json
import os
from playwright.sync_api import sync_playwright, expect


def main():
    stage = "configuration"
    try:
        host = str(ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"]))
        if not ipaddress.ip_address(host).is_global:
            raise ValueError()
        password = os.environ["RAD_VIEW_PASSWORD"]
        if not password or any(c in password for c in "\r\n\0"):
            raise ValueError()
        origin = "https://rad-trader." + host.replace(".", "-") + ".sslip.io"
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
            try:
                page = context.new_page()
                stage = "website_login"
                page.goto(origin,wait_until="domcontentloaded")
                page.locator("#password").fill(password)
                page.locator("#login-form button").click()
                expect(page.locator("#gateway-open")).to_be_visible(timeout=30000)
                stage = "native_broker_form_and_helper"
                page.locator("#gateway-open").click()
                expect(page.locator("#ibkr-username")).to_be_visible()
                expect(page.locator("#ibkr-password")).to_be_visible()
                expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=30000)
                expect(page.locator("#gateway-frame")).to_be_hidden()
                stage = "optional_diagnostic_iframe_and_websocket"
                page.locator("#gateway-advanced summary").click()
                frame = page.frame_locator("#gateway-frame")
                expect(frame.locator("#gateway-state")).to_have_text("官方窗口已连接",timeout=30000)
                expect(frame.locator("#native-text")).to_be_visible()
                expect(frame.locator("#native-text")).to_be_enabled()
                expect(frame.locator("#desktop canvas")).to_be_visible()
                stage = "phone_layout"
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert frame.locator("body").evaluate("e => e.scrollWidth <= e.clientWidth")
                page.locator("#gateway-finish").click()
                expect(page.locator("#gateway-frame")).to_have_attribute("src","about:blank")
                stage = "website_logout"
            finally:
                # Revoke only this isolated probe's website session. Never touch
                # the actual broker login/window or another visitor's cookie.
                response = context.request.get(origin + "/api/session")
                session = response.json()
                if response.status == 200 and isinstance(session.get("csrf"),str):
                    response = context.request.post(origin + "/api/logout",data={},
                        headers={"Origin":origin,"X-CSRF-Token":session["csrf"]})
                    if response.status != 200:raise RuntimeError()
                elif response.status != 401:
                    raise RuntimeError()
                context.close()
                browser.close()
        print(json.dumps({"live_gateway_iframe_connected":True,"native_phone_input_visible":True,
                          "native_broker_form_visible":True,"native_broker_fields_ready":True,"no_iframe_required_for_login":True,
                          "phone_layout_verified":True,"broker_keys_sent":False,"probe_website_session_revoked":True}))
        return 0
    except Exception:
        # Even an unsuccessful locator fill must not print its Playwright call
        # log: that can contain the existing website password.
        print(json.dumps({"live_gateway_smoke_failed":True,"stage":stage}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

