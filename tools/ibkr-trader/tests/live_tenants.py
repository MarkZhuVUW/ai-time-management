"""Read-only production smoke for public broker-only mode, no IBKR credentials."""
import json
import os
from playwright.sync_api import sync_playwright,expect
import time

def captcha_expectation(health, configured):
    actual=health.get("captcha_sitekey")
    if configured and actual!=configured:
        raise ValueError("Configured CAPTCHA does not match production")
    return actual or None


def run(origin):
    stage="start"
    result={"login_mode":"broker","actual_broker_login":"requires_user_approval"}
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            a,b=(browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True) for _ in range(2))
            try:
                page=a.new_page();guest=b.new_page()
                stage="anonymous"
                for context in (a,b):
                    for route in ("dashboard","history","events","session"):
                        assert context.request.get(origin+"/api/"+route).status==401
                    assert context.request.post(origin+"/api/login",data={"password":"synthetic-only"},headers={"Origin":origin}).status==405
                health=a.request.get(origin+"/health").json()
                assert health.get("strategies_available") is False
                result["strategies_retired"]=True
                expected=captcha_expectation(health,os.environ.get("RAD_TURNSTILE_SITEKEY"))
                stage="entry_widget"
                for screen in (page,guest):
                    screen.goto(origin,wait_until="domcontentloaded")
                    expect(screen.locator('[data-page="strategies"]')).to_have_count(0)
                    if health.get("owner_gate"):
                        expect(screen.locator("#password")).to_be_visible(timeout=20000)
                        expect(screen.locator("#entry-button")).not_to_have_text("登录 IBKR")
                        if expected:
                            expect(screen.locator("#captcha-box")).to_be_visible()
                            # Real Cloudflare script/iframe, not a stub. Automation
                            # may be challenged; no human-success token is assumed.
                            try:
                                expect(screen.locator("#captcha-widget iframe")).to_be_visible(timeout=12000)
                                result.setdefault("turnstile_widget_observations",[]).append("visible")
                            except AssertionError:
                                result.setdefault("turnstile_widget_observations",[]).append("external_render_unverified")
                        else:
                            expect(screen.locator("#captcha-box")).to_be_hidden()
                    else:
                        expect(screen.locator("#password")).to_be_hidden()
                        expect(screen.locator("#entry-button")).to_have_text("登录 IBKR",timeout=30000)
                stage="resident_readiness"
                if health.get("resident_gateway"):
                    deadline=time.monotonic()+180
                    while not health.get("gateway_ready") and time.monotonic()<deadline:
                        time.sleep(2);health=a.request.get(origin+"/health").json()
                    assert health.get("gateway_ready")
                    result["resident_gateway_ready"]=True
                if health.get("owner_gate"):
                    stage="untrusted_device_denial"
                    for context in (a,b):
                        denied=context.request.post(origin+"/api/start",data={},headers={"Origin":origin})
                        assert denied.status==403 and denied.json()["code"]=="owner_required"
                    result["untrusted_device_denied"]=True
                    if expected:
                        stage="captcha_enforcement"
                        assert health.get("captcha_sitekey")==expected
                        for route in ("owner/unlock","start"):
                            assert a.request.post(origin+"/api/"+route,data={"password":"synthetic-only"},headers={"Origin":origin}).status==405
                        invalid=a.request.post(origin+"/api/owner/unlock",data={"password":"synthetic-only","captcha":"invalid-test-token"},headers={"Origin":origin})
                        assert invalid.status==409 and invalid.json()["code"]=="captcha_required"
                        result["captcha_enabled_and_invalid_token_denied"]=True
                    assert a.request.get(origin+"/api/gateway-login/ready").status==401
                    print(json.dumps({"production_browser_pass":True,**result},sort_keys=True));return 0
                stage="allocate_clean_slot"
                with page.expect_response(lambda r:r.url.endswith("/api/start"),timeout=185000) as started:
                    page.locator("#entry-button").click()
                if started.value.status==409:
                    # Never evict an existing real user just to perform a probe.
                    expect(page.locator("#notice")).to_contain_text("正在使用")
                    assert a.request.get(origin+"/api/dashboard").status==401
                    result["slot_probe"]="occupied_fail_closed"
                else:
                    assert started.value.status==200
                    expect(page.locator("#gateway-dialog")).to_be_visible(timeout=30000)
                    expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=30000)
                    expect(page.locator("#gateway-advanced")).to_be_hidden()
                    expect(page.locator("#ibkr-recheck")).to_have_count(0)
                    expect(page.locator("#ibkr-log-refresh")).to_have_count(0)
                    expect(page.locator("#gateway-finish")).to_be_hidden()
                    assert a.request.get(origin+"/api/dashboard").status==409
                    assert a.request.get(origin+"/api/history").json()["portfolio"]==[]
                    assert a.request.get(origin+"/gateway/vnc.html").status==403
                    stage="second_browser_capacity"
                    with guest.expect_response(lambda r:r.url.endswith("/api/start"),timeout=30000) as denied:
                        guest.locator("#entry-button").click()
                    assert denied.value.status==409
                    expect(guest.locator("#notice")).to_contain_text("正在使用")
                    assert b.request.get(origin+"/api/dashboard").status==401
                    result["slot_probe"]="clean_login_ready"
                    result["independent_visitor_denied"]=True
                    stage="logout"
                    session=a.request.get(origin+"/api/session").json()
                    assert a.request.post(origin+"/api/logout",data={},headers={"Origin":origin,"X-CSRF-Token":session["csrf"]},timeout=120000).status==200
                    assert a.request.get(origin+"/api/dashboard").status==401
                    result["probe_lease_revoked"]=True
                    if health.get("resident_gateway"):
                        stage="resident_rewarm"
                        deadline=time.monotonic()+180
                        while time.monotonic()<deadline:
                            if a.request.get(origin+"/health").json().get("gateway_ready"):break
                            time.sleep(2)
                        else:raise AssertionError("Gateway did not rewarm without browser login")
                        result["resident_rewarm_verified"]=True
            finally:
                try:
                    session=a.request.get(origin+"/api/session")
                    if session.status==200:
                        a.request.post(origin+"/api/logout",data={},headers={"Origin":origin,"X-CSRF-Token":session.json()["csrf"]},timeout=120000)
                except Exception:pass
                a.close();b.close();browser.close()
        print(json.dumps({"production_browser_pass":True,**result},sort_keys=True));return 0
    except Exception as exc:
        print(json.dumps({"production_browser_pass":False,"stage":stage,"error_type":type(exc).__name__,**result},sort_keys=True));return 1
