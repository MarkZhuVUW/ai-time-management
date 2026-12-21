"""Owner-approved one-time Paper fresh login via existing private HTTPS.
Never log credentials, page content, exceptions, account data, or cookies."""
import os, sys, time, json, re, contextlib, io
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
def main():
    stage="configuration"; flags={}
    origin=os.environ["RAD_ACCEPTANCE_ORIGIN"]
    accepted=False
    try:
        password=os.environ["RAD_VIEW_PASSWORD"]
        pair=json.loads(os.environ["RAD_PAPER_ACCEPTANCE_CREDENTIALS"])
        if not password or set(pair)!={"username","password"} or not all(isinstance(v,str) and v for v in pair.values()):raise ValueError()
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            context=browser.new_context(viewport={"width":402,"height":874},is_mobile=True,has_touch=True)
            page=context.new_page(); csrf=None
            def get(path,timeout=30000):
                return context.request.get(origin+path,timeout=timeout)
            def post(path,body,timeout=120000):
                headers={"Origin":origin}
                if csrf:headers["X-CSRF-Token"]=csrf
                return context.request.post(origin+path,data=body,headers=headers,timeout=timeout)
            def require_paper_current():
                response=get("/api/dashboard")
                assert response.status==200
                data=response.json()
                assert data.get("authenticated") is True and data.get("paper") is True
                return data
            def strategy():
                response=get("/api/strategies")
                assert response.status==200
                data=response.json()
                assert data.get("mode")=="PAPER" and data.get("execution_enabled") is True
                assert all(s.get("status") in {"DISABLED","ARCHIVED"} for s in data.get("strategies",[]))
                assert all(float(s.get("position_quantity","0"))==0 and int(s.get("unresolved_orders",0))==0 for s in data.get("strategies",[]))
                return data
            try:
                stage="health"
                health=get("/health")
                assert health.status==200 and health.headers.get("x-rad-release")==os.environ["RAD_EXPECTED_RELEASE"]
                h=health.json()
                assert h.get("login_mode")=="broker" and h.get("resident_gateway") is True and h.get("owner_gate") is True
                if h.get("captcha_sitekey"):raise RuntimeError("captcha_required")
                stage="claim_existing_paper"
                # Fresh owner proof is required to claim the existing slot.
                # Use the actual authenticated endpoint, not server-side session fabrication.
                response=post("/api/start",{"password":password})
                assert response.status==200
                csrf=response.json()["csrf"]
                require_paper_current()
                prior=strategy()
                assert prior.get("control",{}).get("global_halt") is True
                flags["prior_paper_quiescent"]=True
                stage="disconnect_previous_paper"
                assert post("/api/disconnect",{}).status==200
                csrf=None
                stage="fresh_gateway_form"
                # Start only on the trusted device cookie issued by the owner's proof.
                deadline=time.monotonic()+180
                while time.monotonic()<deadline:
                    if get("/health").json().get("gateway_ready"):break
                    time.sleep(2)
                else:raise TimeoutError()
                page.goto(origin,wait_until="domcontentloaded")
                expect(page.locator("#entry-button")).to_be_enabled(timeout=30000)
                if page.locator("#password").is_visible():page.locator("#password").fill(password)
                page.locator("#entry-button").click()
                expect(page.locator("#gateway-dialog")).to_be_visible(timeout=60000)
                expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=60000)
                stage="fresh_paper_credentials"
                page.locator("#ibkr-paper").check()
                expect(page.locator("#ibkr-paper")).to_be_checked()
                page.locator("#ibkr-username").fill(pair["username"])
                page.locator("#ibkr-password").fill(pair["password"])
                with page.expect_response(lambda r:r.url.endswith("/api/gateway-login"),timeout=30000) as submitted:
                    page.locator("#ibkr-connect").click()
                assert submitted.value.status==200
                flags["fresh_paper_login_submitted"]=True
                print("RAD_FRESH_PAPER_LOGIN_SUBMITTED",flush=True)
                # IBKR might require the account owner to approve MFA.
                stage="fresh_paper_identity"
                expect(page.locator("#connection")).to_have_text("只读已连接",timeout=185000)
                require_paper_current()
                flags["fresh_paper_identity"]=True
                now=get("/api/session")
                assert now.status==200
                csrf=now.json()["csrf"]
                before=strategy()
                assert before.get("control",{}).get("global_halt") is True
                stage="mobile_user_clear_global_stop"
                page.locator('button[data-page="strategies"]').click()
                clear=page.get_by_role("button",name="Clear Global Stop",exact=True)
                expect(clear).to_be_enabled(timeout=30000)
                clear.click()
                expect(page.locator("#strategy-resume-phrase")).to_have_text("RESUME PAPER STRATEGIES")
                page.locator("#strategy-resume-input").fill("RESUME PAPER STRATEGIES")
                with page.expect_response(lambda r:r.url.endswith("/api/strategy-control"),timeout=65000) as cleared:
                    page.locator("#strategy-resume-form button[type=submit]").click()
                if cleared.value.status!=200:
                    code=cleared.value.json().get("code","")
                    if isinstance(code,str) and re.fullmatch(r"[a-z0-9_]{1,64}",code):flags["clear_error_code"]=code
                    raise AssertionError()
                assert strategy().get("control",{}).get("global_halt") is False
                flags["fresh_login_clear_global_stop"]=True
                # No strategies are enabled, and no broker order is submitted.
                stage="restore_original_global_stop"
                assert post("/api/strategy-control",{"halted":True}).status==200
                assert strategy().get("control",{}).get("global_halt") is True
                flags["global_stop_restored"]=True
                flags["no_strategy_activation"]=True
                accepted=True;stage="paper_fresh_login_pass"
            finally:
                # Restore the original halt after any partial success, then
                # lock the website session, retaining the successful IBKR session.
                if csrf:
                    try:
                        data=strategy()
                        if data.get("control",{}).get("global_halt") is False:
                            post("/api/strategy-control",{"halted":True})
                        post("/api/logout",{})
                    except Exception:pass
                context.close();browser.close()
    except Exception as exc:
        flags["error_type"]=type(exc).__name__
    print("RAD_FRESH_PAPER="+json.dumps({"stage":stage,"success":accepted,**flags},separators=(",",":")),flush=True)
    return 0 if accepted else 1
if __name__=="__main__":raise SystemExit(main())
