from datetime import datetime
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from rad.risk import Rejected
from rad.strategy_runner import StrategyRunner
from rad.strategy_store import StrategyStore
from rad.us_calendar import NY


class PaperBroker:
    paper = True
    strategy_execution_enabled = True

    def __init__(self, clock):
        self.clock = clock
        self.rows = []
        self.trades = []
        self.contracts = {}
        self.positions = {}
        self.fail_submission = False
        self.cash = {"USD": {"settled": "1000", "balance": "1000", "fx_nzd": "1.5"}}
        self.max_order_nzd = "1500"
        self.ask = "10"
        self.submit_response = None
        self.contract_override = None
        self.cancelled = []

    def ready(self):
        return None

    def orders(self):
        return list(self.rows)

    def strategy_trades(self):
        if any(fill["conid"] not in self.contracts for fill in self.trades):
            raise Rejected("trade contract is not loaded")
        return list(self.trades)

    def snapshot(self):
        return {
            "timestamp": str(self.clock()),
            "positions": dict(self.positions),
            "open_orders": [row for row in self.rows if row["active"]],
            "cash": self.cash,
            "max_order_nzd": self.max_order_nzd,
        }

    def strategy_contract(self, symbol, currency):
        contract = self.contract_override or {
            "conid": "100", "symbol": symbol, "currency": currency,
            "listing_exchange": "NASDAQ.NMS",
        }
        self.contracts[contract["conid"]] = contract
        return dict(contract)

    def quote(self, conid):
        return {"ask": self.ask, "bid": self.ask, "timestamp": str(self.clock())}

    def submit_strategy_order(self, order):
        if self.fail_submission:
            raise Rejected("synthetic transport failure")
        if self.submit_response is not None:
            return self.submit_response
        self.rows.append({
            "id": "123", "status": "Submitted", "active": True, "ref": order["order_ref"],
            "symbol": order["symbol"], "side": order["side"], "quantity": str(order["quantity"]),
        })
        return [{"order_id": "123", "order_status": "Submitted"}]

    def cancel_strategy_order(self, order_id):
        self.cancelled.append(order_id)
        return {"msg": "Request was submitted"}


class StrategyRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = StrategyStore(Path(self.temp.name) / "strategies.sqlite3")
        self.scope = "paper-owner"
        self.strategy = self.store.create(
            self.scope, {"name": "Test", "symbol": "TEST", "allocated_capital": "1000"}
        )
        self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
        self.store.transition_strategy(self.scope, self.strategy["id"], "ENABLE")
        self.now = datetime(2026, 3, 2, 15, 32, tzinfo=NY).timestamp()
        self.broker = PaperBroker(lambda: self.now)
        self.runner = StrategyRunner(self.store, self.broker, self.scope, clock=lambda: self.now)

    def test_single_click_start_clears_global_halt_without_enabling_peers(self):
        peer = self.store.create(self.scope, {"name":"Peer","symbol":"TEST","allocated_capital":"500"})
        self.store.transition_strategy(self.scope, peer["id"], "ENABLE")
        self.runner.set_global_halt(True)
        self.runner.transition_strategy(self.strategy["id"], "START")
        self.assertFalse(self.store.control_state(self.scope)["global_halt"])
        statuses = {row["id"]:row["status"] for row in self.store.list(self.scope)}
        self.assertEqual(statuses, {self.strategy["id"]:"ENABLED", peer["id"]:"HALTED"})
        self.assertEqual(self.broker.rows, [])
        self.runner.transition_strategy(peer["id"], "START")
        self.assertTrue(all(row["status"]=="ENABLED" for row in self.store.list(self.scope)))

    def test_already_enabled_or_unknown_strategy_cannot_start(self):
        for sid in (self.strategy["id"], "unknown"):
            with self.subTest(sid=sid), self.assertRaises(Rejected):
                self.runner.transition_strategy(sid, "START")
        self.assertEqual(self.store.list(self.scope)[0]["status"], "ENABLED")
        self.assertEqual(self.broker.rows, [])

    def test_single_click_start_reconciliation_failure_keeps_stop(self):
        self.runner.set_global_halt(True)
        with patch.object(self.runner, "reconcile", return_value=False):
            with self.assertRaises(Rejected):
                self.runner.transition_strategy(self.strategy["id"], "START")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.store.list(self.scope)[0]["status"], "HALTED")
        self.assertEqual(self.broker.rows, [])

    def test_single_click_start_unknown_position_keeps_stop(self):
        self.runner.set_global_halt(True)
        self.broker.positions["100"] = "10"
        with self.assertRaises(Rejected):
            self.runner.transition_strategy(self.strategy["id"], "START")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.store.list(self.scope)[0]["status"], "HALTED")

    def test_fresh_disabled_strategy_can_start_after_verified_reconciliation(self):
        fresh = self.store.create("new-paper", {"name":"Test","symbol":"TEST","allocated_capital":"1000"})
        runner = StrategyRunner(self.store, self.broker, "new-paper", clock=lambda:self.now)
        self.assertTrue(self.store.control_state("new-paper")["global_halt"])
        runner.transition_strategy(fresh["id"], "START")
        self.assertFalse(self.store.control_state("new-paper")["global_halt"])
        self.assertEqual(self.store.list("new-paper")[0]["status"], "ENABLED")

    def test_submits_one_bounded_paper_entry_and_reconciles_it(self):
        self.runner.run_once()
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        self.assertEqual(order["status"], "ACCEPTED")
        self.assertEqual(order["side"], "BUY")
        self.assertLessEqual(order["quantity"] * 10.5, 1000)
        self.assertEqual(len(self.broker.rows), 1)

        self.runner.run_once()
        self.assertEqual(len(self.broker.rows), 1)

    def test_commission_alone_exceeds_allocation_even_with_no_quote(self):
        with patch.object(self.broker, "quote", side_effect=Rejected("No market data")) as quote:
            with self.assertRaisesRegex(Rejected, "超过可用现金/分配资本"):
                self.runner._pre_trade_check(self.strategy, "ENTRY", {"conid": "100"}, 10**9)
            quote.assert_not_called()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.store.list(self.scope)[0]["status"], "HALTED")
        self.assertEqual(self.broker.rows, [])

    def test_missing_quote_still_blocks_normal_order(self):
        with patch.object(self.broker, "quote", side_effect=Rejected("No market data")):
            with self.assertRaisesRegex(Rejected, "No market data"):
                self.runner._pre_trade_check(self.strategy, "ENTRY", {"conid": "100"}, 1)
        self.assertEqual(self.broker.rows, [])

    def test_uncertain_submission_is_halted_and_never_blindly_retried(self):
        self.broker.fail_submission = True
        self.runner.run_once()  # isolated per strategy; state assertions below
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        self.assertEqual(order["status"], "SUBMISSION_UNKNOWN")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

        self.assertEqual(self.store.control_state(self.scope)["halt_reason"], "submission_unknown")
        restarted = StrategyRunner(
            self.store, self.broker, self.scope, clock=lambda: self.now
        )
        self.assertFalse(restarted.reconcile())
        self.assertEqual(len(self.broker.rows), 0)

    def test_background_transient_read_retries_without_new_orders_or_permanent_halt(self):
        error = Rejected("synthetic callback timeout")
        error.code = "broker_callback_timeout"
        with patch.object(self.broker, "orders", side_effect=error):
            with self.assertRaises(Rejected):
                self.runner.run_once()
        self.assertTrue(self.runner.recovery_pending)
        self.assertFalse(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.broker.rows, [])
        # Reconnect during a closed trading window; no replay/new order occurs.
        with patch("rad.strategy_runner.window_state", return_value="CLOSED"):
            self.runner.run_once()
        self.assertFalse(self.runner.recovery_pending)
        self.assertEqual(self.store.list(self.scope)[0]["status"], "ENABLED")
        self.assertEqual(self.broker.rows, [])

    def test_background_transient_timeout_halts_after_bounded_grace(self):
        error = Rejected("timeout")
        error.code = "broker_upstream_unavailable"
        with patch.object(self.broker, "ready", side_effect=error):
            with self.assertRaises(Rejected):
                self.runner.run_once()
            self.now += self.runner._RECOVERY_GRACE_SECONDS
            with self.assertRaises(Rejected):
                self.runner.run_once()
            self.assertFalse(self.store.control_state(self.scope)["global_halt"])
            self.now += self.runner._PAPER_RECOVERY_GRACE_SECONDS - self.runner._RECOVERY_GRACE_SECONDS
            with self.assertRaises(Rejected):
                self.runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertFalse(self.runner.recovery_pending)
        self.assertEqual(self.broker.rows, [])

    def test_live_keeps_original_five_minute_fail_closed_grace(self):
        live = PaperBroker(lambda: self.now)
        live.paper = False
        live.execution_enabled = lambda mode: mode == "LIVE"
        runner = StrategyRunner(self.store, live, self.scope, clock=lambda: self.now, mode="LIVE")
        error = Rejected("timeout")
        error.code = "broker_upstream_unavailable"
        with patch.object(live, "ready", side_effect=error):
            with self.assertRaises(Rejected):
                runner.run_once()
            self.now += 300
            with self.assertRaises(Rejected):
                runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertFalse(runner.recovery_pending)
        self.assertEqual(live.rows, [])

    def test_verified_resident_paper_recovers_after_maintenance_without_replaying_entry(self):
        from rad.tenant import BoundBroker, TenantError
        broker = self.broker
        broker.account = "DU123"
        broker.execution_enabled = lambda mode: mode == "PAPER"
        broker.strategy_snapshot = broker.snapshot
        bound = BoundBroker(broker, Mock(), clock=lambda: self.now)
        bound.resident = bound.submitted = bound.verified_session = True
        bound.account = "DU123"
        runner = StrategyRunner(self.store, bound, self.scope, clock=lambda: self.now)
        # Actual tenant gate marks the already-authenticated account as lost.
        bound.lost_since = self.now
        for seconds in (0, 300, 3600):
            self.now = bound.lost_since + seconds
            with self.assertRaises(TenantError) as exc:
                runner.run_once()
            self.assertEqual(exc.exception.code, "broker_session_recovering")
            self.assertFalse(self.store.control_state(self.scope)["global_halt"])
            self.assertTrue(runner.recovery_pending)
            self.assertEqual(broker.rows, [])
        # Identity must be verified by the resident connection before recovery.
        bound._verified("DU123")
        runner.run_once()
        self.assertFalse(runner.recovery_pending)
        self.assertEqual(self.store.list(self.scope)[0]["status"], "ENABLED")
        self.assertEqual(broker.rows, [])
        # The next legitimate entry window can place exactly one synthetic order.
        self.now = datetime(2026, 3, 3, 15, 32, tzinfo=NY).timestamp()
        runner.run_once()
        runner.run_once()
        self.assertEqual(len(broker.rows), 1)

    def test_verified_paper_recovery_with_unresolved_order_remains_halted(self):
        from rad.tenant import BoundBroker, TenantError
        broker = self.broker
        broker.account = "DU123"
        broker.execution_enabled = lambda mode: mode == "PAPER"
        broker.strategy_snapshot = broker.snapshot
        bound = BoundBroker(broker, Mock(), clock=lambda: self.now)
        bound.resident = bound.submitted = bound.verified_session = True
        bound.account = "DU123"
        runner = StrategyRunner(self.store, bound, self.scope, clock=lambda: self.now)
        self.intent()
        bound.lost_since = self.now
        with self.assertRaises(TenantError):
            runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertFalse(runner.recovery_pending)
        self.assertEqual(broker.rows, [])
        bound._verified("DU123")
        runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(broker.rows, [])

    def test_manual_stop_during_paper_recovery_never_rearms(self):
        from rad.tenant import BoundBroker, TenantError
        broker = self.broker
        broker.account = "DU123"
        broker.execution_enabled = lambda mode: mode == "PAPER"
        broker.strategy_snapshot = broker.snapshot
        bound = BoundBroker(broker, Mock(), clock=lambda: self.now)
        bound.resident = bound.submitted = bound.verified_session = True
        bound.account = "DU123"
        runner = StrategyRunner(self.store, bound, self.scope, clock=lambda: self.now)
        bound.lost_since = self.now
        with self.assertRaises(TenantError):
            runner.run_once()
        self.assertTrue(runner.recovery_pending)
        with self.assertRaises(TenantError):
            runner.set_global_halt(True)
        self.assertEqual(self.store.control_state(self.scope)["halt_reason"], "manual_stop")
        bound._verified("DU123")
        runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.store.list(self.scope)[0]["status"], "HALTED")
        self.assertEqual(broker.rows, [])

    def test_resident_worker_restores_armed_paper_strategy_without_web_login(self):
        from rad.server import App
        from rad.tenant import BoundBroker, ResidentPool, Slot
        from threading import RLock, Event
        scope = "DU123"
        item = self.store.create(scope, {"name": "Background", "symbol": "TEST", "allocated_capital": "1000"})
        self.store.set_global_halt(scope, False, "RESUME PAPER STRATEGIES")
        self.store.transition_strategy(scope, item["id"], "ENABLE")
        broker = self.broker
        broker.account = scope
        broker.execution_enabled = lambda mode: mode == "PAPER"
        original_snapshot = broker.snapshot
        broker.snapshot = lambda: {**original_snapshot(), "authenticated": True}
        broker.strategy_snapshot = broker.snapshot
        broker.history_identity = lambda: scope
        broker.close = Mock()
        bridge = Mock()
        bridge.login.return_value = {"state": "awaiting_confirmation"}
        submitted = Event()
        original_submit = broker.submit_strategy_order
        def submit(order):
            result = original_submit(order)
            submitted.set()
            return result
        broker.submit_strategy_order = submit
        def target(restore=False):
            bound = BoundBroker(broker, bridge, clock=lambda: self.now)
            if restore:
                bound.account = scope
                bound.resident = bound.submitted = bound.verified_session = True
            app = App(SimpleNamespace(broker=bound, lock=RLock()), "synthetic", "https://example.test",
                      strategy_store=self.store)
            bound.on_verified = app.ensure_strategy_runner
            bound.on_close = app.stop_strategy_runner
            return app
        def runner_factory(store, bound, account, mode):
            return StrategyRunner(store, bound, account, clock=lambda: self.now, interval=.05, mode=mode)
        release = Mock()
        state = Path(self.temp.name) / "resident.json"
        self.now = datetime(2026, 3, 2, 14, 0, tzinfo=NY).timestamp()
        with patch("rad.server.StrategyRunner", side_effect=runner_factory):
            pool = ResidentPool([Slot("primary", target, release)], state,
                                clock=lambda: self.now, wall=lambda: self.now)
            pool.warm()
            token, _ = pool.start()
            with pool.access(token) as lease:
                lease.target.engine.broker.login({"paper": True})
                lease.target.engine.broker.snapshot()
                old = lease.target
                self.assertTrue(pool.lock_session(token))
            try:
                with self.assertRaises(PermissionError):
                    with pool.access(token):
                        pass
                self.assertIsNotNone(old.strategy_runner)
                self.assertEqual(broker.rows, [])
            finally:
                # Simulate web service exit, retaining the broker and private
                # resident ownership record, without a new website login.
                old.stop_strategy_runner()
            self.now = datetime(2026, 3, 2, 15, 32, tzinfo=NY).timestamp()
            restored = ResidentPool([Slot("primary", target, release, resume=lambda account: target(True))], state,
                                    clock=lambda: self.now, wall=lambda: self.now)
            stop = Mock()
            stop.is_set.side_effect = [False, True]
            stop.wait.return_value = True
            restored.worker(stop)  # the only activity is the server worker
            app = restored.parked.target
            try:
                self.assertTrue(submitted.wait(3), "background strategy did not enter scheduled window")
                with app.strategy_runner.serialized():
                    self.assertEqual(len(broker.rows), 1)
                    self.assertEqual(self.store.order_history(scope, item["id"])[0]["status"], "ACCEPTED")
                with self.assertRaises(Rejected):
                    restored.start()  # a guest still cannot inherit this session
                release.assert_not_called()
                bridge.login.assert_called_once()
            finally:
                app.stop_strategy_runner()

    def test_entry_cash_skip_is_reported_without_data_values(self):
        self.broker.cash["USD"]["settled"] = "0"
        with patch("rad.eventlog.event") as log:
            self.runner.run_once()
        log.assert_any_call("strategy_runner", outcome="entry_skipped",
                            stage="entry_cash", code="insufficient_cash_for_share")
        self.assertEqual(self.broker.rows, [])

    def test_transient_read_with_unresolved_order_still_halts(self):
        self.intent()
        error = Rejected("timeout")
        error.code = "broker_callback_timeout"
        with patch.object(self.broker, "orders", side_effect=error):
            with self.assertRaises(Rejected):
                self.runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertFalse(self.runner.recovery_pending)
        self.assertEqual(self.broker.rows, [])

    def test_reconciliation_records_safe_gateway_error_code(self):
        for code, expected in [("broker_disconnected", "broker_disconnected"),
                               ("gateway_api_read_only", "gateway_api_read_only"),
                               ("sdk_connect_failed", "broker_connection_failed"),
                               ("unrecognized", "reconciliation_error")]:
            with self.subTest(code=code):
                self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
                error = Rejected("synthetic sensitive detail")
                error.code = code
                with patch.object(self.broker, "ready", side_effect=error):
                    with self.assertRaises(Rejected):
                        self.runner.reconcile()
                control = self.store.control_state(self.scope)
                self.assertTrue(control["global_halt"])
                self.assertEqual(control["halt_reason"], expected)
                self.assertNotIn("synthetic sensitive detail", str(self.store.audit_history(self.scope)))

    def test_malformed_broker_state_persists_global_halt(self):
        self.broker.rows = [None]
        with self.assertRaises(AttributeError):
            self.runner.reconcile()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.store.control_state(self.scope)["halt_reason"], "reconciliation_error")

    def test_restart_revalidates_contracts_for_persisted_orders_before_fills(self):
        intent = self.store.begin_order(
            self.scope, self.strategy["id"], "2026-03-02", "ENTRY", "100",
            "NASDAQ.NMS", 2,
        )
        self.store.update_order(self.scope, intent["order"]["order_ref"], "ACCEPTED", "123")
        self.assertFalse(self.runner.reconcile())
        self.assertIn("100", self.broker.contracts)

    def test_last_supported_market_day_cannot_open_an_unexitable_position(self):
        self.now = datetime(2030, 12, 31, 15, 32, tzinfo=NY).timestamp()
        self.runner.run_once()
        self.assertEqual(self.broker.rows, [])
        self.assertEqual(self.store.order_history(self.scope, self.strategy["id"]), [])

    # --- helpers ---------------------------------------------------------
    def intent(self, quantity=2, day="2026-03-02"):
        return self.store.begin_order(
            self.scope, self.strategy["id"], day, "ENTRY", "100", "NASDAQ.NMS", quantity
        )["order"]

    def broker_row(self, ref, **overrides):
        row = {
            "id": "123", "status": "Submitted", "active": True, "ref": ref,
            "symbol": "TEST", "side": "BUY", "quantity": "2", "filled": "0",
        }
        row.update(overrides)
        return row

    def fill(self, ref, quantity=2, execution_id="exec-1"):
        return {
            "execution_id": execution_id, "order_ref": ref, "conid": "100",
            "side": "BUY", "quantity": quantity, "price": "10",
            "commission": "1", "currency": "USD", "executed_at": str(self.now),
        }

    def filled_position(self, quantity=2):
        order = self.intent(quantity)
        self.store.record_fill(
            self.scope, order["order_ref"], "exec-1", "100", "BUY",
            quantity, "10", "1", "USD", str(self.now),
        )
        self.broker.trades = [self.fill(order["order_ref"], quantity)]
        self.broker.rows = [self.broker_row(
            order["order_ref"], status="Filled", active=False,
            quantity=str(quantity), filled=str(quantity),
        )]
        self.broker.positions = {"100": str(quantity)}
        return order

    # --- construction / lifecycle ---------------------------------------
    def test_runner_rejects_live_or_disabled_broker(self):
        for paper, enabled in [(False, True), (True, False)]:
            broker = PaperBroker(lambda: self.now)
            broker.paper, broker.strategy_execution_enabled = paper, enabled
            with self.assertRaises(Rejected):
                StrategyRunner(self.store, broker, self.scope)

    def test_start_stop_thread_and_tick_failure_is_contained(self):
        self.store.set_global_halt(self.scope, True)
        runner = StrategyRunner(
            self.store, self.broker, self.scope, clock=lambda: self.now, interval=0.01
        )
        runner.start()
        runner.start()  # idempotent while alive
        time.sleep(0.05)
        runner.stop(timeout=5)
        self.assertFalse(runner._thread.is_alive())

        failing = StrategyRunner(self.store, self.broker, self.scope, interval=0)
        def boom():
            failing._stop.set()
            raise RuntimeError("synthetic tick failure")
        failing.run_once = boom
        failing._run()  # must not propagate

        stuck = StrategyRunner(self.store, self.broker, self.scope)
        stuck._thread = SimpleNamespace(is_alive=lambda: True, join=lambda timeout: None)
        with self.assertRaises(Rejected):
            stuck.stop(timeout=0)

    # --- reconciliation --------------------------------------------------
    def test_reconcile_contract_mismatch_halts(self):
        self.intent()
        self.broker.contract_override = {
            "conid": "200", "symbol": "TEST", "currency": "USD",
            "listing_exchange": "NASDAQ.NMS",
        }
        with self.assertRaises(Rejected):
            self.runner.reconcile()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_reconcile_unknown_fill_and_broker_refs_are_unhealthy(self):
        self.broker.contracts["100"] = {}
        self.broker.trades = [self.fill("rad-strat-" + "a" * 40)]
        self.broker.rows = [self.broker_row("rad-strat-" + "b" * 40)]
        self.assertFalse(self.runner.reconcile())
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_reconcile_duplicate_broker_rows_are_unhealthy(self):
        order = self.intent()
        self.broker.rows = [self.broker_row(order["order_ref"])] * 2
        self.assertFalse(self.runner.reconcile())

    def test_reconcile_remote_mismatches_are_unhealthy(self):
        order = self.intent()
        variants = [
            {"symbol": "OTHER"}, {"side": "SELL"}, {"quantity": "3"},
            {"id": "not-digits"}, {"filled": "bogus"}, {"filled": "1"},
            {"status": "Mystery"},
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
                self.broker.rows = [self.broker_row(order["order_ref"], **variant)]
                self.assertFalse(self.runner.reconcile())
                if variant == {"filled": "1"}:
                    # Execution lag: halt only if mismatch persists.
                    self.assertFalse(self.runner.reconcile())
                    self.assertFalse(self.runner.reconcile())
                self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_reconcile_cancelled_remote_closes_local_intent(self):
        order = self.intent()
        self.broker.rows = [self.broker_row(
            order["order_ref"], status="Cancelled", active=False)]
        self.assertTrue(self.runner.reconcile())
        history = self.store.order_history(self.scope, self.strategy["id"])
        self.assertEqual(history[0]["status"], "CANCELLED")

    def test_reconcile_filled_remote_requires_local_fill(self):
        order = self.intent()
        self.broker.rows = [self.broker_row(
            order["order_ref"], status="Filled", active=False, filled="2")]
        self.assertFalse(self.runner.reconcile())

    def test_reconcile_filled_position_is_healthy(self):
        self.filled_position()
        self.assertTrue(self.runner.reconcile())
        position = self.store.position(self.scope, self.strategy["id"])
        self.assertEqual(str(position["quantity"]), "2")

    def test_reconcile_terminal_local_against_active_or_cancelled_remote(self):
        order = self.filled_position()
        for status in ("Submitted", "Cancelled"):
            with self.subTest(status=status):
                self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
                self.broker.rows = [self.broker_row(
                    order["order_ref"], status=status, filled="2")]
                self.assertFalse(self.runner.reconcile())

    def test_reconcile_skips_old_terminal_orders(self):
        order = self.intent()
        self.store.update_order(self.scope, order["order_ref"], "ACCEPTED", "123")
        self.store.update_order(self.scope, order["order_ref"], "CANCELLED", "123")
        future = time.time() + 9 * 86400
        runner = StrategyRunner(self.store, self.broker, self.scope, clock=lambda: future)
        self.assertTrue(runner.reconcile())
        self.assertEqual(self.broker.contracts, {})

    # --- verification / halts / transitions ------------------------------
    def test_verify_strategy_and_all(self):
        with self.assertRaises(Rejected):
            self.runner.verify_strategy("missing")
        self.assertTrue(self.runner.verify_strategy(self.strategy["id"]))
        self.assertTrue(self.runner.verify_all())

        self.broker.rows = [self.broker_row("unrelated")]
        with self.assertRaises(Rejected):
            self.runner.verify_strategy(self.strategy["id"])
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        with self.assertRaises(Rejected):
            self.runner.verify_all()

        self.broker.rows = []
        self.broker.positions = {"100": "5"}
        with self.assertRaises(Rejected):
            self.runner.verify_all()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_set_global_halt_cancels_entries_and_resume_requires_health(self):
        self.runner.run_once()  # accepted Paper entry
        self.assertEqual(len(self.broker.rows), 1)
        state = self.runner.set_global_halt(True)
        self.assertTrue(state["global_halt"])
        self.assertEqual(self.broker.cancelled, ["123"])
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        self.assertEqual(order["status"], "CANCEL_PENDING")

        self.broker.rows.append(self.broker_row("rad-strat-" + "c" * 40, id="124"))
        with self.assertRaises(Rejected):
            self.runner.set_global_halt(False, "RESUME PAPER STRATEGIES")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_set_global_halt_resume_when_healthy(self):
        self.store.set_global_halt(self.scope, True)
        state = self.runner.set_global_halt(False, "RESUME PAPER STRATEGIES")
        self.assertFalse(state["global_halt"])

    def test_explicit_paper_resume_recovers_readonly_only_after_real_reconciliation(self):
        from rad.tws import failure
        denial=failure("gateway_api_read_only","native readonly")
        self.store.set_global_halt(self.scope,True)
        self.broker.configure_paper_api=Mock(return_value=True)
        with patch.object(self.runner,"reconcile",side_effect=[denial,True]),patch.object(self.runner,"verify_all",return_value=True):
            self.assertFalse(self.runner.set_global_halt(False,"RESUME PAPER STRATEGIES")["global_halt"])
        self.broker.configure_paper_api.assert_called_once()
        self.store.set_global_halt(self.scope,True)
        self.broker.configure_paper_api.reset_mock()
        with patch.object(self.runner,"reconcile",side_effect=denial):
            with self.assertRaises(Rejected):self.runner.set_global_halt(False,"bad")
            with self.assertRaises(Rejected):self.runner.set_global_halt(True)
        self.broker.configure_paper_api.assert_not_called()
        with patch.object(self.runner,"reconcile",side_effect=[denial,denial]):
            with self.assertRaises(Rejected):self.runner.set_global_halt(False,"RESUME PAPER STRATEGIES")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.broker.configure_paper_api.assert_called_once()

    def test_transition_enable_pause_resume_halt(self):
        self.runner.transition_strategy(self.strategy["id"], "DISABLE")
        result = self.runner.transition_strategy(self.strategy["id"], "ENABLE")
        self.assertEqual(result["status"], "ENABLED")

        self.runner.run_once()
        self.runner.transition_strategy(self.strategy["id"], "PAUSE")
        self.assertEqual(self.broker.cancelled, ["123"])
        # The pending-cancel order blocks resume until reconciled.
        with self.assertRaises(Rejected):
            self.runner.transition_strategy(self.strategy["id"], "RESUME")

    def test_cancel_entries_ignores_inactive_or_missing_remote(self):
        self.runner.run_once()
        self.broker.rows[0]["active"] = False
        self.runner.cancel_strategy_entries()
        self.assertEqual(self.broker.cancelled, [])
        self.broker.rows = []
        self.runner.cancel_strategy_entries()
        self.assertEqual(self.broker.cancelled, [])

    # --- scheduling -------------------------------------------------------
    def test_run_once_global_halt_cancels_active_entry(self):
        self.runner.run_once()
        self.store.set_global_halt(self.scope, True)
        self.runner.run_once()
        self.assertEqual(self.broker.cancelled, ["123"])
        self.assertEqual(len(self.broker.rows), 1)

    def test_run_once_paused_strategy_cancels_its_entry(self):
        self.runner.run_once()
        self.store.transition_strategy(self.scope, self.strategy["id"], "PAUSE")
        self.runner.run_once()
        self.assertEqual(self.broker.cancelled, ["123"])

    def test_run_once_exit_submits_sell_for_owned_position(self):
        self.filled_position()
        # Entry was 2026-03-02; exit window on a later trading day still fires.
        self.now = datetime(2026, 3, 5, 9, 5, tzinfo=NY).timestamp()
        self.runner.run_once()
        orders = self.store.order_history(self.scope, self.strategy["id"])
        exits = [row for row in orders if row["action"] == "EXIT"]
        self.assertEqual(len(exits), 1)
        self.assertEqual(exits[0]["side"], "SELL")
        self.assertEqual(exits[0]["quantity"], 2)
        self.assertEqual(exits[0]["status"], "ACCEPTED")

    def test_entry_skips_without_settled_cash_or_affordable_quantity(self):
        # Fail closed: missing cash data blocks submission loudly.
        self.broker.cash = {}
        self.runner.run_once()  # fail-closed, isolated per strategy
        self.assertEqual(self.broker.rows, [])
        self.broker.cash = {"USD": {"settled": "1000", "balance": "1000", "fx_nzd": "1.5"}}
        self.broker.ask = "100000"
        self.runner.run_once()
        self.assertEqual(self.broker.rows, [])
        self.assertEqual(self.store.order_history(self.scope, self.strategy["id"]), [])

    def test_entry_preflight_position_mismatch_halts(self):
        self.broker.positions = {"100": "3"}
        self.runner.run_once()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(self.broker.rows, [])

    def test_entry_preflight_open_orders_defer_without_halt(self):
        self.broker.rows = [self.broker_row("manual-order")]
        self.runner.run_once()
        self.assertFalse(self.store.control_state(self.scope)["global_halt"])
        self.assertEqual(len(self.broker.rows), 1)

    def test_malformed_submission_response_is_unknown_and_halted(self):
        self.broker.submit_response = [{"order_id": "x", "order_status": "Submitted"}]
        self.runner.run_once()
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        self.assertEqual(order["status"], "SUBMISSION_UNKNOWN")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_duplicate_intent_is_not_resubmitted(self):
        strategy = self.store.list(self.scope)[0]
        contract = self.broker.strategy_contract("TEST", "USD")
        from datetime import date
        self.runner._submit(strategy, date(2026, 3, 2), "ENTRY", contract, 2)
        self.runner._submit(strategy, date(2026, 3, 2), "ENTRY", contract, 2)
        self.assertEqual(len(self.broker.rows), 1)

    def test_overnight_modes_complete_entry_exit_and_size_the_next_entry(self):
        # Run a full synthetic MOC/MOO cycle for every mobile Paper option.
        # This fixture never creates a Gateway connection.
        for weekend in (False, True):
            for reinvest in (False, True):
                with self.subTest(weekend=weekend, reinvest=reinvest):
                    scope = f"schedule-{weekend}-{reinvest}"
                    strategy = self.store.create(scope, {
                        "name": "Schedule", "symbol": "TEST", "allocated_capital": "1000",
                        "trading_days": ["MONDAY", "WEDNESDAY", "FRIDAY"],
                        "hold_over_weekend": weekend, "reinvest_profits": reinvest,
                    })
                    key = strategy["id"]
                    self.store.set_global_halt(scope, False, "RESUME PAPER STRATEGIES")
                    self.store.transition_strategy(scope, key, "ENABLE")
                    broker = PaperBroker(lambda: self.now)
                    broker.cash["USD"].update(settled="5000", balance="5000")
                    broker.max_order_nzd = "10000"
                    runner = StrategyRunner(self.store, broker, scope, clock=lambda: self.now)

                    def tick(day, hour=15, minute=32):
                        self.now = datetime(2026, 3, day, hour, minute, tzinfo=NY).timestamp()
                        runner.run_once()

                    def fill(side, price):
                        row = broker.rows[-1]
                        row.update(status="Filled", active=False, filled=row["quantity"])
                        trade = self.fill(row["ref"], 95, "exec-" + side)
                        trade.update(side=side, price=price)
                        broker.trades.append(trade)
                        broker.positions = {"100": "95"} if side == "BUY" else {}
                        self.assertTrue(runner.reconcile())

                    tick(3)  # Tuesday is off.
                    self.assertEqual(broker.rows, [])
                    tick(6)  # Friday can enter only with weekend holding.
                    self.assertEqual(len(broker.rows), int(weekend))
                    if not weekend:
                        tick(9)
                    entry, = self.store.order_history(scope, key)
                    self.assertEqual((entry["side"], entry["order_type"], entry["tif"],
                                      entry["quantity"]), ("BUY", "MOC", "DAY", 95))
                    fill("BUY", "10")
                    tick(9 if weekend else 10, 9, 5)
                    _, exit_order = self.store.order_history(scope, key)
                    self.assertEqual((exit_order["side"], exit_order["order_type"], exit_order["tif"],
                                      exit_order["quantity"]), ("SELL", "MKT", "OPG", 95))
                    fill("SELL", "12")
                    # Two commissions leave 188 of profit above original capital.
                    self.assertEqual(float(self.store.cash_balance(scope, key)), 1188)
                    self.assertEqual(float(self.store.position(scope, key)["quantity"]), 0)
                    tick(11)
                    self.assertEqual(len(broker.rows), 3)
                    self.assertEqual(broker.rows[-1]["quantity"], "112" if reinvest else "95")

    def test_reinvest_profits_uses_full_strategy_cash(self):
        self.store.transition_strategy(self.scope, self.strategy["id"], "DISABLE")
        self.store.record_capital_event(
            self.scope, self.strategy["id"], "ALLOCATION", "500")
        self.store.transition_strategy(self.scope, self.strategy["id"], "ENABLE")
        strategy = dict(self.store.list(self.scope)[0], reinvest_profits=True)
        self.broker.cash = {"USD": {"settled": "100000", "balance": "100000", "fx_nzd": "1"}}
        self.broker.max_order_nzd = "100000"
        from datetime import date
        self.runner._run_entry(strategy, date(2026, 3, 2), self.now)
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        # 1500 cash / (10 * 1.05) = 142 shares, above the 1000 allocation cap.
        self.assertEqual(order["quantity"], 142)

    def test_exit_contract_mismatch_halts(self):
        self.filled_position()
        self.broker.contract_override = {
            "conid": "200", "symbol": "TEST", "currency": "USD",
            "listing_exchange": "NASDAQ.NMS",
        }
        strategy = self.store.list(self.scope)[0]
        position = self.store.position(self.scope, self.strategy["id"])
        from datetime import date
        with self.assertRaises(Rejected):
            self.runner._run_exit(strategy, position, date(2026, 3, 3), self.now)
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])
