"""No production settings: exercise SQLite durability, revision and private HTTP."""
import concurrent.futures
import json
import os
import tempfile
import threading
import unittest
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
                return response.status, response.getheader("Cache-Control"), json.loads(response.read())
            finally:
                conn.close()
        body = json.dumps({"revision": 0, "settings": fixture(), "actuals": {"2025": 1250}})
        good = {"Origin": origin, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
        try:
            self.assertEqual(request("GET", headers={"Origin": "https://other.example"})[0], 403)
            self.assertEqual(request("GET", path="/api/plan?unexpected=1")[0], 400)
            self.assertEqual(request("PUT", body, {"Content-Type": "application/json"})[0], 403)
            self.assertEqual(request("PUT", body, {**good, "Sec-Fetch-Site": "cross-site"})[0], 403)
            self.assertEqual(request("PUT", body, {**good, "Content-Type": "text/plain"})[0], 415)
            self.assertEqual(request("PUT", "x" * (PLAN_LIMIT + 1), good)[0], 413)
            self.assertEqual(request("PUT", "{invalid", good)[0], 400)
            self.assertEqual(request("PUT", body, good)[2], {"revision": 1})
            status, cache, value = request("GET")
            self.assertEqual(status, 200)
            self.assertIn("no-store", cache)
            self.assertEqual(value["actuals"], {"2025": 1250})
            stale = json.dumps({"revision": 0, "settings": fixture(), "actuals": {"2025": 999}})
            self.assertEqual(request("PUT", stale, good)[0], 409)
            self.assertEqual(request("GET")[2]["actuals"], {"2025": 1250})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
