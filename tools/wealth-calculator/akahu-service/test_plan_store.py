"""No production settings: exercise SQLite durability, revision and private HTTP."""
import concurrent.futures
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from expense_service import PLAN_LIMIT, PlanStore, handler_for


def fixture(start=2025):
    return {"kind": "wealth-calculator-backup", "version": 2,
            "parameters": {"start": start, "stock": 12345, "fiWorkYears": 8, "fiYears": 12},
            "baseline": None, "views": {"theme": "wuxia", "currency": "NZD"}, "baselineViews": None}


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "plan.sqlite3"
        self.plan = PlanStore(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_monthly_target_is_optional_positive_and_keeps_native_currency(self):
        settings=fixture()
        goal={"amount":175.25,"currency":"AUD"}
        settings["views"]["monthlyTarget"]=goal
        self.plan.write(0,settings,{})
        for invalid in (0,{},dict(goal,amount=-1),dict(goal,amount=True),dict(goal,amount=float("inf")),
                        dict(goal,currency="CHF"),dict(goal,extra=1)):
            settings["views"]["monthlyTarget"]=invalid
            with self.assertRaises(ValueError):
                self.plan.write(1,settings,{})
        self.assertEqual(PlanStore(self.path).read()["settings"]["views"]["monthlyTarget"],goal)
        settings["views"]["monthlyTarget"]=None
        self.assertEqual(self.plan.write(1,settings,{}),2)

    def test_durable_reopen_idempotent_and_conflict(self):
        self.assertEqual(self.plan.read(), {"revision": 0, "settings": None, "actuals": {}})
        self.assertEqual(self.plan.write(0, fixture(), {"2025": -400, "2026": 0}), 1)
        reopened = PlanStore(self.path)
        self.assertEqual(reopened.read(), {"revision": 1, "settings": fixture(), "actuals": {"2025": -400, "2026": 0}})
        self.assertEqual(reopened.write(0, fixture(), {"2025": -400, "2026": 0}), 1)
        self.assertIsNone(self.plan.write(0, fixture(2027), {}))
        self.assertEqual(self.plan.read()["settings"], fixture())
        self.assertEqual(reopened.write(1, fixture(2027), {"2025": -400}), 2)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertLess(self.path.stat().st_size, 1024 * 1024)

    def test_mixed_native_and_legacy_records_survive_base_currency_change(self):
        actuals = {"2025": 12000, "2026": {"amount": 10000, "currency": "AUD"},
                   "2027": {"amount": -3000, "currency": "RMB"}, "2028": {"amount": 0, "currency": "USD"}}
        settings = fixture()
        self.assertEqual(self.plan.write(0, settings, actuals), 1)
        settings["views"]["baseCurrency"] = "AUD"
        self.assertEqual(self.plan.write(1, settings, actuals), 2)
        self.assertEqual(PlanStore(self.path).read()["actuals"], actuals)
        for invalid in [{"amount": "1", "currency": "NZD"}, {"amount": 1, "currency": "JPY"},
                        {"amount": True, "currency": "NZD"}, {"amount": 1, "currency": []},
                        {"amount": 1, "currency": "AUD", "unexpected": 2}]:
            with self.assertRaises(ValueError):
                self.plan.write(2, settings, {"2025": invalid})
        self.assertEqual(self.plan.read()["revision"], 2)

    def test_simultaneous_edits_never_overwrite_unseen_revision(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            values = list(pool.map(lambda y: self.plan.write(0, fixture(y), {}), (2025, 2026)))
        self.assertEqual(values.count(1), 1)
        self.assertEqual(values.count(None), 1)
        self.assertEqual(self.plan.read()["revision"], 1)

    def test_validation_does_not_mutate_existing(self):
        self.plan.write(0, fixture(), {})
        for settings, actuals in [(fixture(1900), {}), (fixture(), {"2025": True}),
                                  (fixture(), {"notyear": 100}), (fixture(), {"2025": float("nan")}),
                                  ({**fixture(), "unexpected": "private string"}, {}),
                                  ({**fixture(), "views": {"currency": "JPY"}}, {})]:
            with self.assertRaises(ValueError):
                self.plan.write(1, settings, actuals)
            self.assertEqual(self.plan.read()["revision"], 1)

    def test_http_security_and_cache_bust(self):
        origin = "https://private.example"
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(None, self.tmp.name, origin, self.plan))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        def request(method, body=None, headers=None, path="/api/plan"):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                response = conn.getresponse()
                return response.status, response.getheader("Cache-Control"), json.loads(response.read()), response.getheader("X-Wealth-Plan-CSRF")
            finally:
                conn.close()
        body = json.dumps({"revision": 0, "settings": fixture(), "actuals": {"2025": 1250}})
        good = {"Origin": origin, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
        try:
            invalid = request("GET", headers={"Origin": "https://other.example"})
            self.assertEqual(invalid[0], 403)
            self.assertIsNone(invalid[3])
            challenge = request("GET", headers=good)[3]
            self.assertGreaterEqual(len(challenge), 32)
            self.assertEqual(request("PUT", body, good)[0], 403)
            good["X-Wealth-Plan-CSRF"] = challenge
            self.assertEqual(request("GET", path="/api/plan?unexpected=1")[0], 400)
            self.assertEqual(request("PUT", body, {"Content-Type": "application/json"})[0], 403)
            self.assertEqual(request("PUT", body, {**good, "Sec-Fetch-Site": "cross-site"})[0], 403)
            self.assertEqual(request("PUT", body, {**good, "Origin": "https://other.example"})[0], 403)
            self.assertEqual(request("PUT", body, {**good, "Origin": "null", "X-Wealth-Plan-CSRF": "a"*len(challenge)})[0], 403)
            self.assertEqual(request("PUT", body, {"Content-Type": "application/json", "X-Wealth-Plan-CSRF": challenge})[0], 403)
            self.assertEqual(request("PUT", body, {"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"})[0], 403)
            self.assertEqual(request("PUT", body, {**good, "Content-Type": "text/plain"})[0], 415)
            self.assertEqual(request("PUT", "x" * (PLAN_LIMIT + 1), good)[0], 413)
            self.assertEqual(request("PUT", "{invalid", good)[0], 400)
            self.assertEqual(request("PUT", body, good)[2], {"revision": 1})
            status, cache, value, _ = request("GET")
            self.assertEqual(status, 200)
            self.assertIn("no-store", cache)
            self.assertEqual(value["actuals"], {"2025": 1250})
            # Matching revision checks only the integer column. The full
            # document reader must not be called or returned.
            with patch.object(self.plan, "read", side_effect=AssertionError("unexpected full read")):
                status, cache, value, same_challenge = request("GET", headers={**good, "X-Wealth-Plan-Known-Revision": "1"})
                self.assertEqual(status, 200)
                self.assertIn("no-store", cache)
                self.assertEqual(value, {"revision": 1, "unchanged": True})
                self.assertEqual(same_challenge, challenge)
            self.assertEqual(request("GET", headers={**good, "X-Wealth-Plan-Known-Revision": "0"})[2]["actuals"], {"2025": 1250})
            self.assertEqual(request("GET", headers={**good, "X-Wealth-Plan-Known-Revision": "bad"})[0], 400)
            self.assertEqual(request("GET", headers={**good, "Origin": "https://other.example", "X-Wealth-Plan-Known-Revision": "1"})[0], 403)
            self.assertEqual(request("GET", headers={**good, "X-Wealth-Plan-Known-Revision": "9007199254740992"})[0], 400)
            stale = json.dumps({"revision": 0, "settings": fixture(), "actuals": {"2025": 999}})
            self.assertEqual(request("PUT", stale, good)[0], 409)
            self.assertEqual(request("GET")[2]["actuals"], {"2025": 1250})
            # A WebKit service worker's missing or null Origin is legitimate
            # only with its same-origin Fetch Metadata and actual challenge.
            next_doc = json.dumps({"revision": 1, "settings": fixture(), "actuals": {"2025": 1500}})
            worker = {k: v for k, v in good.items() if k != "Origin"}
            self.assertEqual(request("PUT", next_doc, worker)[2], {"revision": 2})
            self.assertEqual(request("PUT", json.dumps({"revision": 2, "settings": fixture(), "actuals": {"2025": 1600}}), {**worker, "Origin": "null"})[2], {"revision": 3})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
