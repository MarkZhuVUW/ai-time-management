import json
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer
from expense_service import Akahu, Reports, FeedError, NZ, date_range, normalized_expenses, handler_for, configured_refs

YEAR = 2026
def account(id_, currency="NZD", **kwargs):
    return {"_id": id_, "balance": {"currency": currency}, "attributes": ["TRANSACTIONS"],
            "status": "ACTIVE", "refreshed": {"transactions": "2026-12-04T00:00:00Z"}, **kwargs}

def txn(id_, account_id, amount, name="Groceries", **kwargs):
    return {"_id": id_, "_account": account_id, "amount": amount, "description": "Example Market",
            "date": "2026-01-01T00:01:00+13:00", "type": "EFTPOS", "category": {"name": name}, **kwargs}

class Tests(unittest.TestCase):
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
        self.assertAlmostEqual(sum(x["amount"] for x in result["items"]),152)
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
        self.assertEqual(sum(x["amount"] for x in normalized_expenses(aa,data,YEAR)["items"]),55)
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
                txn("mortgage","a",-900,"Mortgage",type="LOAN"),
                txn("tax","a",-25,"Tax",type="TAX"),
                txn("transfer","a",-60,"Transfers",description="Unresolved payee",type="PAYMENT"),
                txn("unknown","a",-9,category=None),
                txn("gift","a",21,"Unclassified",type="DIRECT CREDIT")]
        result = normalized_expenses(aa,data,YEAR)
        sums = {(r["category"],r["currency"]):r["amount"] for r in result["cashFlows"]}
        self.assertEqual(sums,{("salary","NZD"):3100,("rent","NZD"):520,("spend","NZD"):-90,
            ("invest","NZD"):-500,("invest","AUD"):-250,("broker_out","NZD"):40,
            ("loan","NZD"):-900,("tax","NZD"):-25,("transfer_out","NZD"):-60,
            ("unknown_out","NZD"):-9,("other_in","NZD"):21})
        self.assertEqual(sum(row["amount"] for row in result["items"]),1024)
        self.assertTrue(all(set(row)=={"date","currency","category","amount"} for row in result["cashFlows"]))
        self.assertNotIn("IBKR",json.dumps(result["cashFlows"]))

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
        self.assertEqual(sum(r["amount"] for r in report["items"]),370)
        self.assertEqual(sum(r["category"]=="房贷及贷款还款" for r in report["items"]),2)
        # Matched actual reference is not returned in either aggregation or row label.
        self.assertNotIn("76543210-4321",json.dumps(report))
        self.assertNotIn('"merchant": "45678901-2345"',json.dumps(report))
        with self.assertRaises(FeedError):configured_refs("not a reference")

    def test_ambiguous_drawdown_does_not_suppress_real_repayments(self):
        aa=[account("cash")]
        data=[txn("draw","cash",100,"Loan drawdown",description="Loan drawdown"),
              txn("one","cash",-100,"Mortgage",type="LOAN"),
              txn("two","cash",-100,"Mortgage",type="LOAN")]
        report=normalized_expenses(aa,data,YEAR)
        self.assertEqual(report["excludedFinancing"],1)
        self.assertEqual(report["cashFlows"],[{"date":"2026-01-01","category":"loan","currency":"NZD","amount":-200}])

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
        self.assertEqual(sum(x["amount"] for x in result["items"]),30)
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
                for url,headers,status in [(f"/api/expenses?year={year}",{"Origin":"https://evil.example"},403),
                                          (f"/api/expenses?year={year}",{"Sec-Fetch-Site":"cross-site"},403),
                                          ("/api/expenses?year=9999",{},400),("/api/expenses?year=2025&year=2026",{},400)]:
                    with self.assertRaises(HTTPError) as failure:
                        urlopen(Request(base+url,headers=headers))
                    self.assertEqual(failure.exception.code,status)
                with urlopen(base+"/index.html") as response:
                    self.assertEqual(response.read(),b"safe")
            finally:
                server.shutdown();server.server_close();thread.join()

if __name__=="__main__": unittest.main()
