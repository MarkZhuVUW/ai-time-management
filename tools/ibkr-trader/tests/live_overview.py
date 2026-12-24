"""Production Playwright acceptance. Read-only; never output credentials or account values."""
import ipaddress
import json
import os
import re
import socket
from urllib.request import urlopen
from playwright.sync_api import sync_playwright,expect

def acceptance_origin(address, private_route, resolve=socket.getaddrinfo):
    host = ipaddress.IPv4Address(address)
    if not host.is_global:
        raise ValueError("Unexpected TLS hostname")
    name = "rad-trader." + str(host).replace(".", "-") + ".sslip.io"
    if private_route:
        # Only accept the existing private HTTPS route, including dual-stack DNS.
        addresses = {row[4][0] for row in resolve(name, 443, type=socket.SOCK_STREAM)}
        expected = "127.0.0.1" if private_route in ("maintenance","relay") else "10.250.251.1"
        if addresses != {expected}:
            raise ValueError("Private HTTPS route is not ready")
    return "https://" + name


def main():
    stage="configuration"
    summary={}
    try:
        route=os.environ.get("RAD_CHECK_PRIVATE_ROUTE","false")
        if route not in ("true", "false", "maintenance", "relay"):raise ValueError()
        stage="private_https_route" if route!="false" else "https_route"
        origin=acceptance_origin(os.environ["RAD_OCI_PUBLIC_HOST"], route if route!="false" else False)
        stage="https_health"
        with urlopen(origin+"/health",timeout=15) as response:
            expected_release=os.environ.get("RAD_EXPECTED_RELEASE")
            if expected_release:
                if not re.fullmatch(r"[a-f0-9]{40}",expected_release) or response.headers.get("X-Rad-Release")!=expected_release:
                    raise ValueError("Production release does not match tested revision")
                summary["release_verified"]=True
            health=json.load(response)
            assert health.get("strategies_available") is False
            summary["strategies_retired"]=True
            mode=health.get("login_mode")
        if mode=="broker":
            from live_tenants import run
            return run(origin)
        if route=="relay":
            raise ValueError("Restricted CI only supports anonymous broker-only acceptance")
        password=os.environ["RAD_VIEW_PASSWORD"]
        if not password:raise ValueError()
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            context=browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
            guest=browser.new_context()
            page=context.new_page()
            errors=[]
            page.on("pageerror",lambda exc:errors.append(True))
            try:
                stage="unauthenticated_denial"
                for route in ("dashboard","history","events","session"):
                    assert guest.request.get(origin+"/api/"+route).status==401
                summary["unauthenticated_denial"]=True
                stage="website_login"
                page.goto(origin,wait_until="domcontentloaded")
                page.locator("#password").fill(password)
                page.locator("#entry-button").click()
                expect(page.locator("#workspace")).to_be_visible(timeout=30000)
                expect(page.locator('[data-page="strategies"]')).to_have_count(0)
                stage="real_account"
                expect(page.locator("#connection")).to_have_text(re.compile(r"^(只读已连接|已连接 · 交易未启用|已连接 · 权限待核实|交易 API 已核实)$"),timeout=75000)
                snapshot=context.request.get(origin+"/api/dashboard")
                assert snapshot.status==200
                data=snapshot.json()
                assert data.get("authenticated") is True and data.get("read_only") is True
                assert data.get("nav_nzd") is not None
                expect(page.locator("#nav")).not_to_have_text("—")
                summary["real_account"]=True
                summary["holding_count"]=len(data.get("holdings",[]))
                summary["cash_currency_count"]=len(data.get("cash",{}))
                summary["live_quote_count"]=data.get("live_mark_count",0)
                stage="automatic_refresh"
                with page.expect_response(lambda r:r.url.endswith("/api/dashboard") and r.status==200,timeout=30000):
                    pass
                summary["automatic_refresh"]=True
                stage="history_http"
                history_response=context.request.get(origin+"/api/history",timeout=30000)
                summary["history_http"]=history_response.status
                assert history_response.status==200
                history=history_response.json()
                stage="flex_form"
                expect(page.locator("#flex-form")).to_be_hidden()
                page.locator(".connection-tools > summary").click()
                expect(page.locator("#flex-form")).to_be_visible(timeout=30000)
                expect(page.locator("#flex-token")).to_have_attribute("type","password")
                expect(page.locator("#flex-token")).to_have_value("")
                expect(page.locator("#flex-query")).to_be_editable()
                expect(page.locator("#flex-form button[type=submit]")).to_be_enabled()
                summary["flex_form_verified"]=True
                # Check actual authorized data first, before unrelated index feeds.
                stage="flex_actual_status"
                sync_status=history.get("flex_sync",{}).get("status","not_configured")
                labels={"not_configured":"尚未配置自动同步","configured":"等待首次同步","syncing":"正在同步","ready":"自动同步正常","failed":"同步失败"}
                assert sync_status in labels
                if sync_status in {"configured","syncing"}:
                    # The server schedules report generation; the page polls status.
                    expect(page.locator("#flex-status")).to_contain_text(re.compile("自动同步正常|同步失败"),timeout=180000)
                    history_response=context.request.get(origin+"/api/history",timeout=30000)
                    assert history_response.status==200
                    history=history_response.json()
                    sync_status=history.get("flex_sync",{}).get("status","not_configured")
                    assert sync_status in labels
                summary["flex_status"]=sync_status
                summary["history_points"]=len(history.get("portfolio",[]))
                expect(page.locator("#flex-status")).to_contain_text(labels[sync_status],timeout=30000)
                if sync_status=="ready":
                    stage="flex_verified_data"
                    assert summary["history_points"]>=2 and history.get("confirmed_through")
                    assert all("deposits" in point and "value" in point for point in history["portfolio"])
                    expect(page.locator("#profit")).not_to_have_text("—",timeout=30000)
                    expect(page.locator("#portfolio-path")).to_have_attribute("d",re.compile("^M.*L"))
                    summary["history_acceptance"]="verified"
                elif sync_status=="not_configured":
                    summary["history_acceptance"]="blocked_by_missing_flex_authorization"
                elif sync_status=="failed":
                    summary["history_acceptance"]="failed"
                    code=history.get("flex_sync",{}).get("error_code","")
                    summary["flex_error_code"]=code if isinstance(code,str) and re.fullmatch(r"(?:flex_[0-9]{4}|flex_report_pending|flex_invalid_response|invalid_xml|report_validation|network_or_storage)",code) else "unknown"
                else:
                    summary["history_acceptance"]="pending"
                # Use native locators instead of wait_for_function, which can
                # require eval disallowed by the strict production CSP.
                stage="index_options_ready"
                enabled=page.locator("#benchmark option[value]:not([value='']):not(:disabled)").first
                expect(enabled).to_be_attached(timeout=120000)
                stage="history_api_after_fetch"
                history_response=context.request.get(origin+"/api/history",timeout=30000)
                assert history_response.status==200
                history=history_response.json()
                series=history.get("benchmarks",[])
                summary["index_count"]=len(series)
                assert series
                stage="index_select"
                key=enabled.get_attribute("value")
                assert key in {"sp500","nasdaq100","dax","csi300","hsi","nikkei225","kospi","asx200","nzx50"}
                page.locator("#benchmark").select_option(key)
                expect(page.locator("#benchmark")).to_have_value(key)
                stage="index_chart"
                if len(history.get("portfolio",[]))<2:
                    expect(page.locator("#benchmark-path")).to_have_attribute("d",re.compile("^M.*L"),timeout=15000)
                    expect(page.locator("#chart-empty")).to_be_hidden()
                    expect(page.locator("#profit")).to_have_text("—")
                else:
                    expect(page.locator("#portfolio-path")).to_have_attribute("d",re.compile("^M"))
                summary["index_chart_verified"]=True
                if summary["history_acceptance"]=="failed":
                    stage="flex_report_failed"
                    raise AssertionError("configured Flex report failed")
                stage="mobile_layout"
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert page.evaluate("localStorage.length===0&&sessionStorage.length===0")
                assert not errors
                summary["mobile_layout"]=True
                stage="logout"
                session=context.request.get(origin+"/api/session").json()
                response=context.request.post(origin+"/api/logout",data={},headers={"Origin":origin,"X-CSRF-Token":session["csrf"]})
                assert response.status==200
                assert context.request.get(origin+"/api/dashboard").status==401
                summary["probe_session_revoked"]=True
            finally:
                # Revoke probe session even on an assertion failure.
                try:
                    session=context.request.get(origin+"/api/session")
                    if session.status==200:
                        context.request.post(origin+"/api/logout",data={},headers={"Origin":origin,"X-CSRF-Token":session.json()["csrf"]})
                except Exception:pass
                guest.close();context.close();browser.close()
        print(json.dumps({"production_browser_pass":True,**summary},sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"production_browser_pass":False,"stage":stage,"error_type":type(exc).__name__,**summary},sort_keys=True))
        return 1

if __name__=="__main__":raise SystemExit(main())
