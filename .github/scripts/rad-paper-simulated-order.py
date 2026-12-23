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
from rad.tws import TWSReader, settled_currency_cash

# A bounded paper simulation only, not an investment recommendation.
# Candidate quotes were checked for this acceptance window; only the
# selected symbol may ever be submitted, and at most three one-share orders.
CANDIDATES = {"SGOV":("100.00","100.40","100.20","90","105")}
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


def verify_ticket(order, info, symbol):
    check(symbol in CANDIDATES and order["symbol"] == info["symbol"] == symbol
          and info["currency"] == "USD" and order["quantity"] == 1
          and order["side"] in {"BUY", "SELL"}
          and (order["tif"]=="DAY" or (
              os.environ.get("RAD_PAPER_LIFETIME_TIF")=="GTC"
              and order["tif"]=="GTC" and order["session"]=="EXTENDED")),
          "Test order outside reviewed one-share scope")
    if order["type"] == "LMT":
        check(Decimal(CANDIDATES[symbol][3]) <= Decimal(order["price"]) <= Decimal(CANDIDATES[symbol][4]),
              "Paper test limit outside bound")
    else:
        check(order["side"] == "SELL" and order["type"] == "MKT"
              and order["session"] == "REGULAR",
              "Only a one-share market sell in regular hours is a reviewed test")


class Scope:
    def __init__(self):
        self.refs = set()
        self.reader = None
        self.symbol = None

    def submit(self, reader, order, info, reference):
        verify_paper(reader)
        verify_ticket(order, info, self.symbol)
        check(re.fullmatch(r"rad-manual-[a-f0-9]{32}", reference)
              and reference not in self.refs and len(self.refs) < 3,
              "Duplicate or excessive simulated submit")
        self.refs.add(reference)  # record before any transport call
        self.reader = reader
        return ORIGINAL_SUBMIT(reader, order, info, reference)

    def cancel(self, reader, order_id, reference, perm_id=None):
        verify_paper(reader)
        check(reference in self.refs and reader is self.reader,
              "Never cancel another Paper order")
        return ORIGINAL_CANCEL(reader, order_id, reference, perm_id)

    def cleanup(self):
        if not self.reader or not self.refs:
            return
        try:
            verify_paper(self.reader)
            for row in self.reader.orders(force=True):
                if row.get("active") and row.get("ref") in self.refs:
                    self.cancel(self.reader, row["id"], row["ref"],row.get("perm_id"))
                    deadline=time.monotonic()+12
                    while time.monotonic()<deadline:
                        matches=[r for r in self.reader.orders(force=True) if r.get("ref")==row["ref"] and r.get("observed") is not False]
                        if len(matches)==1 and matches[0].get("status") in {"Cancelled","Canceled","ApiCancelled","Filled"}:
                            report("cleanup_terminal_confirmed",status=matches[0]["status"])
                            break
                        time.sleep(.5)
                    else:report("cleanup_unconfirmed",error_type="terminal_status_unavailable")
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


def verify_raw_ledgers(reader):
    """Cross-check the SDK account stream against IBKR's per-currency summary.
    Only presence/settlement booleans leave the disposable runner.
    """
    with reader.lock:
        verify_paper(reader)
        session=reader.session
        req=session.quote_sequence;session.quote_sequence+=1
        values={}
        done=threading.Event()
        invalid=[]
        # The official EWrapper stores bound Session callbacks when the
        # SDK socket starts; patch that wrapper, not the Session instance.
        wrapper=session.client.wrapper
        old_summary=wrapper.accountUpdateMulti
        old_end=wrapper.accountUpdateMultiEnd
        def summary(req_id,account,model,tag,value,currency):
            if req_id!=req:return old_summary(req_id,account,model,tag,value,currency)
            if account!=reader.account:
                invalid.append(True);return
            if currency in {"USD","NZD"}:
                values[(tag.removeprefix("$LEDGER-"),currency)]=value
        def end(req_id):
            if req_id==req:done.set()
            else:old_end(req_id)
        try:
            with patch.object(wrapper,"accountUpdateMulti",side_effect=summary),patch.object(wrapper,"accountUpdateMultiEnd",side_effect=end):
                # Account-specific lightweight currency-ledger subscription,
                # rather than the All-accounts aggregate summary.
                session.client.reqAccountUpdatesMulti(req,reader.account,"",True)
                report("account_specific_currency_ledger_requested")
                reader._wait_event(done)
        finally:
            session.client.cancelAccountUpdatesMulti(req)
        report("account_specific_ledger_received",target_currency_rows=bool(values),unexpected_account_rows=bool(invalid))
        check(not invalid and values,"Selected Paper ledger not returned; no funding trade")
        cash=reader.manual_snapshot()["cash"]
        def flags(currency):
            tags={tag for tag,ccy in values if ccy==currency}
            row=cash.get(currency,{})
            def positive_field(data,key):
                try:return Decimal(data[key])>0
                except Exception:return False
            return {"stream_currency_present":bool(row),
                    "stream_settled_positive":positive_field(row,"settled"),
                    "summary_currency_present":bool(tags),
                    "summary_cash_positive":any(positive_field(values,(tag,currency)) for tag in ("CashBalance","TotalCashBalance","TotalCashValue")),
                    "summary_settled_positive":positive_field(values,("SettledCash",currency)),
                    "summary_dated_settled_present":("SettledCashByDate",currency) in values,
                    "summary_dated_settled_positive":(settled_currency_cash(values,currency,reader.clock()) or 0)>0}
        report("ledger_sources",usd=flags("USD"),nzd=flags("NZD"))
        return cash,values


def prepare_simulated_usd(reader):
    """One manually dispatched Paper-only currency conversion, not app trading.
    Never borrow, reset cash, change Live settings, or retry an uncertain order.
    """
    cash,summary=verify_raw_ledgers(reader)
    if "USD" in cash and min(Decimal(cash["USD"]["settled"]),Decimal(cash["USD"]["balance"]))>=Decimal(25):
        report("paper_usd_already_settled"); return
    raw_usd=[Decimal(value) for (tag,ccy),value in summary.items() if ccy=="USD"
             and tag in {"CashBalance","TotalCashBalance","TotalCashValue","SettledCash"}]
    if "USD" in cash:raw_usd.append(Decimal(cash["USD"]["balance"]))
    check(all(value>=0 for value in raw_usd),"Negative USD simulation cash; do not convert")
    if any(value>0 for value in raw_usd):
        # If another broker source has USD, do not convert unnecessarily.
        # A positive but unsettled USD entry requires settlement or parser review.
        report("usd_reported_by_summary_check_settlement")
        raise RuntimeError("USD reported independently; do not perform duplicate conversion")
    nzd=cash.get("NZD")
    check(nzd and min(Decimal(nzd["settled"]),Decimal(nzd["balance"]))>=Decimal(250),
          "No verified settled NZD simulation funds for conversion")
    check(all(min(Decimal(row["balance"]),Decimal(row["settled"]))>=0 for row in cash.values()),
          "Negative Paper cash; no simulated funding trade")
    with reader.lock:
        verify_paper(reader)
        check(not reader.manual_snapshot()["open_orders"],"Existing Paper orders; do not prepare funds")
        sess=reader.session
        contract=reader._sdk_object("ibapi.contract","Contract")
        contract.symbol,contract.secType,contract.currency,contract.exchange="NZD","CASH","USD","IDEALPRO"
        req=sess.quote_sequence;sess.quote_sequence+=1
        query={"event":threading.Event(),"rows":[],"error":None}
        sess.contract_requests[req]=query
        try:
            sess.client.reqContractDetails(req,contract)
            reader._wait_event(query["event"])
        finally:sess.contract_requests.pop(req,None)
        candidates={c.conId:c for c in query["rows"] if getattr(c,"secType",None)=="CASH"
                    and getattr(c,"symbol",None)=="NZD" and getattr(c,"currency",None)=="USD"
                    and type(getattr(c,"conId",None)) is int and c.conId>0}
        check(not query["error"] and len(candidates)==1,"Unverified NZD/USD contract")
        contract.conId=next(iter(candidates))
        def next_order():
            with sess.mutex:
                check(sess.next_order_id is not None,"Missing Paper order ID")
                oid=sess.next_order_id;sess.next_order_id+=1
                return oid
        def conversion(whatif,ref):
            order=reader._sdk_object("ibapi.order","Order")
            order.account=reader.account
            order.action,order.orderType,order.totalQuantity,order.lmtPrice,order.tif="SELL","LMT",Decimal(200),0.5300,"DAY"
            order.whatIf,order.transmit,order.orderRef=whatif,True,ref
            return order
        preview_id=next_order()
        preview={"account":reader.account,"conid":str(contract.conId),"state":None,"error":None,"event":threading.Event()}
        sess.manual_previews[preview_id]=preview;sess.preview_order_ids.add(preview_id)
        try:
            verify_paper(reader)
            sess.client.placeOrder(preview_id,contract,conversion(True,"rad-paper-funding-preview"))
            reader._wait_event(preview["event"])
        finally:sess.manual_previews.pop(preview_id,None)
        state=preview["state"]
        check(state is not None and not preview["error"] and not getattr(state,"rejectReason",""),
              "Paper currency conversion preview not accepted")
        ccy=getattr(state,"commissionAndFeesCurrency","")
        estimate=Decimal(str(getattr(state,"commissionAndFees",-1)))
        maximum=Decimal(str(getattr(state,"maxCommissionAndFees",estimate)))
        if maximum>Decimal("1e15"):maximum=estimate
        check(ccy in {"NZD","USD"} and 0<=estimate<=maximum<=10,
              "Paper conversion fee not safely verified")
        warning=getattr(state,"warningText","") or ""
        check(not warning or bool(re.search(r"odd lot|below.*minimum",warning,re.I)),
              "Paper funding preview has an unreviewed broker warning")
        verify_paper(reader)
        oid=next_order();ref="rad-paper-funding-"+secrets.token_hex(12)
        with sess.mutex:
            sess.order_state[oid]={"id":str(oid),"ref":ref,"status":"","symbol":"NZD",
                "account":reader.account,"conid":str(contract.conId),"currency":"USD",
                "type":"LMT","side":"SELL","quantity":"200","filled":"0","price":"0.5300"}
        sess.client.placeOrder(oid,contract,conversion(False,ref))
        report("simulated_currency_conversion_submitted")
        deadline=time.monotonic()+45
        filled=False
        try:
            while time.monotonic()<deadline:
                with sess.mutex:row=dict(sess.order_state.get(oid,{}))
                if row.get("ref")==ref and row.get("status")=="Filled":filled=True;break
                if row.get("status") in reader._TERMINAL_ORDER_STATES:break
                time.sleep(.25)
        finally:
            if not filled:
                with sess.mutex:row=dict(sess.order_state.get(oid,{}))
                if row.get("ref")==ref and row.get("status") not in reader._TERMINAL_ORDER_STATES:
                    verify_paper(reader)
                    sess.client.cancelOrder(oid,reader._sdk_object("ibapi.order_cancel","OrderCancel"))
                    report("simulated_currency_conversion_cancel_requested")
        check(filled,"Simulated funding conversion did not fill; no retry")
        report("simulated_currency_conversion_filled")
    # Paper may mirror settlement delays. Never treat unsettled currency as cash.
    deadline=time.monotonic()+45
    while time.monotonic()<deadline:
        verify_paper(reader)
        wallet=reader.manual_snapshot()["cash"].get("USD",{})
        if Decimal(wallet.get("settled","0"))>=25 and Decimal(wallet.get("balance","0"))>=25:
            report("simulated_usd_settled");return
        time.sleep(2)
    report("simulated_usd_waiting_for_settlement")
    raise RuntimeError("Paper FX filled but USD has not settled")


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
        symbol=None
        baseline=lambda side:sum(1 for row in baseline_recent.get("rows",[])
                                  if row["symbol"]==symbol and row["side"]==side)
        page.locator('[data-page="trade"]').click()
        if os.environ.get("RAD_PAPER_PREPARE_USD")=="true":
            with bound.lock:
                check(reader.configure_paper_api(bound.bridge.configure_paper_api),
                      "Isolated Paper API settings not verified")
            verify_paper(reader)
            prepare_simulated_usd(reader)
        session=market_session()
        report("test_session",session=session)

        def preview_ticket(ticker,side,price,kind="LMT",tif="DAY"):
            if not page.locator("#trade-dialog").is_visible():
                page.locator("#trade-new").click()
            expect(page.locator("#trade-dialog")).to_be_visible()
            page.locator("#trade-symbol").fill(ticker)
            page.locator("#trade-side").select_option(side)
            page.locator("#trade-quantity").fill("1")
            page.locator("#trade-type").select_option(kind)
            if kind=="LMT":
                page.locator("#trade-price").fill(price)
                page.locator("#trade-session").select_option(session)
                page.locator("#trade-tif").select_option(tif)
            with page.expect_response(lambda x:x.url.endswith("/api/manual-order/preview"),timeout=90000) as response:
                page.locator("#trade-preview").click()
            data=response.value.json()
            if not response.value.ok:
                report("candidate_preview_unavailable",ticker=ticker,code=data.get("code") if
                       re.fullmatch(r"manual_[a-z_]+",str(data.get("code",""))) else "broker_unavailable")
                return None
            check(data.get("paper") is True,"Paper preview lost its mode")
            if not data.get("allowed"):
                report("preview_blocked",ticker=ticker,blockers=blocked_categories(data),
                       would_use_leverage=data.get("would_use_leverage"))
                return None
            check(data.get("would_use_leverage") is False and data.get("fee_currency"),
                  "Unverified no-leverage and commission preview")
            expect(page.locator("#trade-submit")).to_be_enabled()
            return data

        # Non-executing candidate previews are bounded. Never retry a submit;
        # select a ticker only if both realistic Limit previews are valid.
        resume=os.environ.get("RAD_PAPER_RESUME_SELL")=="true"
        lifetime=os.environ.get("RAD_PAPER_LIFETIME_TIF","NONE")
        check(lifetime in {"NONE","DAY","GTC"} and not(resume and lifetime!="NONE"),
              "Ambiguous Paper test mode")
        lifetime_side=None
        if lifetime!="NONE":
            # Only the actual final 15 minutes of the extended exchange
            # session can exercise a broker-driven DAY expiry. Never simulate
            # the clock or cancel a DAY order ourselves to claim success.
            ny=datetime.now(ZoneInfo("America/New_York"))
            check(session=="EXTENDED" and ny.hour==19 and 45<=ny.minute<=57,
                  "Lifetime test requires actual 19:45–19:57 ET")
            symbol="SGOV";scope.symbol=symbol
            with bound.lock:
                check(reader.configure_paper_api(bound.bridge.configure_paper_api),
                      "Isolated Paper API settings not verified")
            verify_paper(reader)
            snap=bound.manual_snapshot()
            check(not snap["open_orders"],"Existing Paper orders; no lifecycle test")
            info=bound.manual_contract(symbol)
            held=Decimal(snap["positions"].get(info["conid"],"0"))
            buys=[r for r in baseline_recent.get("rows",[]) if r["symbol"]==symbol and r["side"]=="BUY"]
            sells=[r for r in baseline_recent.get("rows",[]) if r["symbol"]==symbol and r["side"]=="SELL"]
            if held==1 and len(buys)==1 and Decimal(buys[0]["quantity"])==1 and not sells:
                lifetime_side="SELL";lifetime_price="105"
            elif held==0:
                lifetime_side="BUY";lifetime_price="95"
            else:
                raise RuntimeError("SGOV test position not uniquely verified")
            check(preview_ticket(symbol,lifetime_side,lifetime_price,tif=lifetime),
                  "SGOV lifetime preview blocked; no order submitted")
        elif resume:
            symbol="SGOV";scope.symbol=symbol
            # The preceding isolated run proved one new SGOV buy, no sell.
            # Never exit any other Paper holdings or repeat a pending sell.
            buys=[row for row in baseline_recent.get("rows",[]) if row["symbol"]==symbol and row["side"]=="BUY"]
            sells=[row for row in baseline_recent.get("rows",[]) if row["symbol"]==symbol and row["side"]=="SELL"]
            check(len(buys)==1 and Decimal(buys[0]["quantity"])==1,
                  "The one-share prior test fill is not uniquely verified")
            info=bound.manual_contract(symbol)
            # Fresh disposable Gateway starts read-only. Use the exact same
            # guarded native Paper API-setting repair as the application before
            # opening the order window. No speculative fee request or submit.
            verify_paper(reader)
            with bound.lock:
                check(reader.configure_paper_api(bound.bridge.configure_paper_api),
                      "Isolated Paper API settings not verified")
            verify_paper(reader)
            snap=bound.manual_snapshot()
            if len(sells)==1 and Decimal(sells[0]["quantity"])==1:
                check(Decimal(snap["positions"].get(info["conid"],"0"))==0 and not snap["open_orders"],
                      "Previously filled test position is not closed")
                report("prior_sell_already_filled")
                page.locator('[data-page="trade-history"]').click()
                page.locator("#trade-history-recent-refresh").click()
                page.locator("#trade-history-symbol").fill(symbol)
                expect(page.locator(".trade-history-row")).to_have_count(2,timeout=30000)
                report("trade_history_ui_verified")
                context.close();browser.close()
                return
            check(not sells,"Ambiguous prior sell; never duplicate")
            kind="MKT" if session=="REGULAR" else "LMT"
            check(preview_ticket(symbol,"SELL","99.60",kind),"Existing test share cannot be safely sold")
            info=bound.manual_contract(symbol)
            snap=bound.manual_snapshot()
            check(Decimal(snap["positions"].get(info["conid"],"0"))==1 and not snap["open_orders"],
                  "Prior Paper test is not a single free share; do not duplicate orders")
            report("prior_test_share_verified")
        else:
            # Do not buy or sell a user's existing Paper position or duplicate
            # an earlier unresolved fixture. Repair only this disposable
            # Paper Gateway, then verify clean pending-order state.
            verify_paper(reader)
            with bound.lock:
                check(reader.configure_paper_api(bound.bridge.configure_paper_api),
                      "Isolated Paper API settings not verified")
            verify_paper(reader)
            before=bound.manual_snapshot()
            check(not before["open_orders"],"Existing Paper orders; no new test orders")
            # Scope fixed by owner: SGOV only, no other stock.
            for candidate in ("SGOV",):
                cancel_price,buy_price,sell_price,_,_=CANDIDATES[candidate]
                info=bound.manual_contract(candidate)
                if Decimal(before["positions"].get(info["conid"],"0"))!=0:
                    continue
                if preview_ticket(candidate,"BUY",cancel_price) and preview_ticket(candidate,"BUY",buy_price):
                    symbol=candidate;scope.symbol=candidate
                    report("eligible_candidate",ticker=symbol)
                    break
            check(symbol is not None,"No verified no-leverage simulated test ticket")
        cancel_price,buy_price,sell_price,_,_=CANDIDATES[symbol]

        def ticket(side,price,kind="LMT",tif="DAY"):
            check(preview_ticket(symbol,side,price,kind,tif) is not None,"Paper ticket not approved")
            old=set(scope.refs)
            page.once("dialog",lambda dlg:dlg.accept() if "PAPER SIMULATION" in dlg.message else dlg.dismiss())
            with page.expect_response(lambda x:x.url.endswith("/api/manual-order/submit"),timeout=90000) as response:
                page.locator("#trade-submit").click()
            check(response.value.ok,"Paper submission was not confirmed; never replay")
            expect(page.locator("#trade-dialog")).not_to_be_visible(timeout=30000)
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

        if lifetime!="NONE":
            stage("paper_lifetime_"+lifetime.lower())
            ref=ticket(lifetime_side,lifetime_price,tif=lifetime)
            initial=wait_status(ref,{"PreSubmitted","Submitted"},20)
            check(Decimal(initial.get("filled","0"))==0,"Lifetime test unexpectedly filled")
            report("lifetime_pending_verified",tif=lifetime)
            deadline=time.monotonic()+17*60
            while time.monotonic()<deadline:
                row=order_state(ref)
                local=datetime.now(ZoneInfo("America/New_York"))
                past_close=local.hour>=20
                if row and row.get("status")=="Filled":
                    raise RuntimeError("Paper lifetime test unexpectedly filled")
                if (lifetime=="DAY" and past_close and row and row.get("observed") is not False
                        and row.get("status") in {"Cancelled","Canceled","ApiCancelled"}
                        and row.get("filled_verified") is True and Decimal(row["filled"])==0):
                    report("day_expired_by_broker_without_cancel");break
                if (lifetime=="GTC" and past_close and local.minute>=1 and row and row.get("observed") is not False
                        and row.get("status") in {"Submitted","PreSubmitted"} and row.get("active")):
                    report("gtc_retained_across_close")
                    # Only cancel the exact simulated test reference.
                    with scope.reader.lock:scope.cancel(scope.reader,row["id"],ref,row.get("perm_id"))
                    wait_status(ref,{"Cancelled","Canceled","ApiCancelled"},30)
                    report("gtc_cancel_confirmed");break
                if row and row.get("status") in {"Cancelled","Canceled","ApiCancelled","Rejected","Inactive"} and not past_close:
                    raise RuntimeError("Order terminated before observed closing window")
                time.sleep(5)
            else:raise RuntimeError("Broker lifecycle evidence not confirmed")
            context.close();browser.close()
            return

        if resume:
            stage("paper_resume_existing_sell")
            sold=ticket("SELL","99.60",kind="MKT" if session=="REGULAR" else "LMT")
            wait_status(sold,{"Filled"},90)
            report("sell_fill_confirmed")
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                recent=context.request.get(origin+"/api/trade-history/recent",timeout=30000).json()
                if recent.get("paper") is True and sum(1 for row in recent.get("rows",[])
                    if row["symbol"]==symbol and row["side"]=="SELL")>baseline("SELL"):
                    report("sell_execution_history_confirmed")
                    break
                time.sleep(1)
            else:raise RuntimeError("Paper sell missing from recent history")
            page.locator('[data-page="trade-history"]').click()
            page.locator("#trade-history-recent-refresh").click()
            page.locator("#trade-history-symbol").fill(symbol)
            expect(page.locator(".trade-history-row")).to_have_count(2,timeout=30000)
            report("trade_history_ui_verified")
            verify_paper(reader)
            check(Decimal(bound.manual_snapshot()["positions"].get(info["conid"],"0"))==0,
                  "Paper test position not closed")
            report("prior_test_position_closed")
            context.close();browser.close()
            return

        stage("paper_simulated_cancel")
        pending=ticket("BUY",cancel_price)
        row=wait_status(pending,{"PreSubmitted","Submitted","Filled"},15)
        check(row["status"]!="Filled","Nonmarketable cancellation fixture unexpectedly filled")
        page.locator("#trade-refresh").click()
        cancel=page.locator(".manual-order-row").filter(has_text=symbol).get_by_role("button",name="Cancel")
        expect(cancel).to_have_count(1,timeout=15000)
        page.once("dialog",lambda dlg:dlg.accept() if "Cancel Paper order" in dlg.message else dlg.dismiss())
        with page.expect_response(lambda x:x.url.endswith("/api/manual-order/cancel"),timeout=90000) as response:
            cancel.click()
        check(response.value.ok,"Paper cancel request failed")
        wait_status(pending,{"Cancelled","Canceled","ApiCancelled"},25)
        report("cancel_confirmed")

        stage("paper_simulated_buy")
        bought=ticket("BUY",buy_price)
        wait_status(bought,{"Filled"},55)
        report("buy_fill_confirmed")
        stage("paper_recent_fill")
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            history=context.request.get(origin+"/api/trade-history/recent",timeout=30000).json()
            if history.get("paper") is True and sum(1 for r in history.get("rows",[])
                if r["symbol"]==symbol and r["side"]=="BUY")>baseline("BUY"):
                report("buy_execution_history_confirmed")
                break
            time.sleep(1)
        else:raise RuntimeError("Paper fill missing from recent history")
        # Sell only the one newly filled share, never use an existing holding.
        stage("paper_simulated_sell")
        sold=ticket("SELL",sell_price,kind="MKT" if session=="REGULAR" else "LMT")
        wait_status(sold,{"Filled"},55)
        report("sell_fill_confirmed")
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            history=context.request.get(origin+"/api/trade-history/recent",timeout=30000).json()
            if history.get("paper") is True and sum(1 for r in history.get("rows",[])
                if r["symbol"]==symbol and r["side"]=="SELL")>baseline("SELL"):
                report("sell_execution_history_confirmed")
                break
            time.sleep(1)
        else:raise RuntimeError("Paper sell missing from recent history")
        page.locator('[data-page="trade-history"]').click()
        page.locator("#trade-history-recent-refresh").click()
        page.locator("#trade-history-symbol").fill(symbol)
        expect(page.locator(".trade-history-row").first).to_contain_text(symbol,timeout=30000)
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
        def cancel(reader,oid,ref,perm_id=None):return scope.cancel(reader,oid,ref,perm_id)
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
