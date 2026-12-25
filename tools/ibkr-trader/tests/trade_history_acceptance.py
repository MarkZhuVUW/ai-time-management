"""Paper-only, read-only acceptance against a real logged-in broker.
No synthetic data and no private values in logs or assertion failures.
"""
from decimal import Decimal, InvalidOperation
import time

def check(ok,message):
    if not ok:raise RuntimeError(message)

def exercise_trade_history(page,context,origin):
    dashboard=context.request.get(origin+"/api/dashboard",timeout=30000)
    check(dashboard.ok,"Paper dashboard failed")
    data=dashboard.json()
    check(data.get("authenticated") is not False and data.get("paper") is True,"Expected verified Paper account")
    history=context.request.get(origin+"/api/history",timeout=30000)
    check(history.ok,"Paper history query failed")
    content=history.json()
    check(content.get("mode")=="PAPER" and content.get("paper") is True,"History is not Paper-scoped")
    report=content.get("trade_history")
    check(isinstance(report,dict),"Trade history response missing")
    check(report.get("status") in {"not_available","partial","complete"},"Invalid trade coverage status")
    check(isinstance(report.get("rows"),list),"Trade execution rows missing")
    check(not report.get("cost_basis") or report.get("complete_since_inception") is True,"Unverified effective basis")
    check(not any("accountId" in row or "account" in row for row in report["rows"]),"Unexpected account identifier in executions")
    if not report.get("complete_since_inception"):
        check(not report.get("cost_basis"),"Partial trade archive must not claim effective costs")
    # Verify the actual UI request instead of issuing a competing duplicate
    # SDK query through the test client. Monitor browser-started dashboard polls
    # only while that same browser's execution download is pending.
    state={"pending":False,"count":0,"overlap":False}
    def observe_start(request):
        if request.url==origin+"/api/trade-history/recent":
            state["pending"]=True;state["count"]+=1
        elif request.url==origin+"/api/dashboard" and state["pending"]:
            state["overlap"]=True
    def observe_response(response):
        if response.url==origin+"/api/trade-history/recent":
            state["pending"]=False
    page.on("request",observe_start);page.on("response",observe_response)
    try:
        with page.expect_response(lambda r:r.url==origin+"/api/trade-history/recent",timeout=30000) as response:
            page.locator('[data-page="trade-history"]').click()
        recent=response.value
        check(recent.ok,"Paper recent execution retrieval failed")
        recent_data=recent.json()
        check(state["count"]==1 and not state["overlap"],"Recent execution download competed with browser dashboard poll")
    finally:
        page.remove_listener("request",observe_start);page.remove_listener("response",observe_response)
    check(recent_data.get("paper") is True and recent_data.get("status") in {"ready","partial"},"Recent executions not verified Paper")
    check(not any("accountId" in row or "execution_fingerprint" in row for row in recent_data.get("rows",[])),"Unexpected execution identifier exposure")
    page.locator('[data-view="trade-history"]').wait_for(state="visible",timeout=30000)
    page.locator("#trade-history-availability").wait_for(state="visible",timeout=30000)
    if not page.locator(".history-details").evaluate("(el)=>el.open"):
        page.locator(".history-details summary").click()
    deadline=time.monotonic()+20
    status=""
    while time.monotonic()<deadline:
        status=page.locator("#trade-history-status").inner_text()
        if any(term in status for term in ("Execution coverage","Partial execution","No execution-level")):break
        time.sleep(.2)
    check(any(term in status for term in ("Execution coverage","Partial execution","No execution-level")),"Trade coverage not disclosed in browser")
    deadline=time.monotonic()+30
    recent_status=""
    while time.monotonic()<deadline:
        recent_status=page.locator("#trade-history-recent-status").inner_text()
        if "TWS download" in recent_status:break
        time.sleep(.2)
    check("TWS download" in recent_status,"Recent execution status not rendered")
    page.locator(".history-details summary").click()
    # Exercise inputs against actual available data, including empty archives.
    if not page.locator(".history-filters").evaluate("(el)=>el.open"):
        page.locator("#trade-history-filters-summary").click()
    currency_option=page.locator("#trade-history-currency option").first.element_handle()
    check(currency_option is not None,"Trade currency filter unavailable")
    page.locator("#trade-history-symbol").fill("ZZZ_NO_MATCH_ACCEPTANCE")
    check(page.locator(".trade-history-row").count()==0,"Trade symbol filter failed")
    check(currency_option.evaluate("(el)=>el.isConnected"),"Unchanged native currency option replaced during filtering")
    page.locator("#trade-history-symbol").fill("")
    page.locator("#trade-history-sort").select_option("date-asc")
    page.locator("#trade-history-side").select_option("BUY")
    page.locator("#trade-history-side").select_option("")
    page.locator('[data-page="overview"]').click()
    page.locator('[data-view="overview"]').wait_for(state="visible",timeout=30000)
    if data.get("holdings"):
        page.locator(".position-average-cost").first.wait_for(state="visible",timeout=30000)
        check(page.locator(".position-effective-cost").count()>0,"Position effective cost labels missing")
        for holding in data["holdings"]:
            value=holding.get("broker_avg_cost")
            if value is not None:
                try:valid=Decimal(value)>0
                except (InvalidOperation,TypeError):valid=False
                check(valid,"Invalid broker average cost")
    # Explicit outcome: don't confuse an empty disposable archive with proof
    # of historical row completeness, and don't print actual positions.
    return {"archive_status":report["status"],"has_confirmed_trade_data":bool(report["rows"]),
            "has_holdings":bool(data.get("holdings")),"recent_status":recent_data["status"]}
