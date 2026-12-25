import json
import tempfile
import unittest
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path
from remote_install import config_with_route, verify_report, verify_expense_shell, ROUTE
from deploy import package
from expense_service import handler_for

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

    def test_stale_shell_keeps_exact_old_release_assets_after_atomic_switch(self):
        old, new = "a"*12, "b"*12
        with tempfile.TemporaryDirectory() as folder:
            releases = Path(folder)/"releases"
            for version in (old, new):
                release = releases/version
                assets = release/"assets"/version
                assets.mkdir(parents=True)
                (release/"expenses.html").write_text(
                    f'<meta name="release" content="{version}"><link href="./assets/{version}/expenses.css">'
                    f'<link href="./assets/{version}/styles.css"><script type="module" '
                    f'src="./assets/{version}/expenses.mjs"></script><div id="expenseFilter"></div><div id="cashFlowPie"></div>')
                (release/"release.json").write_text(json.dumps({"version":version}))
                (release/"sw.js").write_text("worker "+version)
                (assets/"expenses.css").write_text("/* CSS "+version+" */")
                (assets/"expenses.mjs").write_text('import "./expense-model.mjs"; // '+version)
                (assets/"expense-model.mjs").write_text("// model "+version)
                for name in ("styles.css","fx.mjs","parameters.mjs","plan.mjs","d3-charts.mjs","chart-interaction.mjs","model.mjs","tax.mjs","tax-data.mjs","investment.mjs"):
                    (assets/name).write_text("/* "+version+" */")
            # Asset retention must never expose another release's metadata,
            # arbitrary siblings, or any symlink to a private file.
            private = Path(folder)/"private.txt"
            private.write_text("private")
            (releases/old/"assets"/old/"leak.mjs").symlink_to(private)
            (releases/old/"assets"/old/"private.json").write_text("private")
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(None,releases/new,"https://private.example"))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                def get(path):
                    with urlopen(base+path) as result:
                        return result.status,result.headers["Content-Type"],result.headers["Cache-Control"],result.read()
                verify_expense_shell(get,new)
                with self.assertRaises(ValueError):
                    verify_expense_shell(get,old)
                # Cached old HTML can still load every old transitive import,
                # while ordinary navigation/relaunch must use the new shell.
                for version in (old,new):
                    for name in ("expenses.css","expenses.mjs","expense-model.mjs"):
                        with urlopen(base+f"/assets/{version}/{name}") as res:
                            self.assertEqual(res.read(),(releases/version/"assets"/version/name).read_bytes())
                            self.assertIn("immutable",res.headers["Cache-Control"])
                            self.assertIn("private",res.headers["Cache-Control"])
                            self.assertNotIn("text/html",res.headers["Content-Type"])
                for path in ("/expenses.html","/release.json","/sw.js"):
                    request = Request(base+path,headers={"If-Modified-Since":"Wed, 31 Dec 2099 00:00:00 GMT"})
                    with urlopen(request) as res:
                        self.assertEqual(res.status,200)
                        self.assertEqual(res.read(),(releases/new/path.lstrip("/")).read_bytes())
                        self.assertIn("no-store",res.headers["Cache-Control"])
                for path in (f"/assets/{old}/leak.mjs",f"/assets/{old}/private.json",
                             f"/assets/{'c'*12}/expenses.mjs",f"/assets/{old}/missing.css"):
                    with self.assertRaises(HTTPError) as err:
                        urlopen(base+path)
                    self.assertEqual(err.exception.code,404)
                    self.assertIn("no-store",err.exception.headers["Cache-Control"])
            finally:
                server.shutdown();server.server_close();thread.join()

class PlanAcceptanceTests(unittest.TestCase):
    def test_read_only_plan_checks_revision_and_cache(self):
        from remote_install import verify_plan_response
        good=json.dumps({"revision":0,"settings":None,"actuals":{}}).encode()
        verify_plan_response(200,"application/json","private, no-store",good)
        for status,mime,cache,body in [(403,"application/json","no-store",good),
              (200,"text/html","no-store",good),(200,"application/json","max-age=60",good),
              (200,"application/json","no-store",b'{"revision":1,"settings":null,"actuals":{}}')]:
            with self.assertRaises(ValueError):verify_plan_response(status,mime,cache,body)

    def test_plan_version_response_requires_exact_lightweight_or_a_changed_document(self):
        from remote_install import verify_plan_version_response
        verify=lambda body,rev=2:verify_plan_version_response(200,"application/json","private, no-store",json.dumps(body).encode(),rev)
        self.assertIsNone(verify({"revision":2,"unchanged":True}))
        self.assertEqual(verify({"revision":3,"settings":{},"actuals":{}}),3)
        for value in [{"revision":2,"settings":{},"actuals":{}},{"revision":2,"unchanged":False},{"revision":2,"unchanged":1},{"revision":2,"unchanged":True,"actuals":{}}]:
            with self.assertRaises(ValueError):verify(value)
