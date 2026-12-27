import json
import base64
import hashlib
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer
from expense_service import Akahu, Reports, FeedError, NZ, date_range, normalized_expenses, handler_for, configured_refs, loan_review_payload, account_finance_snapshot, configured_rents

YEAR = 2026
def account(id_, currency="NZD", **kwargs):
    return {"_id": id_, "balance": {"currency": currency}, "attributes": ["TRANSACTIONS"],
            "status": "ACTIVE", "refreshed": {"transactions": "2026-12-04T00:00:00Z"}, **kwargs}

def txn(id_, account_id, amount, name="Groceries", **kwargs):
    return {"_id": id_, "_account": account_id, "amount": amount, "description": "Example Market",
            "date": "2026-01-01T00:01:00+13:00", "type": "EFTPOS", "category": {"name": name}, **kwargs}

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name,"history.sqlite3")
        self.time = datetime(2026,12,22,12,tzinfo=NZ)
        self.accounts = [account("a",balance={"currency":"NZD","current":99999},
                                 refreshed={"transactions":"2026-12-22T01:00:00Z"}),
                         account("b",refreshed={"transactions":"2026-12-22T01:00:00Z"})]
        self.transactions = [
            txn("last","a",-30,date="2026-11-18T12:00:00+13:00",private_unused="must-not-persist"),
            txn("out","a",-70,type="TRANSFER",description="Own account transfer",date="2026-11-30T12:00:00+13:00"),
            txn("in","b",70,type="TRANSFER",description="Own account transfer",date="2026-12-01T12:00:00+13:00"),
            txn("now","a",-40,date="2026-12-18T12:00:00+13:00"),
            txn("old","a",-25,date="2025-07-01T12:00:00+12:00")]
        self.calls = []
        self.failure = False

    def client(self, token="test-user"):
        case = self
        class Client(Akahu):
            def get(self,name,query=None):
                case.calls.append((name,query))
                if case.failure:
                    raise FeedError("synthetic timeout")
                if name=="accounts":
                    return {"items":case.accounts}
                start,end = [datetime.fromisoformat(query[k]) for k in ("start","end")]
                return {"items":[t for t in case.transactions if start<datetime.fromisoformat(t["date"])<=end],"cursor":{"next":None}}
        return Client("test-app",token,history_path=self.path,now=lambda:case.time)

    def test_plumbing_payee_survives_archive_without_storing_new_raw_fields(self):
        self.transactions=[txn("bill","a",-48,"Home",type="PAYMENT",meta={"payee":"Mock Coast Plumbing Ltd"},
                               description="Synthetic invoice",date="2025-07-01T12:00:00+12:00")]
        full=Reports(self.client(),ttl=0).year(2025)
        self.failure=True
        saved=Reports(self.client(),ttl=0).year(2025)
        self.assertEqual(saved["cacheMode"],"archive")
        self.assertEqual(full["items"],saved["items"])
        self.assertEqual([(r["category"],r["amount"]) for r in saved["items"]],[("房屋维修",48)])
        self.assertNotIn("Mock Coast",json.dumps(self.client().history.read(2025)))

    def test_full_plumbing_gas_name_reclassifies_existing_archive(self):
        self.transactions=[txn("bill","a",-21,"Gas services",type="PAYMENT",
                               description="Mock Coast Plumbing & Gas Services Ltd",
                               date="2025-07-01T12:00:00+12:00")]
        from unittest.mock import patch
        with patch("expense_service.named_plumber", return_value=False):
            old=Reports(self.client(),ttl=0).year(2025)
        self.assertEqual([(r["category"],r["amount"]) for r in old["items"]],[("Gas services",21)])
        self.failure=True
        saved=Reports(self.client(),ttl=0).year(2025)
        self.assertEqual(saved["cacheMode"],"archive")
        self.assertEqual([(r["category"],r["amount"]) for r in saved["items"]],[("房屋维修",21)])
        self.assertEqual(saved["items"][0]["merchant"],old["items"][0]["merchant"])
        self.assertEqual(saved["cashFlows"],old["cashFlows"])

    def test_known_merchant_contains_in_archived_structured_payee(self):
        self.transactions=[txn("bill","a",-17,None,type="PAYMENT",
                               description="Payment to external merchant",
                               meta={"payee_name":"Card provider: JG Plumbing Ltd synthetic invoice"},
                               date="2025-07-01T12:00:00+12:00")]
        full=Reports(self.client(),ttl=0).year(2025)
        self.failure=True
        saved=Reports(self.client(),ttl=0).year(2025)
        self.assertEqual(saved["cacheMode"],"archive")
        self.assertEqual(full["items"],saved["items"])
        self.assertEqual([(r["category"],r["amount"]) for r in saved["items"]],[("房屋维修",17)])
        self.assertNotIn("JG Plumbing",json.dumps(self.client().history.read(2025)))

    def test_incremental_survives_restart_and_reconciles_boundary(self):
        full = Reports(self.client(),ttl=0).year(2026)
        self.assertEqual(full["historicalThrough"],"2026-11-30")
        self.assertEqual(full["cacheMode"],"full")
        self.assertEqual(full["matchedInternalPairs"],1)
        self.assertNotIn(b"must-not-persist",self.path.read_bytes())
        self.assertNotIn(b"99999",self.path.read_bytes())
        self.assertNotIn(b"test-user",self.path.read_bytes())
        self.calls.clear()
        again = Reports(self.client(),ttl=0).year(2026)
        self.assertEqual(again["cacheMode"],"incremental")
        self.assertEqual(again["items"],full["items"])
        self.assertEqual(again["cashFlows"],full["cashFlows"])
        self.assertEqual(again["matchedInternalPairs"],1)
        self.assertEqual(self.calls[1][1]["start"],"2026-11-30T23:59:59.999+13:00")
        self.assertEqual(len(self.calls),2)

    def test_old_year_without_upstream_and_failed_refresh_preserves_history(self):
        first=Reports(self.client(),ttl=0).year(2025)
        self.calls.clear()
        self.failure=True
        archive=Reports(self.client(),ttl=0).year(2025)
        self.assertEqual(archive["cacheMode"],"archive")
        self.assertEqual(archive["fetchedAt"],first["fetchedAt"])
        self.assertEqual(archive["items"],first["items"])
        self.assertEqual(self.calls,[])
        with self.assertRaises(FeedError):
            Reports(self.client(),ttl=0).year(2025,force=True)
        self.assertEqual(Reports(self.client(),ttl=0).year(2025)["items"],first["items"])

    def test_loan_review_only_scoped_month_no_ids_or_unrelated_purchases(self):
        self.accounts=[account("secret-cash",formatted_account="12-4567-1234567-00",
                              connection={"name":"Westpac"},name="Example cash"),
                       account("secret-loan",formatted_account="12-4567-1234567-01",
                              connection={"name":"Westpac"},type="LOAN",name="Example Loan")]
        self.transactions=[
            txn("hidden-id","secret-cash",-120,type="TRANSFER",description="To 12-4567-1234567-01",date="2026-09-18T12:00:00+12:00"),
            txn("hidden-mirror","secret-loan",120,type="TRANSFER",description="Loan payment",date="2026-09-18T12:00:00+12:00"),
            txn("hidden-store","secret-cash",-5,description="Not relevant",date="2026-09-19T12:00:00+12:00"),
            txn("hidden-prev","secret-loan",200,date="2026-08-19T12:00:00+12:00")]
        Reports(self.client(),ttl=0).year(2026)
        self.calls.clear()
        result=Reports(self.client()).loan_review(2026,9)
        self.assertEqual(self.calls,[])
        self.assertEqual(len(result["rows"]),2)
        self.assertEqual({r["amount"] for r in result["rows"]},{-120,120})
        self.assertEqual(len(result["accounts"]),2)
        payload=json.dumps(result)
        for forbidden in ("secret-cash","secret-loan","hidden-id","hidden-mirror","12-4567-1234567-01","Not relevant"):
            self.assertNotIn(forbidden,payload)
        full=Reports(self.client()).loan_review(2026,9,all_rows=True)
        self.assertEqual(self.calls,[])
        self.assertEqual(len(full["rows"]),3)
        self.assertEqual(len({r["record"] for r in full["rows"]}),3)
        self.assertIn("Not relevant",json.dumps(full))
        for forbidden in ("secret-cash","secret-loan","hidden-id","hidden-mirror","12-4567-1234567-01"):
            self.assertNotIn(forbidden,json.dumps(full))



    def test_historical_http_remains_private_and_store_not_served(self):
        reports=Reports(self.client(),ttl=0)
        reports.year(2025)
        self.calls.clear()
        site=Path(self.folder.name,"site");site.mkdir()
        server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(reports,site,"https://private.example"))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base=f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(base+"/api/expenses?year=2025") as response:
                payload=json.load(response)
                self.assertEqual(payload["cacheMode"],"archive")
                self.assertIn("no-store",response.headers["Cache-Control"])
                self.assertNotIn("_account",json.dumps(payload))
            self.assertEqual(self.calls,[])
            with urlopen(base+"/api/expenses?year=2025&loan_review=7") as response:
                review=json.load(response)
                self.assertEqual(review["month"],7)
                self.assertIn("no-store",response.headers["Cache-Control"])
            self.assertEqual(self.calls,[])
            with urlopen(base+"/api/expenses?year=2025&record_review=7") as response:
                full=json.load(response)
                self.assertEqual(full["month"],7)
                self.assertIn("no-store",response.headers["Cache-Control"])
                self.assertTrue(all(row.get("record") for row in full["rows"]))
            self.assertEqual(self.calls,[])
            with urlopen(base+"/api/expenses?year=2025&account_review=1") as response:
                balances=json.load(response)
                self.assertIn("no-store",response.headers["Cache-Control"])
                self.assertEqual(len(balances["accounts"]),2)
            self.assertEqual(self.calls,[("accounts",None)])
            self.calls.clear()
            for path,headers,expected in [("/api/expenses?year=2025&account_review=1",{"Sec-Fetch-Site":"cross-site"},403),
                    ("/api/expenses?year=2025&account_review=1&record_review=7",{},400),
                    ("/api/expenses?year=2025&record_review=7",{"Sec-Fetch-Site":"cross-site"},403),
                    ("/api/expenses?year=2025&card_review=7&record_review=7",{},400),
                    ("/api/expenses?year=2025&loan_review=13",{},400),
                    ("/api/expenses?year=2025&loan_review=7",{"Sec-Fetch-Site":"cross-site"},403),
                    ("/history.sqlite3",{},404),("/../history.sqlite3",{},404),
                    ("/api/expenses?year=2025",{"Sec-Fetch-Site":"cross-site"},403)]:
                with self.assertRaises(HTTPError) as failure:
                    urlopen(Request(base+path,headers=headers))
                self.assertEqual(failure.exception.code,expected)
        finally:
            server.shutdown();server.server_close();thread.join()

    def test_new_accounts_invalidate_old_year_and_manual_full_refresh(self):
        reports=Reports(self.client(),ttl=0)
        reports.year(2025);reports.year(2026)
        self.accounts.append(account("c",refreshed={"transactions":"2026-12-22T01:00:00Z"}))
        self.transactions.append(txn("new","c",-3,date="2025-08-01T12:00:00+12:00"))
        result=reports.year(2026)
        self.assertEqual(result["cacheMode"],"full")
        changed=reports.year(2025)
        self.assertEqual(changed["accounts"],3)
        self.assertEqual(sum(t["amount"] for t in changed["items"]),28)
        self.assertEqual(reports.year(2025,force=True)["cacheMode"],"full")
        self.assertEqual(reports.year(2026)["cacheMode"],"incremental")
        self.assertEqual(Reports(self.client("different-scope"),ttl=0).year(2025)["cacheMode"],"full")

    def test_rollover_reloads_unsealed_month_and_preserves_correction(self):
        Reports(self.client(),ttl=0).year(2026)
        self.time=datetime(2027,2,2,12,tzinfo=NZ)
        for a in self.accounts:
            a["refreshed"]["transactions"]="2027-02-02T01:00:00Z"
        self.transactions[3]["amount"]=-45
        updated=Reports(self.client(),ttl=0).year(2026)
        self.assertEqual(updated["historicalThrough"],"2026-12-31")
        self.assertEqual(updated["cacheMode"],"incremental")
        self.assertEqual(next(t["amount"] for t in updated["items"] if t["date"]=="2026-12-18"),45)
        self.calls.clear()
        self.assertEqual(Reports(self.client(),ttl=0).year(2026)["cacheMode"],"archive")
        self.assertEqual(self.calls,[])

    def test_month_close_has_posting_grace(self):
        Reports(self.client(),ttl=0).year(2026)
        self.time=datetime(2027,1,2,12,tzinfo=NZ)
        for a in self.accounts:
            a["refreshed"]["transactions"]="2027-01-02T01:00:00Z"
        interim=Reports(self.client(),ttl=0).year(2026)
        self.assertEqual(interim["historicalThrough"],"2026-11-30")
        self.time=datetime(2027,1,7,12,tzinfo=NZ)
        for a in self.accounts:
            a["refreshed"]["transactions"]="2027-01-07T01:00:00Z"
        final=Reports(self.client(),ttl=0).year(2026)
        self.assertEqual(final["historicalThrough"],"2026-12-31")
        self.assertEqual(Reports(self.client(),ttl=0).year(2026)["cacheMode"],"archive")

    def test_unsynced_account_does_not_freeze_incomplete_history(self):
        self.accounts[0]["refreshed"]={}
        first=Reports(self.client(),ttl=0).year(2026)
        self.assertIsNone(first["historicalThrough"])
        self.accounts[0]["refreshed"]={"transactions":"2026-12-22T01:00:00Z"}
        again=Reports(self.client(),ttl=0).year(2026)
        self.assertEqual(again["cacheMode"],"full")
        self.assertEqual(again["historicalThrough"],"2026-11-30")


class Tests(unittest.TestCase):
    def test_goal_uses_only_posted_net_investment_after_reconciliation(self):
        aa=[account("cash"),account("foreign","USD"),account("linked",formatted_account="11-2222-3333333-01")]
        def item(key,amount,label,aid="cash",**kwargs):
            return txn(key,aid,amount,None,description=label,type="PAYMENT",**kwargs)
        data=[item("a",-400,"IBKR"),item("b",70,"Interactive Brokers"),
              item("c",-120,"KiwiSaver contribution"),item("d",10,"KiwiSaver withdrawal"),
              item("usd",-30,"IB LLC","foreign"),item("usd2",40,"IBKR","foreign"),
              item("e",-20,"IBKR fee"),item("f",1800,"Salary KiwiSaver contribution"),
              item("g",-50,"KiwiSaver"),item("h",-15,"Tiger Brokers"),
              item("i",-300,"IBKR",meta={"other_account":"11-2222-3333333-01"}),
              item("j",-23,"KiwiSaver contribution example"),item("k",23,"KiwiSaver contribution example refund")]
        report=normalized_expenses(aa,data+[data[0]],YEAR)
        self.assertEqual(report["investmentFlows"],[
            dict(date="2026-01-01",currency="NZD",amount=440),
            dict(date="2026-01-01",currency="USD",amount=-10)])
        self.assertEqual(report["investmentFlows"],normalized_expenses(aa,data[::-1],YEAR)["investmentFlows"])
        self.assertEqual(report["ibkrFlows"],[
            dict(date="2026-01-01",currency="NZD",amount=330),
            dict(date="2026-01-01",currency="USD",amount=-10)])
        self.assertEqual(report["ibkrFlows"],normalized_expenses(aa,data[::-1],YEAR)["ibkrFlows"])

    def test_voluntary_pension_cash_excludes_payroll_gains_and_rollovers(self):
        rows=[txn(str(i),"a",amount,None,type="PAYMENT",description=label)
              for i,(label,amount) in enumerate([
                  ("AustralianSuper contribution",-64),("AU Super withdrawal",13),
                  ("Superannuation employer contribution",-40),("KiwiSaver rollover contribution",-50),
                  ("IBKR capital gains",35),("IBKR dividends",15),("Super shop",-16)])]
        self.assertEqual(normalized_expenses([account("a")],rows,YEAR)["ibkrFlows"],[])
        self.assertEqual(normalized_expenses([account("a")],rows,YEAR)["investmentFlows"],
                         [dict(date="2026-01-01",currency="NZD",amount=51)])

    def test_calendar_boundary(self):
        bounds = date_range(YEAR)
        self.assertEqual(bounds["start"], "2025-12-31T23:59:59.999+13:00")
        self.assertEqual(bounds["end"], "2026-12-31T23:59:59.999+13:00")

    def test_merged_accounts_transfers_refunds_migration(self):
        aa = [account("a", formatted_account="12-4567-1234567-00"), account("b"), account("c","JPY")]
        a = txn("a1","a",-50)
        data = [a,a,txn("b1","b",-20,"Transport"),txn("old","b",-10),
                txn("new","b",-11,_migrated="old"),txn("boundary","a",-999,date="2025-12-31T10:59:59Z"),
                txn("refund","a",5,description="Purchase refund"),txn("income","b",200,"Salary"),
                txn("own","b",-100,meta={"other_account":"12-4567-1234567-00"}),
                txn("transfer","a",-500,type="TRANSFER"),txn("paid","a",-70,type="CREDIT CARD",description="Credit card payment"),
                txn("received","b",70,type="CREDIT CARD",description="Payment received"),
                txn("real","a",-70,"Dining"),txn("unknown","c",-250),txn("unclassified","a",-6,category=None)]
        result=normalized_expenses(aa,data,YEAR)
        self.assertAlmostEqual(sum(x["amount"] for x in result["items"] if "已剔除" not in x["category"]),157)
        self.assertEqual(result["accounts"],3)
        self.assertEqual(result["unsupportedAccounts"],1)
        self.assertEqual(result["excludedTransfers"],3)
        self.assertEqual(result["firstDate"],"2026-01-01")
        self.assertNotIn("_account",json.dumps(result))
        self.assertNotIn("12-4567",json.dumps(result))
        self.assertTrue(any(x["category"]=="未分类" for x in result["items"]))
        self.assertTrue(any(x["refund"] for x in result["items"]))

    def test_only_evidenced_card_repayment_and_invalid(self):
        aa=[account("a"),account("b")]
        data=[txn("first","a",-25),txn("credit","b",25,type="CREDIT CARD"),txn("unmatched","a",-30,type="CREDIT CARD")]
        items=normalized_expenses(aa,data,YEAR)["items"]
        self.assertEqual(sum(x["amount"] for x in items if "已剔除" not in x["category"]),55)
        for value in [float("nan"), True, "bad"]:
            with self.assertRaises(FeedError):
                normalized_expenses(aa,[txn("invalid","a",value)],YEAR)
        with self.assertRaises(FeedError):
            normalized_expenses(aa,[txn("bad","unknown",12)],YEAR)

    def test_cash_flow_big_categories_and_broker_funding(self):
        aa = [account("a", formatted_account="12-4567-1234567-00"), account("b","AUD")]
        data = [txn("salary","a",3100,"Salary",type="DIRECT CREDIT"),
                txn("rent","a",520,"Rental Income",type="DIRECT CREDIT"),
                txn("food","a",-80,"Groceries"),
                txn("shop","a",-20,"Shopping"),
                txn("refund","a",10,"Groceries",description="Purchase refund"),
                txn("ibkr","a",-500,"Investment transfers",description="Interactive Brokers LLC",type="PAYMENT"),
                txn("moomoo","b",-250,description="Moomoo NZ",type="PAYMENT"),
                txn("broker-return","a",40,description="IBKR withdrawal",type="DIRECT CREDIT"),
                txn("own","b",-99,meta={"other_account":"12-4567-1234567-00"},description="IBKR budget"),
                txn("internal","a",100,type="TRANSFER"),
                txn("mortgage","a",-900,"Mortgage",description="Home loan repayment",type="LOAN"),
                txn("tax","a",-25,"Tax",type="TAX"),
                txn("transfer","a",-60,"Transfers",description="Unresolved payee",type="PAYMENT"),
                txn("unknown","a",-9,category=None),
                txn("gift","a",21,"Unclassified",type="DIRECT CREDIT")]
        result = normalized_expenses(aa,data,YEAR)
        sums = {(r["category"],r["currency"]):r["amount"] for r in result["cashFlows"]}
        self.assertEqual(sums,{("salary","NZD"):3100,("rent","NZD"):520,("spend","NZD"):-100,
            ("invest","NZD"):-500,("invest","AUD"):-250,("broker_out","NZD"):40,
            ("loan","NZD"):-900,("tax","NZD"):-25,("transfer_out","NZD"):-60,
            ("unknown_out","NZD"):-9,("other_in","NZD"):21})
        self.assertEqual(sum(row["amount"] for row in result["items"] if row["category"] not in ("投资",) and "已剔除" not in row["category"]),1034)
        self.assertEqual({r["merchant"] for r in result["items"] if r["category"]=="投资"},{"Interactive Brokers LLC","Moomoo NZ","IBKR withdrawal"})
        self.assertTrue(all(set(row)=={"date","currency","category","amount"} for row in result["cashFlows"]))
        self.assertNotIn("IBKR",json.dumps(result["cashFlows"]))

    def test_property_rates_are_household_spend_not_general_tax(self):
        aa = [account("a")]
        data = [txn("rates","a",-50,"Rates",description="Mock council rates"),
                txn("council","a",-20,"Tax",description="Mock property rates",type="TAX"),
                txn("other-tax","a",-25,"Tax",description="Mock IRD income tax",type="TAX"),
                txn("ins","a",-60,"Insurance",description="Mock insurance"),
                txn("other","a",-9,category=None,description="Mock unknown expense"),
                txn("broker","a",-100,"Rates",description="IBKR investment transfer")]
        result=normalized_expenses(aa,data,YEAR)
        totals={r["category"]:r["amount"] for r in result["cashFlows"]}
        self.assertEqual(totals,{"spend":-130,"tax":-25,"unknown_out":-9,"invest":-100})
        original={r["merchant"]:r["amount"] for r in result["items"]}
        self.assertEqual(original["Mock council rates"],50)
        self.assertEqual(original["Mock insurance"],60)

    def test_refinance_drawdown_loan_ledger_and_mortgage_reference(self):
        # Fake identifiers only; no owner data in tests or source.
        aa=[account("cash",formatted_account="12-4567-1234567-00"),account("loan",type="LOAN",formatted_account="76543210-4321")]
        data=[txn("salary","cash",1000,"Salary",type="DIRECT CREDIT"),
            txn("draw","cash",100000,"Loan Drawdown",description="Loan drawdown"),
            txn("refi","cash",-100000,"Transfers",description="76543210-4321",type="PAYMENT"),
            txn("loan-credit","loan",100000,"Loan repayment",description="Payment received"),
            txn("loan-charge","loan",-600,"Loan interest",type="INTEREST"),
            txn("normal","cash",-200,"Transfers",description="Payment 76543210-4321",type="PAYMENT"),
            txn("normal-mirror","loan",200,"Transfer",type="TRANSFER"),
            txn("external","cash",-125,category=None,description="45678901-2345",type="PAYMENT"),
            txn("lookalike","cash",-15,"Groceries",description="45678901-23456"),
            txn("groceries","cash",-30)]
        report=normalized_expenses(aa,data,YEAR,configured_refs("45678901-2345"))
        totals={r["category"]:r["amount"] for r in report["cashFlows"]}
        self.assertEqual(totals,{"salary":1000,"loan":-325,"spend":-45})
        self.assertEqual(report["excludedFinancing"],5)
        self.assertEqual(report["matchedMortgageReferences"],1)
        self.assertEqual(report["excludedLoanDrawdowns"],1)
        self.assertEqual(sum(r["amount"] for r in report["items"] if "已剔除" not in r["category"]),370)
        self.assertEqual(sum(r["category"]=="房贷及贷款还款" for r in report["items"]),2)
        # Matched actual reference is not returned in either aggregation or row label.
        self.assertNotIn("76543210-4321",json.dumps(report))
        self.assertNotIn('"merchant": "45678901-2345"',json.dumps(report))
        with self.assertRaises(FeedError):configured_refs("not a reference")

    def test_loan_category_does_not_override_own_account_or_unverified_transfer(self):
        # Synthetic cross-bank and same-bank cases, not the owner's transactions.
        aa=[account("cash",connection={"name":"Westpac"},formatted_account="12-3456-7890123-00"),
            account("savings",connection={"name":"Westpac"},formatted_account="12-3456-7890124-00"),
            account("anz",connection={"name":"ANZ"},formatted_account="01-2345-7654321-00"),
            account("loan",connection={"name":"Westpac"},type="LOAN",formatted_account="76543210-4321")]
        data=[
            txn("wrong","cash",-620,"Mortgage",description="Online transfer",type="LOAN",
                meta={"other_account":"12-3456-7890124-00"}),
            txn("credit","savings",620,"Transfers",description="Own transfer",type="DIRECT CREDIT"),
            txn("weak","cash",-380,"Mortgage",description="Online bank transfer",type="PAYMENT"),
            txn("paired","cash",-170,"Home loan",description="Transfer to ANZ",type="PAYMENT"),
            txn("paired-credit","anz",170,"Transfers",description="Westpac transfer",type="DIRECT CREDIT"),
            txn("known","cash",-210,"Transfers",description="Online transfer",type="TRANSFER",
                meta={"other_account":"76543210-4321"}),
            txn("loan-mirror","loan",210,description="Payment received",type="TRANSFER"),
            txn("explicit","cash",-85,"Mortgage",description="Home loan repayment",type="LOAN"),
            txn("broker","cash",-47,"Transfers",description="Interactive Brokers",type="TRANSFER"),
            txn("spend","cash",-29,"Groceries",description="Example shop"),
        ]
        report=normalized_expenses(aa,data,YEAR)
        totals={r["category"]:r["amount"] for r in report["cashFlows"]}
        self.assertEqual(totals,{"loan":-295,"invest":-47,"spend":-29,"transfer_out":-380})
        loans=[r for r in report["items"] if r["category"]=="房贷及贷款还款"]
        self.assertEqual({r["loanEvidence"] for r in loans},{"linked_loan","explicit_loan"})
        self.assertEqual({r["sourceBank"] for r in loans},{"westpac"})
        self.assertEqual(sum(r["amount"] for r in loans),295)
        self.assertNotIn("76543210-4321",json.dumps(report))
        self.assertEqual(report["matchedInternalPairs"],2)

    def test_duplicate_connections_are_order_independent_and_keep_real_repeats(self):
        aa=[account("a",formatted_account="12-3456-7890123-00"),
            account("b",formatted_account="12-3456-7890123-00")]
        data=[txn("duplicate","b",-28),txn("original","a",-28),txn("second","a",-28)]
        for rows in (data,list(reversed(data))):
            result=normalized_expenses(aa,rows,YEAR)
            self.assertEqual(result["cashFlows"],[{"date":"2026-01-01","category":"spend","currency":"NZD","amount":-56}])
            self.assertEqual(len(result["items"]),2)

    def test_ambiguous_drawdown_does_not_suppress_real_repayments(self):
        aa=[account("cash")]
        data=[txn("draw","cash",100,"Loan drawdown",description="Loan drawdown"),
              txn("one","cash",-100,"Mortgage",description="Home loan repayment",type="LOAN"),
              txn("two","cash",-100,"Mortgage",description="Home loan repayment",type="LOAN")]
        report=normalized_expenses(aa,data,YEAR)
        self.assertEqual(report["excludedFinancing"],1)
        self.assertEqual(report["cashFlows"],[{"date":"2026-01-01","category":"loan","currency":"NZD","amount":-200}])

    def test_internal_account_reconciliation_across_banks_and_year_boundary(self):
        aa=[account("w",connection={"name":"Westpac"},formatted_account="12-4567-1234567-00"),
            account("a",connection={"name":"ANZ"},formatted_account="01-2345-7654321-00"),
            account("wise",connection={"name":"Wise"}),
            account("foreign","AUD",connection={"name":"Wise"})]
        data=[txn("w-a","w",-300,"Transfers",description="Transfer to ANZ",type="PAYMENT"),
              txn("a-w","a",300,"Transfers",description="Westpac transfer",type="DIRECT CREDIT"),
              txn("w-wise","w",-250,"Transfers",description="WISE top-up",type="PAYMENT"),
              txn("wise-w","wise",250,category=None,description="Added money from Westpac",type="DIRECT CREDIT"),
              txn("fx-debit","wise",-100,"Transfers",description="Transfer to own foreign account",type="PAYMENT",meta={"conversion":{"amount":90,"currency":"AUD"}}),
              txn("fx-credit","foreign",90,"Transfers",description="Transfer from own account",type="DIRECT CREDIT"),
              txn("old","w",-120,date="2025-12-31T23:00:00+13:00",description="Own account transfer",type="PAYMENT",meta={"other_account":"01-2345-7654321-00"}),
              txn("new","a",120,category=None,description="Credit",type="DIRECT CREDIT"),
              txn("salary","w",800,"Salary",description="Westpac employer",type="DIRECT CREDIT"),
              txn("shop","wise",-30,"Groceries",type="EFTPOS"),
              txn("broker","a",-40,"Transfers",description="IBKR",type="PAYMENT")]
        result=normalized_expenses(aa,data,YEAR)
        self.assertEqual(result["cashFlows"],[
            {"date":"2026-01-01","currency":"NZD","category":"invest","amount":-40},
            {"date":"2026-01-01","currency":"NZD","category":"salary","amount":800},
            {"date":"2026-01-01","currency":"NZD","category":"spend","amount":-30}])
        self.assertEqual(result["matchedInternalPairs"],4)
        self.assertEqual(result["matchedWisePairs"],2)
        self.assertEqual(sum(r["amount"] for r in result["items"] if r["category"]!="投资" and "已剔除" not in r["category"]),30)
        self.assertNotIn("01-2345-7654321-00",json.dumps(result))

    def test_new_account_sync_one_leg_then_both_and_force_refresh(self):
        class Client(Akahu):
            def __init__(self):self.sync=0
            def get(self,name,query=None):
                accounts=[account("w",connection={"name":"Westpac"}),account("wise",connection={"name":"Wise"})]
                if name=="accounts":
                    return {"items":accounts[:1] if self.sync==0 else accounts}
                data=[txn("salary","w",500,"Salary",type="DIRECT CREDIT")]
                if self.sync:
                    data.append(txn("debit","w",-300,category=None,description="WISE",type="PAYMENT"))
                if self.sync>=2:
                    data.append(txn("credit","wise",300,category=None,description="Added money",type="DIRECT CREDIT"))
                return {"items":data,"cursor":{"next":None}}
        client=Client();cache=Reports(client)
        self.assertEqual(cache.year(YEAR)["accounts"],1)
        client.sync=1
        self.assertEqual(cache.year(YEAR)["accounts"],1)
        partial=cache.year(YEAR,force=True)
        self.assertEqual(partial["accounts"],2)
        self.assertEqual({r["category"]:r["amount"] for r in partial["cashFlows"]},{"salary":500,"transfer_out":-300})
        self.assertEqual([r["category"] for r in partial["items"]],["内部转账（已剔除）"])
        client.sync=2
        complete=cache.year(YEAR,force=True)
        self.assertEqual(complete["cashFlows"],[{"date":"2026-01-01","category":"salary","currency":"NZD","amount":500}])
        self.assertEqual(complete["matchedWisePairs"],1)

    def test_wise_topup_credit_excluded_even_when_counterpart_not_synced(self):
        aa=[account("cash",connection={"name":"Westpac"}),account("wallet",connection={"name":"Wise"})]
        funding=txn("funding","cash",-47,category=None,description="1234Wise internet bill payment",type="PAYMENT")
        topup=txn("topup","wallet",47,category=None,description="Topped up account",type="CREDIT")
        salary=txn("pay","cash",810,"Salary",type="DIRECT CREDIT",description="Example payroll")
        real_income=txn("external","wallet",62,category=None,type="CREDIT",description="External customer payment")
        purchase=txn("purchase","wallet",-12,"Groceries",description="Example Food")
        for debits in ([],[funding]):
            with self.subTest(paired=bool(debits)):
                report=normalized_expenses(aa,[topup,salary,real_income,purchase,*debits],YEAR)
                self.assertEqual({(r["merchant"],r["amount"]) for r in report["incomeItems"]},
                                 {("Example payroll",810),("External customer payment",62)})
                flows={r["category"]:r["amount"] for r in report["cashFlows"]}
                self.assertEqual(flows["other_in"],62)
                self.assertEqual(flows["salary"],810)
                self.assertEqual(flows["spend"],-12)
                self.assertNotIn("unknown_out",flows)
                self.assertEqual(report["matchedWisePairs"],int(bool(debits)))
                if debits:
                    self.assertNotIn("transfer_in",flows)
                    self.assertNotIn("transfer_out",flows)
                else:
                    self.assertEqual(flows["transfer_in"],47)

    def test_topup_label_is_provider_and_direction_specific(self):
        aa=[account("cash",connection={"name":"ANZ"}),account("wallet",connection={"name":"Wise"})]
        data=[txn("external","cash",77,category=None,description="Topped up account",type="CREDIT"),
              txn("real","wallet",55,category=None,description="Topped up account refund from customer",type="CREDIT"),
              txn("wide","wallet",95,category=None,description="Added money",type="CREDIT"),
              txn("case","wallet",36,category=None,description="TOPPED UP ACCOUNT",type="CREDIT"),
              txn("fee","wallet",-7,"Fees",description="Top-up fee",type="FEE")]
        report=normalized_expenses(aa,data,YEAR)
        self.assertIn(("Topped up account",77),{(r["merchant"],r["amount"]) for r in report["incomeItems"]})
        self.assertFalse(any(r["amount"] in (95,36) for r in report["incomeItems"]))
        self.assertTrue(any(r["amount"]==7 for r in report["items"]))

    def test_does_not_guess_ambiguous_or_unrelated_equal_amounts(self):
        aa=[account("w",connection={"name":"Westpac"}),account("a",connection={"name":"ANZ"}),account("wise",connection={"name":"Wise"})]
        data=[txn("debit","w",-100,"Transfers",description="Transfer",type="PAYMENT"),
              txn("credit1","a",100,"Transfers",description="Transfer",type="DIRECT CREDIT"),
              txn("credit2","wise",100,"Transfers",description="Transfer",type="DIRECT CREDIT"),
              txn("buy","w",-50,"Groceries",type="EFTPOS"),
              txn("salary","a",50,"Salary",type="DIRECT CREDIT"),
              txn("fx-unproven","wise",-40,"Transfers",description="Transfer",type="PAYMENT")]
        result=normalized_expenses(aa,data,YEAR)
        self.assertEqual(result["matchedInternalPairs"],0)
        self.assertEqual(sum(r["amount"] for r in result["items"] if "已剔除" not in r["category"]),50)
        self.assertEqual({r["category"]:r["amount"] for r in result["cashFlows"]},
                         {"salary":50,"spend":-50,"transfer_out":-140,"transfer_in":200})

    def test_tiger_broker_original_text_unlabelled_refinance_duplicate_account(self):
        aa=[account("cash",formatted_account="12-4567-1234567-00"),
            account("cash2",formatted_account="12-4567-1234567-00")]
        data=[txn("tiger","cash",-800,"Transfers",description="Tiger Brokers NZ",type="PAYMENT"),
              txn("tiger-cn","cash",-200,"Transfers",description="老虎证券入金",type="PAYMENT"),
              txn("tiger-back","cash",100,description="Tiger Brokers withdrawal",type="DIRECT CREDIT"),
              txn("shop","cash",-50,description="Example Market 12345678"),
              txn("shop-dup","cash2",-50,description="Example Market 12345678"),
              txn("draw","cash",300000,category=None,description="Bank settlement credit",type="DIRECT CREDIT"),
              txn("payout","cash",-300000,"Mortgage",description="Home loan payout",type="PAYMENT"),
              txn("salary","cash",6000,"Salary",type="DIRECT CREDIT")]
        result=normalized_expenses(aa,data,YEAR)
        totals={r["category"]:r["amount"] for r in result["cashFlows"]}
        self.assertEqual(totals,{"invest":-1000,"broker_out":100,"spend":-50,"salary":6000})
        invest=[r for r in result["items"] if r["category"]=="投资"]
        self.assertEqual({r["merchant"] for r in invest},{"Tiger Brokers NZ","老虎证券入金","Tiger Brokers withdrawal"})
        self.assertEqual([r["merchant"] for r in result["items"] if r["category"]=="Groceries"],["Example Market •••"])
        self.assertEqual(sum(r["category"]=="再融资（已剔除）" for r in result["items"]),2)

    def test_card_product_requires_issuer_card_type_and_known_name(self):
        aa=[account("a",connection={"name":"American Express"},type="CREDITCARD",name="Everyday"),
            account("w",connection={"name":"Westpac"},type="CREDIT CARD",name="Koru Platinum Mastercard"),
            account("nick",connection={"name":"Westpac"},type="CREDITCARD",name="Household"),
            account("other",connection={"name":"ANZ"},type="CREDITCARD",name="Platinum Visa"),
            account("saver",connection={"name":"Westpac"},type="SAVINGS",name="Platinum savings")]
        result=normalized_expenses(aa,[txn("txn"+a["_id"],a["_id"],-25) for a in aa],YEAR)
        self.assertEqual(result["cardAccounts"],{"amex":1,"platinum":1,"unclassifiedWestpac":1})
        self.assertEqual(sorted(r["card"] for r in result["items"]),["","","","amex","platinum"])

    def test_amex_and_westpac_platinum_repayments_not_double_counted(self):
        # Card purchases count once as spend; repaying Amex / Westpac Platinum
        # from a bank account is an internal transfer, never a second expense.
        aa=[account("bank",connection={"name":"Westpac"}),
            account("amex",connection={"name":"American Express"},type="CREDITCARD"),
            account("plat",connection={"name":"Westpac"},name="Westpac Platinum",type="CREDITCARD")]
        data=[txn("amex-buy","amex",-120,"Dining",description="Example Restaurant",type="CREDIT CARD"),
              txn("plat-buy","plat",-80,"Groceries",description="Example Market",type="CREDIT CARD"),
              txn("amex-pay","bank",-120,"Transfers",description="AMEX payment",type="PAYMENT"),
              txn("amex-recv","amex",120,category=None,description="Payment received - thank you",type="CREDIT CARD"),
              txn("plat-pay","bank",-80,"Transfers",description="Westpac Platinum",type="PAYMENT"),
              txn("plat-recv","plat",80,category=None,description="Payment received",type="CREDIT CARD")]
        result=normalized_expenses(aa,data,YEAR)
        totals={r["category"]:r["amount"] for r in result["cashFlows"]}
        self.assertEqual(totals,{"spend":-200})
        spend=[r for r in result["items"] if r["category"] in ("Dining","Groceries")]
        self.assertEqual(sum(r["amount"] for r in spend),200)
        self.assertEqual({r["card"] for r in spend},{"amex","platinum"})
        excluded=[r for r in result["items"] if r["category"]=="内部转账（已剔除）"]
        self.assertEqual({r["merchant"] for r in excluded},{"AMEX payment","Westpac Platinum"})

    def test_revolving_credit_transaction_account_keeps_salary_spending_and_fixed_repayment(self):
        branch="12-1234-1234567-"
        aa=[account("revolve",type="LOAN",name="Choices Everyday Floating",connection={"name":"Westpac"},formatted_account=branch+"00"),
            account("fixed",type="LOAN",name="Choices Fixed",connection={"name":"Westpac"},formatted_account=branch+"01"),
            account("saver",type="SAVINGS",name="Example Saver",connection={"name":"Westpac"},formatted_account=branch+"02")]
        data=[
            txn("pay","revolve",4321,"Salary",description="Example salaries",type="DIRECT CREDIT"),
            txn("grocer","revolve",-31.25,"Groceries",description="Example market",type="EFTPOS"),
            txn("dca","revolve",-750,category=None,description="IBKR auto payment",type="STANDING ORDER"),
            txn("regular","revolve",-945,"Mortgage",description="Loan repayment",type="FEE"),
            txn("mirror","fixed",945,category=None,description="Loan repayment",type="LOAN"),
            txn("interest","fixed",-380,category=None,description="Interest",type="INTEREST"),
            txn("int2","revolve",-4,category=None,description="Interest",type="INTEREST"),
            txn("save-move","saver",-12456,category=None,description="TO "+branch+"00",type="TRANSFER",date="2026-03-01T10:00:00+13:00"),
            txn("cash-receipt","revolve",12456,category=None,description="FROM "+branch+"02",type="TRANSFER",date="2026-03-01T10:00:00+13:00"),
            txn("principal","revolve",-12456,category=None,description="LOAN DRAWDOW N",type="TRANSFER",meta={"other_account":branch+"01"},date="2026-03-02T10:00:00+13:00"),
            txn("contrib","fixed",12456,category=None,description="CONTRIBUTION",type="TRANSFER",meta={"other_account":branch+"00"},date="2026-03-02T10:00:00+13:00"),
            txn("round-trip-out","revolve",-93000,category=None,description="TO "+branch+"02",type="TRANSFER",date="2026-04-01T10:00:00+13:00"),
            txn("round-trip-in","saver",93000,category=None,description="FROM "+branch+"00",type="TRANSFER",date="2026-04-01T10:00:00+13:00"),
            txn("round-trip-back","saver",-93000,category=None,description="TO "+branch+"00",type="TRANSFER",date="2026-04-01T11:00:00+13:00"),
            txn("round-trip-back-in","revolve",93000,category=None,description="FROM "+branch+"02",type="TRANSFER",date="2026-04-01T11:00:00+13:00")]
        report=normalized_expenses(aa,data,YEAR,configured_refs(branch+"00"))
        totals={}
        for r in report["cashFlows"]:
            totals[r["category"]]=totals.get(r["category"],0)+r["amount"]
        self.assertEqual(totals,{"salary":4321,"spend":-35.25,"invest":-750,"loan":-13401})
        self.assertEqual(sum(r["amount"] for r in report["items"] if r["category"]=="房贷及贷款还款"),13401)
        self.assertEqual(report["excludedFinancing"],3,"only installment ledger entries excluded")
        self.assertEqual(sum(r["amount"] for r in report["items"] if r["category"]=="内部转账（已剔除）"),198456)

    def test_refinance_settlement_net_of_fees_and_solicitor_balance_not_income(self):
        aa=[account("old",connection={"name":"ANZ"}),
            account("revolve",type="LOAN",name="Choices Everyday",connection={"name":"Westpac"})]
        data=[txn("payout","old",-410000,"Mortgage",description="Home loan payout",type="LOAN"),
              txn("settlement","old",412300,category=None,description="SETTLEMENT PROCEEDS",type="TRANSFER"),
              txn("draw","revolve",-95000,category=None,description="LOAN DRAWDOW N",type="DEBIT"),
              txn("distribution","revolve",94550,category=None,description="Example LAW LIMITED Balance to C",type="DIRECT CREDIT"),
              txn("salary","revolve",3050,"Salary",description="Payroll",type="DIRECT CREDIT"),
              txn("rebate","revolve",420,category=None,description="Professional fee contribution",type="CREDIT")]
        result=normalized_expenses(aa,data,YEAR)
        self.assertEqual({r["category"]:r["amount"] for r in result["cashFlows"]},{"salary":3050,"other_in":420})
        self.assertEqual(result["excludedFinancing"],4)
        # Ambiguous distributions must not be automatically assigned.
        data.append(txn("other","revolve",94800,category=None,description="Another LAW LIMITED Balance to C",type="DIRECT CREDIT"))
        ambiguous=normalized_expenses(aa,data,YEAR)
        self.assertEqual(sum(r["amount"] for r in ambiguous["cashFlows"] if r["category"]=="other_in"),189770)

    def test_card_credit_outside_history_and_same_day_explicit_reversal(self):
        aa=[account("card",type="CREDITCARD",name="Westpac Platinum",connection={"name":"Westpac"}),
            account("cash",connection={"name":"Example Bank"})]
        data=[
            txn("prior-credit","card",27.12,category=None,description="Example Furniture Online",type="CREDIT CARD"),
            txn("cashback","card",8,category=None,description="Cashback Wednesday",type="CREDIT CARD"),
            txn("payment","card",30,category=None,description="Payment received",type="CREDIT CARD"),
            txn("debit","cash",-99,category=None,description="Example recipient",type="DEBIT"),
            txn("reversal","cash",99,category=None,description="Example recipient (Reversal)",type="CREDIT")]
        result=normalized_expenses(aa,data,YEAR)
        card=[r for r in result["items"] if r.get("card")=="platinum"]
        self.assertEqual({r["category"] for r in card},{"退款（已剔除）","信用卡返现及抵扣（已剔除）"})
        self.assertAlmostEqual(sum(r["amount"] for r in card),-35.12)
        self.assertFalse(any(r["date"]=="2026-01-01" and r["category"]=="unknown_out" for r in result["cashFlows"]))
        self.assertEqual(sum(r["category"]=="内部转账（已剔除）" for r in result["items"]),1)

    def test_private_account_balance_signs_missing_fields_and_duplicates(self):
        aa=[account("secret-account",name="Loan 123456789",type="LOAN",connection={"name":"Example Bank"},
                    formatted_account="12-4567-1234567-00",balance={"currency":"NZD","current":-4532.10,"limit":10000},
                    refreshed={"balance":"2026-12-21T00:01:00Z"},
                    meta={"loan_details":{"type":"TABLE","interest":{"rate":4.5,"type":"FIXED"},
                                          "repayment":{"frequency":"FORTNIGHTLY","next_amount":198.3}}}),
            account("other-secret",name="Card",type="CREDITCARD",balance={"currency":"NZD","current":-42.5}),
            account("third-secret",name="Duplicate",formatted_account="12-4567-1234567-00",balance={"currency":"NZD","current":-4532.10})]
        result=account_finance_snapshot(aa)
        loan=next(a for a in result["accounts"] if a["type"]=="LOAN")
        self.assertEqual(loan["current"],-4532.10)
        self.assertEqual(loan["loan"]["frequency"],"FORTNIGHTLY")
        self.assertEqual(loan["loan"]["nextRepayment"],198.3)
        self.assertIsNone(loan["available"])
        self.assertEqual(sum(bool(a["duplicateOf"]) for a in result["accounts"]),1)
        payload=json.dumps(result)
        for forbidden in ("secret-account","other-secret","third-secret","123456789","12-4567-1234567-00"):
            self.assertNotIn(forbidden,payload)

    def test_masked_card_transfer_matches_payment_and_numeric_broker_prefix(self):
        aa=[account("revolve",type="LOAN",name="Choices Everyday",connection={"name":"Westpac"}),
            account("card",type="CREDITCARD",name="Westpac Platinum",connection={"name":"Westpac"}),
            account("wise",name="Wise NZD",connection={"name":"Wise"})]
        data=[txn("charge","card",-86,"Groceries",description="Example Market",type="CREDIT CARD"),
              txn("pay","revolve",-86,category=None,description="TO ************1234 WBC INTERNET TRANSFER",type="DEBIT"),
              txn("credit","card",86,category=None,description="Payment received",type="CREDIT"),
              txn("broker","revolve",-540,category=None,description="1234moomoo WBC INTERNET BILL PAYMENT",type="PAYMENT"),
              txn("broker-withdraw","revolve",20,category=None,description="MOOMOO NZ CLIENT WD",type="DIRECT CREDIT"),
              txn("wise-transfer","revolve",-28,category=None,description="1234Wise WBC INTERNET BILL PAYMENT",type="PAYMENT")]
        report=normalized_expenses(aa,data,YEAR)
        totals={row["category"]:row["amount"] for row in report["cashFlows"]}
        self.assertEqual(totals,{"spend":-86,"invest":-540,"broker_out":20,"transfer_out":-28})
        self.assertEqual(sum(r["amount"] for r in report["items"] if r.get("card")=="platinum"),86)

    def test_wbc_generic_bill_payment_is_bank_transfer_not_internet_expense(self):
        aa=[account("wbc",connection={"name":"Westpac"})]
        data=[
            txn("generic","wbc",-60,"未分类",description="WBC BILL PAYMENT",type="PAYMENT"),
            txn("internet","wbc",-110,"Internet",description="Example payee WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("provider","wbc",-83,"Internet",description="Skinny WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("invest","wbc",-500,"Internet",description="IBKR WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("rates","wbc",-100,"Rates",description="Council rates WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("salary","wbc",900,"Salary",description="Salary WBC BILL PAYMENT",type="CREDIT"),
        ]
        result=normalized_expenses(aa,data,YEAR)
        totals={row["category"]:row["amount"] for row in result["cashFlows"]}
        self.assertEqual(totals,{"transfer_out":-170,"spend":-183,"invest":-500,"salary":900})
        transfers=[r for r in result["items"] if r["category"]=="银行转账（已剔除）"]
        self.assertEqual({r["merchant"] for r in transfers},{"WBC BILL PAYMENT","Example payee WBC INTERNET BILL PAYMENT"})
        self.assertEqual(sum(r["amount"] for r in transfers),170)

    def test_named_wbc_trade_invoice_is_consumption_not_generic_transfer(self):
        aa=[account("wbc",connection={"name":"Westpac"}),account("own",formatted_account="12-3456-1234567-00")]
        data=[
            txn("building","wbc",-912.34,None,description="4021Example Builders WBC INTERNET BILL PAYMENT 10:12-12345",type="PAYMENT"),
            txn("plumbing","wbc",-120,None,description="Mock Plumbers Limited WBC BILL PAYMENT",type="PAYMENT"),
            txn("classified","wbc",-30,"Home Improvement",description="Sample Electricians WBC BILL PAYMENT",type="PAYMENT"),
            txn("generic","wbc",-10,None,description="WBC BILL PAYMENT",type="PAYMENT"),
            txn("ambiguous","wbc",-20,None,description="Own savings builders WBC BILL PAYMENT",type="PAYMENT"),
            txn("transfer","wbc",-40,None,description="Example Builders WBC BILL PAYMENT",type="TRANSFER"),
            txn("linked","wbc",-50,None,description="Example Builders WBC BILL PAYMENT",type="PAYMENT",meta={"other_account":"12-3456-1234567-00"}),
            txn("mirror","own",50,"Transfers",description="Own account transfer",type="TRANSFER"),
        ]
        report=normalized_expenses(aa,data,YEAR)
        repair=[r for r in report["items"] if r["category"]=="房屋维修"]
        self.assertCountEqual([(r["merchant"],r["amount"]) for r in repair],[
            ("4021Example Builders WBC INTERNET BILL PAYMENT 10:12-12345",912.34),("Mock Plumbers Limited WBC BILL PAYMENT",120)])
        self.assertEqual(next(r["category"] for r in report["items"] if r["merchant"]=="Sample Electricians WBC BILL PAYMENT"),"Home Improvement")
        self.assertEqual(sum(r["amount"] for r in report["items"] if "已剔除" in r["category"]),120)
        self.assertEqual({r["category"]:r["amount"] for r in report["cashFlows"]},{"spend":-1062.34,"transfer_out":-30})

    def test_named_plumbing_purchases_correct_upstream_groups_once(self):
        aa=[account("wbc",connection={"name":"Westpac"})]
        data=[
            txn("raw","wbc",-12,"Internet",description="4021AB Plumbing WBC INTERNET BILL PAYMENT 10:12-12345",type="PAYMENT"),
            txn("merchant","wbc",-28,"Utilities",description="WBC BILL PAYMENT",type="PAYMENT",merchant={"name":"Mock Plumbing Limited"}),
            txn("payee","wbc",-15,None,description="WBC BILL PAYMENT",type="PAYMENT",meta={"payee_name":"Mock Plumbing Ltd."}),
            txn("card","wbc",-22,"Shopping",description="AB   PLUMBING"),
            txn("direct","wbc",-10,"Groceries",type="DIRECT DEBIT",payee={"name":"Mock Plumbing Services"}),
            txn("details","wbc",-13,None,meta={"particulars":"AB Plumbing"}),
        ]
        report=normalized_expenses(aa,data,YEAR)
        self.assertCountEqual([(r["category"],r["amount"]) for r in report["items"]],
                              [("房屋维修",abs(t["amount"])) for t in data])
        self.assertEqual([(r["category"],r["amount"]) for r in report["cashFlows"]],[("spend",-100)])
        self.assertEqual(report["excludedTransfers"],0)

    def test_combined_plumbing_and_gas_service_business_names_are_repairs(self):
        # Fictional merchant names modeled on publicly used plumbing/gas service
        # names; never private statement values, identities or account numbers.
        aa=[account("wbc",connection={"name":"Westpac"})]
        data=[
            txn("full","wbc",-12,"Gas services",description="4021Mock Coast Plumbing & Gas Services Ltd WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("merchant","wbc",-18,"Utilities",description="WBC BILL PAYMENT",type="PAYMENT",merchant={"name":"Example Plumbing and Gas Services Limited"}),
            txn("truncated","wbc",-10,None,description="Mock Plumbing & Gas Serv WBC BILL PAYMENT",type="PAYMENT"),
            txn("card","wbc",-20,"Shopping",description="Mock Plumbing & Gas"),
            txn("payee","wbc",-15,"Gas services",description="WBC BILL PAYMENT",type="PAYMENT",meta={"payee_name":"Example Plumbing & Gasfitting Ltd"}),
        ]
        result=normalized_expenses(aa,data,YEAR)
        self.assertCountEqual([(r["category"],r["amount"]) for r in result["items"]],
                              [("房屋维修",abs(t["amount"])) for t in data])
        self.assertEqual([(r["category"],r["amount"]) for r in result["cashFlows"]],[("spend",-75)])
        self.assertEqual(result["excludedTransfers"],0)

    def test_known_plumbing_merchant_uses_contains_not_statement_fullmatch(self):
        # Public named merchant, fabricated statements and amounts only.
        aa=[account("wbc",connection={"name":"Westpac"})]
        data=[
            txn("raw","wbc",-11,"Gas services",description="Payment to JG PLUMBING & GAS SERVICES LTD synthetic invoice WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("card","wbc",-13,"Shopping",description="WINDCAVE*JG PLUMBING AUCKLAND synthetic reference"),
            txn("merchant","wbc",-17,"Utilities",description="WBC BILL PAYMENT",type="PAYMENT",merchant={"name":"Card merchant: JG PLUMBING LIMITED AUCKLAND"}),
            txn("payee","wbc",-23,None,description="Payment to external merchant WBC BILL PAYMENT",type="PAYMENT",meta={"payee_name":"JG Plumbing and Gas Services Ltd - synthetic invoice"}),
        ]
        report=normalized_expenses(aa,data,YEAR)
        self.assertCountEqual([(r["category"],r["amount"]) for r in report["items"]],
                              [("房屋维修",abs(t["amount"])) for t in data])
        self.assertEqual([(r["category"],r["amount"]) for r in report["cashFlows"]],[("spend",-64)])
        self.assertEqual(report["excludedTransfers"],0)

    def test_known_merchant_contains_is_not_generic_plumbing_or_transfer_match(self):
        aa=[account("wbc",connection={"name":"Westpac"}),account("own",formatted_account="12-3456-1234567-00")]
        for name,kind,label,meta in [
            (None,"PAYMENT","JG Plumbing budget WBC BILL PAYMENT",{}),
            (None,"PAYMENT","JG Plumbing WBC BILL PAYMENT",{"other_account":"12-3456-1234567-00"}),
            (None,"TRANSFER","JG Plumbing WBC BILL PAYMENT",{}),
            (None,"PAYMENT","Internal transfer to JG Plumbing WBC BILL PAYMENT",{}),
            (None,"PAYMENT","JG Plumbing refund WBC BILL PAYMENT",{}),
            (None,"PAYMENT","JG Plumbing loan repayment WBC BILL PAYMENT",{}),
            ("Investments","EFTPOS","JG Plumbing INVESTMENT",{}),
            (None,"PAYMENT","WINDCAVE*Mock Plumbing AUCKLAND WBC BILL PAYMENT",{}),
            (None,"PAYMENT","WINDCAVE*XXJG Plumbing AUCKLAND WBC BILL PAYMENT",{}),
            (None,"PAYMENT","JG Plumbing Supplies WBC BILL PAYMENT",{}),
        ]:
            with self.subTest(label=label):
                report=normalized_expenses(aa,[txn("x","wbc",-10,name,description=label,type=kind,meta=meta)],YEAR)
                self.assertFalse(any(r["category"]=="房屋维修" for r in report["items"]))
    def test_combined_plumbing_name_does_not_override_gas_utilities_or_transfers(self):
        aa=[account("wbc",connection={"name":"Westpac"}),account("own",formatted_account="12-3456-1234567-00")]
        rows=[
            txn("utility","wbc",-8,"Gas services",description="Example Gas Services Ltd",type="DIRECT DEBIT"),
            txn("supply","wbc",-10,"Gas services",description="Example Plumbing & Gas Supplies",type="EFTPOS"),
            txn("internal","wbc",-20,"Utilities",description="Mock Plumbing & Gas Services WBC BILL PAYMENT",type="TRANSFER"),
            txn("linked","wbc",-25,None,description="Mock Plumbing & Gas Services WBC BILL PAYMENT",type="PAYMENT",meta={"other_account":"12-3456-1234567-00"}),
            txn("mirror","own",25,"Transfers",description="Own account transfer",type="TRANSFER"),
            txn("budget","wbc",-6,None,description="Own budget Plumbing & Gas Services WBC BILL PAYMENT",type="PAYMENT"),
        ]
        result=normalized_expenses(aa,rows,YEAR)
        self.assertFalse(any(r["category"]=="房屋维修" for r in result["items"]))
        self.assertEqual({r["category"]:r["amount"] for r in result["cashFlows"]},{"spend":-18,"transfer_out":-6})

    def test_plumber_evidence_preserves_ambiguous_and_protected_flows(self):
        aa=[account("wbc",connection={"name":"Westpac"}),account("own",formatted_account="12-3456-1234567-00")]
        for name,kind,label,meta in [
            ("Transfers","PAYMENT","WBC BILL PAYMENT",{}),("Home","TRANSFER","WBC BILL PAYMENT",{}),
            ("Home","PAYMENT","WBC BILL PAYMENT",{"other_account":"12-3456-1234567-00"}),
            ("Home","PAYMENT","WBC BILL PAYMENT",{"reference":"Internal transfer"}),
            ("Home","PAYMENT","WBC BILL PAYMENT",{"code":"Refund"}),
            ("Home","PAYMENT","Mortgage payment",{}),("Home","PAYMENT","IBKR WBC BILL PAYMENT",{}),
            ("Home","PAYMENT","Card repayment",{}),("Home","PAYMENT","Payment reversal",{}),
            ("Investments","EFTPOS","Mock investment",{}),("Rates","PAYMENT","WBC BILL PAYMENT",{}),
            ("Home","PAYMENT","Own account transfer",{}),("Home","PAYMENT","Loan drawdown",{})]:
            with self.subTest(label=label,kind=kind,name=name):
                row=txn("p","wbc",-18,name,type=kind,description=label,meta=meta)
                self.assertEqual(normalized_expenses(aa,[row],YEAR),
                                 normalized_expenses(aa,[dict(row,payee="AB Plumbing")],YEAR))
        for label in ("Plumbing","Budget for Plumbing","Own savings Plumbing","Mock Plumbing Supplies","Mock Plumbing refund"):
            row=txn("p","wbc",-18,None,type="PAYMENT",description=label+" WBC BILL PAYMENT",meta={"reference":"AB Plumbing"})
            self.assertEqual(normalized_expenses(aa,[row],YEAR)["items"][0]["category"],"银行转账（已剔除）")
        paid=txn("paid","wbc",-18,"Shopping",description="AB Plumbing")
        credit=txn("credit","wbc",18,"Shopping",description="AB Plumbing refund",type="CREDIT")
        report=normalized_expenses(aa,[paid,credit],YEAR)
        self.assertEqual(report["cashFlows"],[])
        self.assertTrue(all("已剔除" in r["category"] for r in report["items"]))

    def test_auckland_council_rate_is_spending_even_with_generic_bank_label(self):
        aa=[account("wbc",connection={"name":"Westpac"}),
            account("own",formatted_account="12-4567-1234567-00")]
        data=[
            txn("single","wbc",-70,"Tax",description="AUCKLAND COUNCIL RATE",type="TAX"),
            txn("bill","wbc",-80,"Internet",description="AUCKLAND COUNCIL RATE WBC INTERNET BILL PAYMENT",type="PAYMENT"),
            txn("merchant","wbc",-90,None,description="WBC BILL PAYMENT",merchant={"name":"Auckland Council Rate"},type="PAYMENT"),
            txn("tax","wbc",-25,"Tax",description="Mock IRD income tax",type="TAX"),
            txn("parking","wbc",-15,"Transport",description="Auckland Council Parking",type="EFTPOS"),
            txn("own","wbc",-60,"Transfers",description="Auckland Council Rate budget",meta={"other_account":"12-4567-1234567-00"},type="TRANSFER"),
            txn("mirror","own",60,"Transfers",description="Own account transfer",type="TRANSFER"),
        ]
        result=normalized_expenses(aa,data,YEAR)
        rates=[(r["merchant"],r["amount"]) for r in result["items"] if r["category"]=="Rates"]
        self.assertCountEqual(rates,[("AUCKLAND COUNCIL RATE",70),("AUCKLAND COUNCIL RATE WBC INTERNET BILL PAYMENT",80),("WBC BILL PAYMENT",90)])
        self.assertEqual({r["category"]:r["amount"] for r in result["cashFlows"]},{"spend":-255,"tax":-25})
        self.assertEqual(next(r["category"] for r in result["items"] if r["merchant"]=="Auckland Council Parking"),"Transport")
        self.assertTrue(any(r["category"]=="内部转账（已剔除）" and r["amount"]==60 for r in result["items"]))

    def test_local_government_category_is_council_rates_without_merchant_keyword(self):
        aa=[account("wbc",connection={"name":"Westpac"}),
            account("own",formatted_account="12-4567-1234567-00")]
        data=[
            txn("local","wbc",-100,"Local Government",description="AUCKLAND COUNCIL",type="PAYMENT"),
            txn("bill","wbc",-90,"LOCAL GOVERNMENT",description="WBC BILL PAYMENT",type="PAYMENT"),
            txn("tax","wbc",-25,"Tax",description="Mock IRD income tax",type="TAX"),
            txn("own","wbc",-60,"Local Government",description="Own account transfer",meta={"other_account":"12-4567-1234567-00"},type="TRANSFER"),
            txn("mirror","own",60,"Transfers",description="Own account transfer",type="TRANSFER"),
        ]
        result=normalized_expenses(aa,data,YEAR)
        rates=[(r["merchant"],r["amount"]) for r in result["items"] if r["category"]=="Rates"]
        self.assertCountEqual(rates,[("AUCKLAND COUNCIL",100),("WBC BILL PAYMENT",90)])
        self.assertEqual({r["category"]:r["amount"] for r in result["cashFlows"]},{"spend":-190,"tax":-25})
        self.assertTrue(any(r["category"]=="内部转账（已剔除）" and r["amount"]==60 for r in result["items"]))

    def test_explicit_dining_merchants_fix_unclassified_but_keep_other_transactions(self):
        aa=[account("wbc",connection={"name":"Westpac"})]
        data=[
            txn("dash","wbc",-30,None,description="DOORDASH* MOCK ORDER",type="CREDIT CARD"),
            txn("restaurant","wbc",-40,None,description="Example Restaurant",type="EFTPOS"),
            txn("enriched","wbc",-25,None,description="Example purchase",merchant={"name":"Example Cafe"},type="EFTPOS"),
            txn("takeaway","wbc",-15,None,description="Mock TAKEAWAYS",type="EFTPOS"),
            txn("known","wbc",-20,"Dining",description="Example Dining",type="EFTPOS"),
            txn("groceries","wbc",-50,"Groceries",description="DOORDASH grocery order",type="EFTPOS"),
            txn("unknown","wbc",-5,None,description="Example merchant",type="EFTPOS"),
            txn("internet","wbc",-7,None,description="Example Internet Cafe",merchant={"name":"Example Cafe"},type="EFTPOS"),
            txn("trip","wbc",-8,None,description="UBER TRIP",type="EFTPOS"),
            txn("transfer","wbc",-60,None,description="WBC INTERNET BILL PAYMENT Restaurant",type="PAYMENT"),
            txn("salary","wbc",900,None,description="Restaurant SALARY",type="CREDIT"),
        ]
        result=normalized_expenses(aa,data,YEAR)
        totals={row["category"]:row["amount"] for row in result["cashFlows"]}
        self.assertEqual(totals,{"spend":-180,"unknown_out":-20,"transfer_out":-60,"salary":900})
        dining=[r for r in result["items"] if r["category"]=="Dining"]
        self.assertEqual(sum(r["amount"] for r in dining),130)
        self.assertEqual({r["merchant"] for r in dining},{"DOORDASH* MOCK ORDER","Example Restaurant","Example purchase","Mock TAKEAWAYS","Example Dining"})
        self.assertEqual(sum(r["amount"] for r in result["items"] if r["category"]=="Groceries"),50)
        self.assertEqual(sum(r["amount"] for r in result["items"] if r["category"]=="未分类"),20)

    def test_grocery_merchants_override_mislabelled_purchases_without_changing_original_text(self):
        aa=[account("card",connection={"name":"American Express"},type="CREDITCARD"),
            account("own",connection={"name":"Westpac"},formatted_account="11-2222-3333333-01")]
        data=[
            txn("foodie","card",-12.34,"Artisan goods",description="WINDCAVE*FOODIE ASIAN S",type="CREDIT CARD"),
            txn("merchant","card",-23.45,None,description="EXAMPLE PAYMENT TERMINAL",merchant={"name":"Foodie Asian Supermarket"},type="CREDIT CARD"),
            txn("yi","card",-19,None,description="YI CART",type="CREDIT CARD"),
            txn("pak","card",-31,"Shopping",description="PAK'N SAVE EXAMPLE",type="EFTPOS"),
            txn("details","card",-22,None,description="EXAMPLE POS",meta={"particulars":"Example Supermarket"},type="EFTPOS"),
            txn("category","card",-11,"Supermarkets",description="Example purchase",type="EFTPOS"),
            txn("fuel","card",-9,"Fuel",description="WOOLWORTHS FUEL",type="EFTPOS"),
            txn("restaurant","card",-8,"Dining",description="NEW WORLD RESTAURANT",type="CREDIT CARD"),
            txn("transfer","card",-60,None,description="FOODIE ASIAN transfer",type="TRANSFER",meta={"other_account":"11-2222-3333333-01"}),
            txn("refund","card",2,None,description="Foodie Asian refund",type="CREDIT CARD"),
            txn("unknown","card",-5,None,description="WINDCAVE*EXAMPLE",type="CREDIT CARD"),
        ]
        result=normalized_expenses(aa,data,YEAR);rows=result["items"]
        grocery={r["merchant"]:r["amount"] for r in rows if r["category"]=="Groceries"}
        self.assertEqual(grocery,{"WINDCAVE*FOODIE ASIAN S":12.34,"EXAMPLE PAYMENT TERMINAL":23.45,"YI CART":19.0,"PAK'N SAVE EXAMPLE":31.0,"EXAMPLE POS":22.0,"Example purchase":11.0})
        self.assertTrue(any(r["category"]=="Fuel" and r["amount"]==9 for r in rows))
        self.assertTrue(any(r["category"]=="Dining" and r["amount"]==8 for r in rows))
        self.assertTrue(any("已剔除" in r["category"] and r["amount"]==60 for r in rows))
        self.assertTrue(any(r["refund"] and "已剔除" in r["category"] for r in rows))
        self.assertTrue(any(r["category"]=="未分类" and r["amount"]==5 for r in rows))

    def test_verified_named_merchants_fix_generic_labels_without_touching_financial_flows(self):
        aa=[account("card",connection={"name":"Westpac"},type="CREDITCARD"),
            account("other",formatted_account="11-2222-3333333-01")]
        purchases=[
            ("YIMAI MART example terminal", "Shopping", "Groceries"),
            ("Example EFTPOS", None, "Groceries", {"name":"YiMai Mart"}),
            ("Jadetown Uyghur Cuis", None, "Dining"),
            ("OODLES CBD", "Unclassified", "Dining"),
            ("AROHA EATS", None, "Dining"),
            ("SMZ*SUMO SUSHI", None, "Dining"),
            ("GREENLANE MEDICAL SPEC", None, "Medical"),
            ("EFS POST LIMITED", None, "邮寄快递"),
            ("1234Chinz Logistics", "Transport services (not elsewhere classified)", "邮寄快递"),
            ("VTNZ example branch", "Transport services (not elsewhere classified)", "车辆相关"),
            ("PAYTR*OYUNFOR", None, "游戏"),
            ("APPLE.COM/BILL", "Electronic and appliance stores", "数字订阅与软件"),
            ("Village Green Seed Ltd", None, "园艺用品"),
            ("1234Wasters Recyclin", None, "家政清洁"),
            ("Auckland DutyFree", None, "日常购物"),
            ("TAOBAO", None, "日常购物"),
            ("TOURISM HOLDINGS", None, "旅游"),
        ]
        data=[txn(str(i),"card",-10,upstream,description=label,type="CREDIT CARD",**({"merchant":extra[0]} if extra else {}))
              for i,(label,upstream,_,*extra) in enumerate(purchases)]
        data.extend([
            txn("unknown","card",-11,None,description="Unknown company",type="CREDIT CARD"),
            txn("fuel","card",-12,"Fuel",description="YIMAI MART FUEL",type="CREDIT CARD"),
            txn("equipment","card",-13,None,description="Sumo Sushi equipment",type="EFTPOS"),
            txn("existing","card",-14," Medical services",description="VTNZ example",type="EFTPOS"),
            txn("ambiguous","card",-15,None,description="CHINZ LOGISTICS reimbursement",type="EFTPOS"),
            txn("own","card",-16,None,description="EFS POST transfer",type="TRANSFER",meta={"other_account":"11-2222-3333333-01"}),
            txn("mirror","other",16,"Transfers",description="Own account transfer",type="TRANSFER"),
            txn("refund","card",4,None,description="Oyunfor refund",type="CREDIT CARD",date="2026-01-05T10:00:00+13:00"),
            txn("broker","card",-17,None,description="IBKR payment",type="TRANSFER"),
        ])
        rows=normalized_expenses(aa,data,YEAR)["items"]
        categories={r["merchant"]:r["category"] for r in rows}
        for label,_,expected,*extra in purchases:
            self.assertEqual(categories[label],expected,label)
        self.assertEqual(categories["Unknown company"],"未分类")
        self.assertEqual(categories["YIMAI MART FUEL"],"Fuel")
        self.assertEqual(categories["Sumo Sushi equipment"],"未分类")
        self.assertEqual(categories["VTNZ example"]," Medical services")
        self.assertEqual(categories["CHINZ LOGISTICS reimbursement"],"未分类")
        self.assertIn("已剔除",categories["EFS POST transfer"])
        self.assertIn("已剔除",categories["Oyunfor refund"])
        self.assertEqual(categories["IBKR payment"],"投资")

    def test_atm_and_card_advance_principal_are_not_consumption_but_fee_is(self):
        aa=[account("cash",connection={"name":"Example Bank"}),
            account("card",connection={"name":"Westpac"},name="Westpac Platinum",type="CREDITCARD")]
        items=[
            txn("atm","cash",-84,category=None,type="ATM",description="Example airport cash machine"),
            txn("advance","card",-1700,category=None,type="CREDIT CARD",description="Example CASH ADVANCE"),
            txn("interest","card",-2.35,category=None,type="CREDIT CARD",description="CASH ADVANCE INTEREST"),
            txn("investment","cash",-500,category=None,type="TRANSFER",description="IB LLC")]
        result=normalized_expenses(aa,items,YEAR)
        excluded=[r for r in result["items"] if "已剔除" in r["category"]]
        self.assertEqual({r["amount"] for r in excluded},{84,1700})
        self.assertEqual({r["category"] for r in result["items"] if "已剔除" not in r["category"]},{"投资","银行费用及利息"})
        totals={r["category"]:r["amount"] for r in result["cashFlows"]}
        self.assertEqual(totals,{"invest":-500,"spend":-2.35,"transfer_out":-1784})
        self.assertEqual([r["amount"] for r in result["items"] if r.get("card")=="platinum"],[2.35])

    def test_card_credit_matching_merchant_offsets_expense_without_refund_word(self):
        aa=[account("cash",connection={"name":"Example Bank"}),
            account("amex",name="Example card",connection={"name":"American Express"},type="CREDITCARD")]
        items=[
            txn("hotel-charge","amex",-695.25,"Travel",description="HOTEL B.V. EXAMPLE",type="CREDIT CARD",date="2026-06-01T10:00:00+12:00"),
            txn("hotel-credit","amex",674.19,category=None,description="HOTEL BV EXAMPLE",type="CREDIT CARD",date="2026-06-10T10:00:00+12:00"),
            txn("bill-pay","cash",-75,"Transfers",description="AMEX payment",type="PAYMENT",date="2026-06-15T10:00:00+12:00"),
            txn("card-pay","amex",75,category=None,description="Payment received",type="CREDIT CARD",date="2026-06-15T10:00:00+12:00"),
            txn("explicit-credit","amex",3.50,category=None,description="Refund misc",type="CREDIT CARD",date="2026-06-20T10:00:00+12:00"),
            txn("ordinary-credit","cash",50,category=None,description="Example income",type="DIRECT CREDIT",date="2026-06-21T10:00:00+12:00")]
        result=normalized_expenses(aa,items,YEAR)
        card=[r for r in result["items"] if r.get("card")=="amex"]
        self.assertEqual(len(card),3)
        self.assertAlmostEqual(sum(r["amount"] for r in card if "已剔除" not in r["category"]),21.06)
        refund=next(r for r in card if r["amount"]==-674.19)
        self.assertTrue(refund["refund"])
        self.assertEqual(refund["category"],"退款（已剔除）")
        flows={(r["date"],r["category"]):r["amount"] for r in result["cashFlows"]}
        self.assertNotIn(("2026-06-10","spend"),flows)
        self.assertAlmostEqual(flows["2026-06-01","spend"],-21.06)
        self.assertNotIn(("2026-06-10","other_in"),flows)
        self.assertEqual(flows["2026-06-21","other_in"],50)
        review=loan_review_payload(aa,items,YEAR,6,amex_only=True)
        self.assertEqual(len(review["accounts"]),1)
        self.assertEqual(len(review["rows"]),4)
        self.assertEqual({r["bank"] for r in review["rows"]},{"amex"})
        self.assertAlmostEqual(sum(r["amount"] for r in review["rows"]),57.44)



    def test_refund_pairs_exclude_fully_refunded_expenses_and_keep_unambiguous_partial(self):
        aa=[account("card",name="Amex",type="CREDITCARD",connection={"name":"American Express"}),account("cash")]
        def item(id_,amount,label,day,account_id="card"):
            return txn(id_,account_id,amount,"Shopping",description=label,
                       type="CREDIT CARD" if account_id=="card" else "EFTPOS",date=day+"T12:00:00+12:00")
        data=[item("full",-126,"Synthetic retailer","2026-03-01"),
              item("credit",126,"Synthetic retailer refund","2026-04-02"),
              item("partial",-100,"Synthetic hotel","2026-03-03"),
              item("partcredit",35,"Synthetic hotel","2026-04-03"),
              item("other",-70,"Other merchant","2026-04-03"),
              item("ambig1",-20,"Repeated merchant","2026-03-10"),
              item("ambig2",-20,"Repeated merchant","2026-03-11"),
              item("ambigcredit",20,"Repeated merchant refund","2026-04-05"),
              item("isolated",19,"Prior purchase refund","2026-04-06"),
              item("cash",-55,"Cash retailer","2026-04-10","cash"),
              item("cashrefund",55,"Cash retailer refund","2026-04-12","cash")]
        result=normalized_expenses(aa,list(reversed(data)),YEAR)
        spending=[r for r in result["items"] if "已剔除" not in r["category"]]
        self.assertEqual(sorted(r["amount"] for r in spending),[20,20,65,70])
        self.assertEqual(sum(r["amount"] for r in spending),175)
        self.assertEqual(len([r for r in result["items"] if r["refund"]]),5)
        cash=result["cashFlows"]
        self.assertEqual(sum(r["amount"] for r in cash),-175)
        self.assertTrue(all(r["amount"]<0 for r in cash))
        self.assertEqual(sum(r["amount"] for r in cash if r["date"].startswith("2026-03")),-105)
        self.assertEqual(sum(r["amount"] for r in cash if r["date"].startswith("2026-04")),-70)
        self.assertEqual(result["incomeItems"],[])
        self.assertEqual(result,normalized_expenses(aa,data,YEAR))

    def test_same_month_same_category_refund_nets_without_assigning_a_purchase(self):
        aa=[account("card",name="Example card",type="CREDITCARD",connection={"name":"American Express"})]
        def item(id_,amount,label,day,category="Travel"):
            return txn(id_,"card",amount,category,description=label,type="CREDIT CARD",
                       date=day+"T12:00:00+13:00")
        data=[item("a",-120,"Synthetic hotel","2026-03-01"),
              item("b",-90,"Synthetic hotel","2026-03-03"),
              item("ref",50,"Synthetic hotel refund","2026-03-05",None),
              item("c",-75,"Mixed merchant","2026-03-01","Shopping"),
              item("d",-80,"Mixed merchant","2026-03-03","Travel"),
              item("mix",30,"Mixed merchant refund","2026-03-05",None),
              item("e",-90,"Competing merchant","2026-03-10"),
              item("f",-80,"Competing merchant","2026-03-11"),
              item("r1",30,"Competing merchant refund","2026-03-12",None),
              item("r2",40,"Competing merchant refund","2026-03-13",None)]
        result=normalized_expenses(aa,data,YEAR)
        spending=[r for r in result["items"] if "已剔除" not in r["category"]]
        refunds=[r for r in spending if r["refund"]]
        self.assertEqual([(r["merchant"],r["amount"],r["category"]) for r in refunds],
                         [("Synthetic hotel refund",-50,"Travel")])
        self.assertCountEqual([r["amount"] for r in spending if r["merchant"]=="Synthetic hotel"],[120,90])
        self.assertEqual(sum(r["amount"] for r in spending),485)
        self.assertEqual(sum(r["amount"] for r in result["cashFlows"]),-485)
        self.assertEqual(result["incomeItems"],[])
        self.assertEqual(result,normalized_expenses(aa,list(reversed(data)),YEAR))

    def test_debit_card_positive_eftpos_is_refund_not_other_income(self):
        # Different synthetic account providers and no enriched merchant name.
        aa=[account("debit",type="CHECKING",connection={"name":"ANZ"}),
            account("second",type="CHECKING",connection={"name":"Westpac"})]
        def item(id_,amount,label,day,aid="debit",kind="EFTPOS",category=None,merchant=None):
            kwargs={"date":day+"T12:00:00+12:00","description":label,"type":kind,"category":category}
            if merchant:kwargs["merchant"]={"name":merchant}
            return txn(id_,aid,amount,**kwargs)
        data=[item("charge",-35.25,"Example market Card number: 1234 **** **** 5678","2025-02-02",merchant="Example Market"),
              item("refund",35.25,"Example market","2025-02-03"),
              item("partial",-100,"Example books Card number: 1234 **** **** 5678","2025-03-01"),
              item("partialrefund",32,"Example books","2025-03-03"),
              item("unmatched",50,"Other retail","2025-04-01"),
              item("otherbank",14,"Sample shop","2025-04-01",aid="second"),
              item("actualincome",72,"Example market","2025-04-02",kind="DIRECT CREDIT"),
              item("salary",300,"Salary","2025-04-03",category={"name":"Salary"}),
              item("rent",90,"Rent","2025-04-04",category={"name":"Rent"}),
              item("anotherdebit",-20,"Sample shop","2025-04-01")]
        r=normalized_expenses(aa,data,2025)
        self.assertEqual(sorted(row["amount"] for row in r["incomeItems"]),[72,90,300])
        self.assertEqual(sum(row["refund"] for row in r["items"]),4)
        self.assertEqual(sum("已退款支出" in row["category"] for row in r["items"]),1)
        spending=[row for row in r["items"] if "已剔除" not in row["category"]]
        self.assertEqual(sorted(row["amount"] for row in spending),[20,68])
        self.assertFalse(any(row["category"] in ("spend","unknown_out") and row["amount"]>0 for row in r["cashFlows"]))
        self.assertEqual(r,normalized_expenses(aa,list(reversed(data)),2025))

    def test_pagination_full_and_repeat_cursor(self):
        class Fixture(Akahu):
            def __init__(self, repeat=False): self.calls=[]; self.repeat=repeat
            def get(self,name,query=None):
                self.calls.append((name,query))
                if name=="accounts":
                    return {"items":[account("a")]}
                if "cursor" not in query:
                    return {"items":[txn("a1","a",-10)],"cursor":{"next":"page2"}}
                return {"items":[txn("a2","a",-20)],"cursor":{"next":"page2" if self.repeat else None}}
        fixture=Fixture()
        result=fixture.report(YEAR)
        self.assertEqual(sum(x["amount"] for x in result["items"] if "已剔除" not in x["category"]),30)
        self.assertEqual(fixture.calls[2][1]["start"],fixture.calls[1][1]["start"])
        with self.assertRaises(FeedError):
            Fixture(True).report(YEAR)

    def test_cache_and_real_http_no_store_no_cors(self):
        class Client:
            calls=0
            def report(self,year):
                self.calls+=1
                return {"year":year,"items":[{"date":"2026-01-01","amount":9}]}
        client=Client()
        with tempfile.TemporaryDirectory() as folder:
            Path(folder,"index.html").write_text("safe")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(Reports(client),folder,"https://private.example"))
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            base=f"http://127.0.0.1:{server.server_port}"
            try:
                year=datetime.now(NZ).year
                for _ in range(2):
                    with urlopen(base+f"/api/expenses?year={year}") as response:
                        self.assertEqual(json.load(response)["year"],year)
                        self.assertIn("no-store",response.headers["Cache-Control"])
                        self.assertNotIn("Access-Control-Allow-Origin",response.headers)
                self.assertEqual(client.calls,1)
                with urlopen(base+f"/api/expenses?year={year-1}") as response:
                    self.assertEqual(json.load(response)["year"],year-1)
                with urlopen(base+f"/api/expenses?year={year}&refresh=1") as response:
                    self.assertEqual(json.load(response)["year"],year)
                with urlopen(base+f"/api/expenses?year={year-1}") as response:
                    self.assertEqual(json.load(response)["year"],year-1)
                self.assertEqual(client.calls,4,"manual refresh clears other year's cache")

                for url,headers,status in [(f"/api/expenses?year={year}",{"Origin":"https://evil.example"},403),
                                          (f"/api/expenses?year={year}",{"Sec-Fetch-Site":"cross-site"},403),
                                          ("/api/expenses?year=9999",{},400),(f"/api/expenses?year={year}&refresh=0",{},400),("/api/expenses?year=2025&year=2026",{},400)]:
                    with self.assertRaises(HTTPError) as failure:
                        urlopen(Request(base+url,headers=headers))
                    self.assertEqual(failure.exception.code,status)
                with urlopen(base+"/index.html") as response:
                    self.assertEqual(response.read(),b"safe")
            finally:
                server.shutdown();server.server_close();thread.join()

if __name__=="__main__": unittest.main()

class IncomeDetailTests(unittest.TestCase):
    def test_private_rent_exact_payer_and_bond_split_preserve_cash_and_details(self):
        payer="Mock Tenant"
        rule={"bank":"westpac","currency":"NZD","payer":hashlib.sha256(payer.casefold().encode()).hexdigest(),
              "from":"2026-02-01","bond":{"date":"2026-02-01","total":960,"amount":720}}
        token=base64.b64encode(json.dumps([rule]).encode()).decode()
        a=[account("private-cash",connection={"name":"Westpac"},formatted_account="12-1234-1234567-01"),
           account("private-own",connection={"name":"ANZ"},formatted_account="01-1234-1234567-01")]
        def t(id_,amount,day,text=payer,**kw):
            return txn(id_,"private-cash",amount,description=text,date=f"2026-{day}T12:00:00+13:00",type="PAYMENT",**kw)
        ts=[t("bond",960,"02-01"),t("rent",240,"02-08"),t("partial",140,"02-15"),
            txn("mislabelled","private-cash",105,description=payer,date="2026-02-16T12:00:00+13:00",type="TRANSFER"),
            t("nonmatch",240,"02-08","Mock Tenant Other"),t("before",99,"01-15"),
            t("wage",1200,"02-05","Mock Salary"),t("own",240,"02-19",meta={"other_account":"01-1234-1234567-01"}),
            t("debit",-30,"02-20","Mock Shop"),
            t("broker",33,"02-21","IBKR withdrawal")]
        report=normalized_expenses(a,ts,2026,rent_rules=configured_rents(token))
        sums={}
        for row in report["incomeItems"]:
            sums[row["category"]]=sums.get(row["category"],0)+row["amount"]
            self.assertNotIn("account",row)
            self.assertNotIn("id",row)
        self.assertEqual(sums,{"rent":725,"bond_in":720,"salary":1200,"other_in":339,"broker_out":33})
        for kind,v in sums.items():
            self.assertEqual(sum(x["amount"] for x in report["cashFlows"] if x["category"]==kind),v)
        self.assertFalse(any(x["merchant"]==payer and x["amount"]>0 for x in report["items"]))
        self.assertEqual(normalized_expenses(a,ts,2026)["incomeItems"][0]["category"],"broker_out")
        for bad in ("notbase64",base64.b64encode(b"[]bad").decode(),base64.b64encode(json.dumps([rule,rule]).encode()).decode()):
            with self.assertRaises(FeedError):configured_rents(bad)

    def test_historical_explicit_rent_and_unlabelled_recurring_credits_review(self):
        a=[account("cash",connection={"name":"Example Bank"})]
        rows=[txn("airbnb","cash",155,description="Payoneer Inc Airbnb Payou T mock",type="DIRECT CREDIT"),
              txn("bond","cash",300,description="Mock Room Bond",type="DIRECT CREDIT"),
              txn("stockbond","cash",50,description="Corporate bond interest",type="DIRECT CREDIT")]
        for idx,day in enumerate(("01","08","15")):
            rows.append(txn(f"repeat{idx}","cash",98 if idx==1 else 120,description="Mock regular payer",date=f"2026-02-{day}T12:00:00+13:00",type="PAYMENT"))
        report=normalized_expenses(a,rows,2026)
        values={}
        for row in report["cashFlows"]:values[row["category"]]=values.get(row["category"],0)+row["amount"]
        self.assertEqual(values,{"rent":155,"bond_in":300,"other_in":50,"recurring_in":338})
        self.assertEqual(sum(x["amount"] for x in report["incomeItems"]),sum(values.values()))

    def test_private_salary_and_self_transfer_labels_are_not_rent(self):
        a=[account("cash",connection={"name":"Example Bank"})]
        def rule(payer,category):return {"bank":"example bank".replace(" ",""),"currency":"NZD","payer":hashlib.sha256(payer.casefold().encode()).hexdigest(),"from":"2026-01-01","category":category}
        # Use a recognized institution key in the rule.
        a=[account("cash",connection={"name":"ANZ"})]
        rules=[{**rule("Mock employer","salary"),"bank":"anz"},{**rule("Mock owner","transfer_in"),"bank":"anz"}]
        ts=[txn("employer","cash",320,description="Mock employer",type="CREDIT"),
            txn("owner","cash",800,description="Mock owner",type="CREDIT")]
        result=normalized_expenses(a,ts,2026,rent_rules=configured_rents(base64.b64encode(json.dumps(rules).encode()).decode()))
        self.assertEqual({r["category"]:r["amount"] for r in result["cashFlows"]},{"salary":320,"transfer_in":800})
        self.assertEqual([r["category"] for r in result["incomeItems"]],["salary"])
