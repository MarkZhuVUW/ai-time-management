"""Unit tests for the per-account Flex registry (mocked FlexSync jobs).

No real account, token or network is involved: FlexSync is replaced with a
fake so the registry's own routing, capacity and worker behaviour are tested
in isolation.
"""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rad.risk import Rejected
from rad.tenant_flex import AccountFlex

ACCOUNT = "DU123"  # synthetic Paper-shaped id, not a real account


class FakeJob:
    instances = []

    def __init__(self, path, store):
        self.path = Path(path)
        self.store = store
        self.config = {}
        self.calls = []
        FakeJob.instances.append(self)

    def configure(self, account, token, query):
        self.calls.append(("configure", account))
        self.config = {"account": account}

    def status(self, account):
        return {"status": "configured", "account": account}

    def capability(self,account):
        self.calls.append(("capability",account))
        return "margin" if account=="U123" else "unverified"

    def retry(self, account):
        self.calls.append(("retry", account))

    def disable(self, account):
        self.calls.append(("disable", account))
        self.config = {}

    def run_work_once(self):
        self.calls.append(("run",))


class AccountFlexTests(unittest.TestCase):
    def setUp(self):
        FakeJob.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "flex"
        patcher = patch("rad.tenant_flex.FlexSync", FakeJob)
        patcher.start()
        self.addCleanup(patcher.stop)
        # validate() is a staticmethod on the real class; keep the real rules.
        from rad.flex_sync import FlexSync as RealFlexSync
        FakeJob.validate = staticmethod(RealFlexSync.validate)

    def registry(self):
        return AccountFlex(self.root, store=Mock())

    def test_status_retry_disable_without_configuration(self):
        registry = self.registry()
        self.assertEqual(registry.status(ACCOUNT), {"status": "not_configured"})
        with self.assertRaises(Rejected):
            registry.retry(ACCOUNT)
        registry.disable(ACCOUNT)  # no-op, must not raise

    def test_configure_routes_to_one_job_per_account(self):
        registry = self.registry()
        registry.configure(ACCOUNT, "synthetic-token-1", "12345")
        registry.configure(ACCOUNT, "synthetic-token-2", "12345")
        self.assertEqual(len(registry.jobs), 1)
        job = registry.jobs[ACCOUNT]
        self.assertEqual(job.calls, [("configure", ACCOUNT), ("configure", ACCOUNT)])
        self.assertEqual(registry.status(ACCOUNT)["status"], "configured")
        registry.retry(ACCOUNT)
        registry.disable(ACCOUNT)
        self.assertEqual(registry.jobs, {})
        self.assertEqual(registry.status(ACCOUNT), {"status": "not_configured"})

    def test_margin_capability_registry_exact_live_account(self):
        registry=self.registry()
        registry.configure("U123","synthetic-token-1","123")
        registry.configure("DU123","synthetic-token-2","123")
        self.assertEqual(registry.margin_capability("U123"),"margin")
        self.assertEqual(registry.margin_capability("U999"),"unverified")
        self.assertEqual(registry.margin_capability("DU123"),"unverified")
        registry.disable("U123")
        self.assertEqual(registry.margin_capability("U123"),"unverified")

    def test_invalid_account_and_token_are_rejected(self):
        registry = self.registry()
        with self.assertRaises(Rejected):
            registry.path("not-an-account")
        with self.assertRaises(Rejected):
            registry.configure(ACCOUNT, "bad token!", "12345")
        with self.assertRaises(Rejected):
            registry.configure(ACCOUNT, "synthetic-token", "not-digits")
        self.assertEqual(registry.jobs, {})

    def test_capacity_limit_rejects_new_accounts_but_not_existing(self):
        registry = self.registry()
        for i in range(64):
            registry.jobs[f"DU{i:07d}"] = FakeJob(self.root / f"{i}.json", Mock())
        with self.assertRaises(Rejected):
            registry.configure(ACCOUNT, "synthetic-token", "12345")
        existing = "DU" + "0" * 7
        registry.configure(existing, "synthetic-token", "12345")

    def test_worker_runs_each_job_and_survives_job_errors(self):
        registry = self.registry()
        registry.configure(ACCOUNT, "synthetic-token", "12345")
        broken = FakeJob(self.root / "broken.json", Mock())
        broken.run_work_once = Mock(side_effect=RuntimeError("synthetic"))
        registry.jobs["DU765"] = broken
        stop = threading.Event()
        stop.set()  # worker must exit immediately without running jobs
        registry.worker(stop)
        self.assertEqual(registry.jobs[ACCOUNT].calls, [("configure", ACCOUNT)])

        stop.clear()
        original_wait = stop.wait
        stop.wait = lambda timeout: True  # one pass, then stop
        try:
            registry.worker(stop)
        finally:
            stop.wait = original_wait
        self.assertIn(("run",), registry.jobs[ACCOUNT].calls)

    def test_start_returns_stop_event_that_ends_the_worker(self):
        registry = self.registry()
        entered = threading.Event()
        unrelated_stop = threading.Event()
        unrelated = threading.Thread(target=unrelated_stop.wait, daemon=True)
        unrelated.start()
        workers = []
        actual_worker = registry.worker

        def tracked_worker(stop):
            workers.append(threading.current_thread())
            entered.set()
            actual_worker(stop)

        try:
            with patch.object(registry, "worker", side_effect=tracked_worker):
                stop = registry.start()
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    self.assertEqual(len(workers), 1)
                    self.assertTrue(workers[0].is_alive())
                    self.assertTrue(workers[0].daemon)
                finally:
                    stop.set()
                    for worker in workers:
                        worker.join(timeout=5)
                self.assertFalse(workers[0].is_alive())
                # Other components legitimately have resident workers. This
                # registry's stop signal must not stop or join unrelated ones.
                self.assertTrue(unrelated.is_alive())
        finally:
            unrelated_stop.set()
            unrelated.join(timeout=5)



if __name__ == "__main__":
    unittest.main()
