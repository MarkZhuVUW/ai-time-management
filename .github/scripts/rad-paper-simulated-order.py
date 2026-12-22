"""Explicit, disposable Paper-only simulated order acceptance.

No live securities are purchased. Never invoked on push, pull requests,
production hosts, or an unverified account. Bounded one-share synthetic
test tickets; normal application preview, short/no-leverage and confirmation
remain in effect. A rejected preview never submits or retries an order.
"""
import argparse
import json
import logging
import os
import re
import secrets
import threading
import tempfile
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from paper_credentialed_browser import (
    LocalRuntime, validate_runner, paper_credentials, native_timeout_metadata,
    check, stage,
)
from rad.account_identity import paper_account_id
from rad.broker import UnconfiguredBroker
from rad.history_import import PrivateHistory
from rad.manual_trade import ManualTrade, ManualJournal
from rad.server import App, BoundedHTTPServer, handler
from rad.tenant import ResidentPool, provision_slot, port_closed
from rad.tws import TWSReader

# A bounded paper simulation only, not an investment recommendation.
SYMBOL = "F"
MAX_TEST_LIMIT = Decimal("14")
MIN_TEST_LIMIT = Decimal("11.5")
ORIGINAL_SUBMIT = TWSReader.manual_submit
ORIGINAL_CANCEL = TWSReader.manual_cancel


def report(label, **fixed):
    print(json.dumps({"paper_simulated_test": label, **fixed}), flush=True)


def verify_paper(reader):
    check(reader.paper is True and paper_account_id(reader.account)
          and reader.history_identity() == reader.account
          and reader.port == reader.paper_port == 4002
          and port_closed(4001) and not port_closed(4002),
          "Paper account isolation guard failed")


def verify_ticket(order, info):
    check(order["symbol"] == info["symbol"] == SYMBOL
          and info["currency"] == "USD" and order["quantity"] == 1
          and order["side"] in {"BUY", "SELL"} and order["tif"] == "DAY",
          "Test order outside reviewed one-share scope")
    if order["type"] == "LMT":
        check(MIN_TEST_LIMIT <= Decimal(order["price"]) <= MAX_TEST_LIMIT,
              "Paper test limit outside bound")
    else:
        check(order["side"] == "SELL" and order["type"] == "MKT"
              and order["session"] == "REGULAR",
              "Only a one-share market sell in regular hours is a reviewed test")


class Scope:
    def __init__(self):
        self.refs = set()
        self.reader = None

    def submit(self, reader, order, info, reference):
        verify_paper(reader)
        verify_ticket(order, info)
        check(re.fullmatch(r"rad-manual-[a-f0-9]{32}", reference)
              and reference not in self.refs and len(self.refs) < 3,
              "Duplicate or excessive simulated submit")
        self.refs.add(reference)  # record before any transport call
        self.reader = reader
        return ORIGINAL_SUBMIT(reader, order, info, reference)

    def cancel(self, reader, order_id, reference):
        verify_paper(reader)
        check(reference in self.refs and reader is self.reader,
              "Never cancel another Paper order")
        return ORIGINAL_CANCEL(reader, order_id, reference)

    def cleanup(self):
        if not self.reader or not self.refs:
            return
        try:
            verify_paper(self.reader)
            for row in self.reader.orders(force=True):
                if row.get("active") and row.get("ref") in self.refs:
                    self.cancel(self.reader, row["id"], row["ref"])
        except Exception as exc:
            report("cleanup_unconfirmed", error_type=type(exc).__name__)


def blocked_categories(data):
    terms = (
        ("No verified", "settlement_currency_missing"), ("Insufficient settled", "cash_insufficient"),
        ("Insufficient", "commission_cash_insufficient"), ("Existing negative", "negative_cash"),
        ("Existing buy", "pending_buy_cash"), ("Projected leverage", "leverage_limit"),
        ("IBKR raised", "broker_warning"), ("IBKR did not", "broker_rejected"),
        ("Sell quantity", "short_sale_block"), ("Market buy", "cash_account_required"),
    )
    return sorted(set(next((label for prefix,label in terms if text.startswith(prefix)),
                           "other") for text in data.get("blockers", [])))


def market_session():
    now = datetime.now(ZoneInfo("America/New_York"))
    minutes = now.hour*60 + now.minute
    check(now.weekday() < 5, "Paper trading test requires an open US session")
    if 570 <= minutes < 960:
        return "REGULAR"
    if 240 <= minutes < 570 or 960 <= minutes < 1200:
        return "EXTENDED"
    return "ALL_DAY"


def run_browser(origin, owner, credentials, runtime, targets, scope):
    from playwright.sync_api import sync_playwright, expect
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width":402,"height":874}, is_mobile=True,
                                      has_touch=True, service_workers="block")
        page = context.new_page()
        submitted = []
        def guard_login(route):
            body=route.request.post_data_json
            if not (isinstance(body,dict) and body.get("paper") is True
                    and body.get("username")==credentials[0] and not submitted):
                return route.abort()
            submitted.append(True)
            route.continue_()
        page.route("**/api/gateway-login",guard_login)
        stage("paper_simulated_login")
        check(context.request.get(origin+"/api/dashboard").status==401,"Guest access was not denied")
        page.goto(origin,wait_until="domcontentloaded")
        expect(page.locator("#password")).to_be_visible(timeout=30000)
        page.locator("#password").fill(owner)
        page.locator("#entry-button").click()
        expect(page.locator("#gateway-dialog")).to_be_visible(timeout=30000)
        expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=60000)
        page.locator("#ibkr-paper").check()
        page.locator("#ibkr-username").fill(credentials[0])
        page.locator("#ibkr-password").fill(credentials[1])
        page.locator("#ibkr-connect").click()
        try:
            expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=150000)
        except Exception:
            native_timeout_metadata(runtime)
            raise
        check(submitted==[True],"Unexpected login attempts")
        data=context.request.get(origin+"/api/dashboard",timeout=30000).json()
        check(data.get("paper") is True and len(targets)==1,"Unverified Paper dashboard")
        bound=targets[0].engine.broker
        reader=bound._strategy_broker()
        verify_paper(reader)
        report("paper_account_verified")
        baseline_recent=context.request.get(origin+"/api/trade-history/recent",timeout=30000).json()
        check(baseline_recent.get("paper") is True,"No verified Paper execution history")
        baseline=lambda side:sum(1 for row in baseline_recent.get("rows",[])
                                  if row["symbol"]==SYMBOL and row["side"]==side)
        page.locator('[data-page="trade"]').click()
        session=market_session()
        report("test_session",session=session)

        def ticket(side, price, kind="LMT"):
            page.locator("#trade-symbol").fill(SYMBOL)
            page.locator("#trade-side").select_option(side)
            page.locator("#trade-quantity").fill("1")
            page.locator("#trade-type").select_option(kind)
            if kind=="LMT":
                page.locator("#trade-price").fill(price)
                page.locator("#trade-session").select_option(session)
            with page.expect_response(lambda x:x.url.endswith("/api/manual-order/preview"),timeout=90000) as response:
                page.locator("#trade-preview").click()
            check(response.value.ok,"Paper preview refused")
            result=response.value.json()
            check(result.get("paper") is True,"Paper preview lost its mode")
            if not result.get("allowed"):
                report("preview_blocked",blockers=blocked_categories(result),
                       would_use_leverage=result.get("would_use_leverage"))
                raise RuntimeError("No approved no-leverage Paper ticket")
            check(result.get("would_use_leverage") is False and result.get("fee_currency"),
                  "Unverified no-leverage and commission preview")
            expect(page.locator("#trade-submit")).to_be_enabled()
            old=set(scope.refs)
            page.once("dialog",lambda dlg:dlg.accept() if "PAPER SIMULATION" in dlg.message else dlg.dismiss())
            with page.expect_response(lambda x:x.url.endswith("/api/manual-order/submit"),timeout=90000) as response:
                page.locator("#trade-submit").click()
            check(response.value.ok,"Paper submission was not confirmed; never replay")
            refs=scope.refs-old
            check(len(refs)==1,"Expected one new scoped simulated order")
            report("submission_acknowledged",side=side,kind=kind,session=session)
            return next(iter(refs))

        def order_state(ref):
            verify_paper(reader)
            rows=[r for r in reader.orders(force=True) if r.get("ref")==ref]
            return rows[0] if len(rows)==1 else None

        def wait_status(ref,expected,seconds):
            deadline=time.monotonic()+seconds
            while time.monotonic()<deadline:
                row=order_state(ref)
                if row and row["status"] in expected:
                    return row
                time.sleep(.8)
            raise RuntimeError("Expected Paper order status not observed")

        stage("paper_simulated_cancel")
        pending=ticket("BUY","11.90")
        row=wait_status(pending,{"PreSubmitted","Submitted","Filled"},15)
        check(row["status"]!="Filled","Nonmarketable cancellation fixture unexpectedly filled")
        page.locator("#trade-refresh").click()
        cancel=page.locator(".manual-order-row").filter(has_text=SYMBOL).get_by_role("button",name="Cancel")
        expect(cancel).to_have_count(1,timeout=15000)
        page.once("dialog",lambda dlg:dlg.accept() if "Cancel Paper order" in dlg.message else dlg.dismiss())
        with page.expect_response(lambda x:x.url.endswith("/api/manual-order/cancel"),timeout=90000) as response:
            cancel.click()
        check(response.value.ok,"Paper cancel request failed")
        wait_status(pending,{"Cancelled","Canceled","ApiCancelled"},25)
        report("cancel_confirmed")

        stage("paper_simulated_buy")
        bought=ticket("BUY","12.70")
        wait_status(bought,{"Filled"},55)
        report("buy_fill_confirmed")
        stage("paper_recent_fill")
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            history=context.request.get(origin+"/api/trade-history/recent",timeout=30000).json()
            if history.get("paper") is True and sum(1 for r in history.get("rows",[])
                if r["symbol"]==SYMBOL and r["side"]=="BUY")>baseline("BUY"):
                report("buy_execution_history_confirmed")
                break
            time.sleep(1)
        else:raise RuntimeError("Paper fill missing from recent history")
        # Sell only the one newly filled share, never use an existing holding.
        stage("paper_simulated_sell")
        sold=ticket("SELL","12.30",kind="MKT" if session=="REGULAR" else "LMT")
        wait_status(sold,{"Filled"},55)
        report("sell_fill_confirmed")
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            history=context.request.get(origin+"/api/trade-history/recent",timeout=30000).json()
            if history.get("paper") is True and sum(1 for r in history.get("rows",[])
                if r["symbol"]==SYMBOL and r["side"]=="SELL")>baseline("SELL"):
                report("sell_execution_history_confirmed")
                break
            time.sleep(1)
        else:raise RuntimeError("Paper sell missing from recent history")
        page.locator('[data-page="trade-history"]').click()
        page.locator("#trade-history-recent-refresh").click()
        page.locator("#trade-history-symbol").fill(SYMBOL)
        expect(page.locator(".trade-history-row").first).to_contain_text(SYMBOL,timeout=30000)
        report("trade_history_ui_verified")
        context.close()
        browser.close()


def run(installation, agent):
    validate_runner(os.environ)
    credentials=paper_credentials(os.environ.pop("RAD_PAPER_ACCEPTANCE_CREDENTIALS"))
    logging.disable(logging.CRITICAL)
    check(port_closed(4001) and port_closed(4002),"Runner already has a Gateway")
    scope=Scope()
    with tempfile.TemporaryDirectory(prefix="rad-paper-order-",dir=os.environ["RUNNER_TEMP"]) as tmp:
        root=Path(tmp);runtime=LocalRuntime(root,installation,agent)
        history=PrivateHistory(root/"history")
        owner=secrets.token_urlsafe(32)
        def manual_factory(bound,identity):return ManualTrade(bound,ManualJournal(root/"manual.json"))
        app=App(SimpleNamespace(broker=UnconfiguredBroker(),lock=threading.RLock()),owner,"http://127.0.0.1",
                manual_factory=manual_factory)
        app.owner_key=secrets.token_bytes(32)
        server=BoundedHTTPServer(("127.0.0.1",0),handler(app))
        app.origin="http://127.0.0.1:"+str(server.server_port)
        targets=[]
        def make_target(bound):
            target=App(SimpleNamespace(broker=bound,lock=threading.RLock()),secrets.token_urlsafe(32),app.origin,
                       gateway_login=bound,manual_factory=manual_factory,history_store=history)
            targets.append(target);return target
        slot=provision_slot("primary",4001,str(runtime.socket),runtime,make_target,
                            paper_port=4002,paper_execution_enabled=False,live_execution_enabled=False,manual_enabled=True)
        pool=app.tenant_pool=ResidentPool([slot],root/"resident.json")
        thread=threading.Thread(target=server.serve_forever,daemon=True); reaper=None
        def forbidden(*args,**kwargs):raise RuntimeError("Automated strategies are disabled")
        def submit(reader,order,info,ref):return scope.submit(reader,order,info,ref)
        def cancel(reader,oid,ref):return scope.cancel(reader,oid,ref)
        try:
            with patch.object(TWSReader,"submit_strategy_order",forbidden),patch.object(TWSReader,"cancel_strategy_order",forbidden),patch.object(TWSReader,"manual_submit",submit),patch.object(TWSReader,"manual_cancel",cancel):
                pool.warm();check(pool.warmed is not None,"Fresh Gateway could not start")
                thread.start();reaper=pool.start_reaper()
                try:run_browser(app.origin,owner,credentials,runtime,targets,scope)
                finally:scope.cleanup()
        finally:
            if reaper is not None:reaper.set();pool.wake.set()
            if thread.is_alive():server.shutdown();thread.join(5)
            server.server_close()
            for target in targets:
                try:target.engine.broker.close()
                except Exception:pass
            runtime.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("installation",type=Path);parser.add_argument("--agent",type=Path,required=True)
    args=parser.parse_args()
    try:
        run(args.installation/"gateway",args.agent)
        report("all_current_session_checks_passed")
    except Exception as exc:
        report("not_passed",error_type=type(exc).__name__)
        raise SystemExit(1) from None
