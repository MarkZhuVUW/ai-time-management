import json
import tempfile
import unittest
from pathlib import Path
from remote_install import config_with_route, verify_report, ROUTE
from deploy import package

HOST="rad-trader.192-0-2-1.sslip.io"
class Deployment(unittest.TestCase):
    def test_route_only_exact_host_and_idempotent(self):
        base=HOST+" {\n  handle {\n    reverse_proxy 127.0.0.1:8787\n  }\n}\nother.example {\n respond 404\n}\n"
        changed=config_with_route(base,HOST,"10.0.0.2")
        self.assertEqual(changed.replace(ROUTE.replace("__ARM_SOURCE__","10.0.0.2"),""),base)
        self.assertEqual(config_with_route(changed,HOST,"10.0.0.2"),changed)
        self.assertIn("not remote_ip 10.0.0.2/32",changed)
        with self.assertRaises(ValueError):config_with_route(base,HOST,"8.8.8.8")
        self.assertIn("header_up -Cookie",changed)
        self.assertIn("header_up -Authorization",changed)
        for bad in (base+base,changed.replace("403","200"),base.replace(HOST,"wrong.example")):
            with self.assertRaises(ValueError):config_with_route(bad,HOST,"10.0.0.2")

    def test_live_verification_requires_nonempty_valid_data_and_no_store(self):
        sample={"year":2026,"accounts":2,"transactionAccounts":2,"items":[{"amount":12,"date":"2026-01-01","merchant":"Mock","category":"Mock","group":"","currency":"NZD","refund":False}]}
        body=json.dumps(sample).encode()
        verify_report(200,"application/json","private, no-store",body,2026)
        with self.assertRaises(ValueError):
            verify_report(200,"application/json","private, no-store",body,2026,require_cash=True)
        sample["cashFlows"]=[{"date":"2026-01-01","category":"invest","amount":-200,"currency":"NZD"}]
        verify_report(200,"application/json","private, no-store",json.dumps(sample).encode(),2026,require_cash=True)
        sample["cashFlows"][0]["merchant"]="must not leak"
        with self.assertRaises(ValueError):
            verify_report(200,"application/json","private, no-store",json.dumps(sample).encode(),2026,require_cash=True)

        for args in [(200,"application/json","public",body,2026),(200,"text/html","no-store",body,2026),
                     (200,"application/json","no-store",b'{}',2026), (401,"application/json","no-store",body,2026)]:
            with self.assertRaises(ValueError):verify_report(*args)

    def test_live_verification_accepts_actual_normalized_card_report(self):
        from expense_service import normalized_expenses
        from test_expense_service import account, txn
        accounts = [
            account("cash", connection={"name": "Example Bank"}),
            account("amex", name="Amex", type="CREDIT_CARD", connection={"name":"American Express"}),
            account("platinum", name="Westpac Platinum", type="CREDIT_CARD", connection={"name":"Westpac"}),
        ]
        txns = [
            txn("grocery", "cash", -23),
            txn("card1", "amex", -37),
            txn("card2", "platinum", -51),
            txn("funding", "cash", -100, description="IBKR deposit", type="PAYMENT"),
        ]
        sample = {"year": 2026, **normalized_expenses(accounts, txns, 2026)}
        self.assertEqual({row["card"] for row in sample["items"] if "card" in row},
                         {"", "amex", "platinum"})
        self.assertTrue(any("card" not in row for row in sample["items"]))
        def validate():
            verify_report(200, "application/json", "private, no-store",
                          json.dumps(sample).encode(), 2026, require_cash=True)
        validate()
        sample.update(cacheMode="archive",historicalThrough="2026-12-31")
        validate()
        for mode,through in (("archive","2026-11-30"),("private-id","2026-12-31"),("full","private account")):
            sample.update(cacheMode=mode,historicalThrough=through)
            with self.assertRaises(ValueError):
                validate()
        sample.update(cacheMode="incremental",historicalThrough="2026-11-30")
        validate()
        row = next(row for row in sample["items"] if row.get("card") == "amex")
        for bad in ("account-id", None, 1, {"name": "private"}):
            with self.subTest(bad=bad):
                row["card"] = bad
                with self.assertRaises(ValueError):
                    validate()
        row["card"] = "amex"
        row["private_account_id"] = "synthetic"
        with self.assertRaises(ValueError):
            validate()
        del row["private_account_id"]
        row["sourceBank"]="westpac"
        row["loanEvidence"]="linked_loan"
        validate()
        for field,bad in (("sourceBank","private-account-id"),("loanEvidence","arbitrary identifier")):
            old=row[field];row[field]=bad
            with self.assertRaises(ValueError):
                validate()
            row[field]=old
        validate()
        old=sample["cardAccounts"]["platinum"]
        sample["cardAccounts"]["platinum"]=-1
        with self.assertRaises(ValueError):
            validate()
        sample["cardAccounts"]["platinum"]=old
        validate()

    def test_stage_rejects_missing_private_or_unrelated_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);version="a"*12
            (root/"release.json").write_text(json.dumps({"version":version,"worker":"sw-"+version+".js"}))
            with self.assertRaises(ValueError):package(root)
            paths=["index.html","retirement.html","expenses.html","overview.html","sw.js","sw-"+version+".js","app.mjs",
                   f"assets/{version}/expenses.mjs",f"assets/{version}/expense-model.mjs",f"assets/{version}/expenses.css"]
            for name in paths:
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text("fixture")
            files,actual=package(root);self.assertEqual(actual,version);self.assertEqual(len(files),11)
            (root/"unexpected.json").write_text("fixture")
            with self.assertRaises(ValueError):package(root)
