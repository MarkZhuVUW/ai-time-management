import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from rad.flex_sync import FlexSync
from rad.history_import import parse_flex, PrivateHistory
from rad.risk import Rejected
from rad.tenant_flex import AccountFlex


def statement(account, trades=True, symbol="TEST"):
    section = ""
    if trades:
        section = (
            '<Trades>'
            f'<Trade accountId="{account}" symbol="{symbol}" conid="100" assetCategory="STK" '
            'currency="USD" buySell="BUY" quantity="10" tradePrice="20" proceeds="-200" '
            'ibCommission="-1" fifoPnlRealized="0" tradeDate="20260102" '
            'dateTime="20260102;103000" tradeID="t1" ibOrderID="o1" ibExecID="e1" '
            'openCloseIndicator="O" exchange="NASDAQ" levelOfDetail="EXECUTION"/>'
            f'<Trade accountId="{account}" symbol="{symbol}" conid="100" assetCategory="STK" '
            'currency="USD" buySell="SELL" quantity="-10" tradePrice="22" proceeds="220" '
            'ibCommission="-1" fifoPnlRealized="18" tradeDate="20260103" '
            'dateTime="20260103;103000" tradeID="t2" ibOrderID="o2" ibExecID="e2" '
            'openCloseIndicator="C" exchange="NASDAQ" levelOfDetail="EXECUTION"/>'
            '</Trades>')
    return (
        '<FlexQueryResponse><FlexStatements>'
        f'<FlexStatement accountId="{account}" fromDate="20260101" toDate="20260103">'
        f'<AccountInformation accountId="{account}" currency="NZD" dateOpened="20260101"/>'
        '<EquitySummaryInBase>'
        f'<EquitySummaryByReportDateInBase accountId="{account}" currency="NZD" reportDate="20260101" total="100"/>'
        f'<EquitySummaryByReportDateInBase accountId="{account}" currency="NZD" reportDate="20260103" total="220"/>'
        '</EquitySummaryInBase>'
        f'<ChangeInNAV accountId="{account}" fromDate="20260101" toDate="20260103" startingValue="0" '
        'depositsWithdrawals="200" internalCashTransfers="0" assetTransfers="0" linkingAdjustments="0"/>'
        '<CashTransactions>'
        f'<CashTransaction accountId="{account}" type="Deposit" transactionID="a" reportDate="20260101" currency="NZD" amount="200"/>'
        '</CashTransactions>'
        f'{section}</FlexStatement></FlexStatements></FlexQueryResponse>')


class PaperParityTests(unittest.TestCase):
    def test_paper_trades_parsed_like_live(self):
        for account in ("U123", "DU123"):
            data = parse_flex(statement(account), account)
            self.assertEqual([t["side"] for t in data["trades"]], ["BUY", "SELL"])
            self.assertEqual(data["trades"][1]["realized_pnl"], "18")
            self.assertEqual(data["trades_windows"], [["2026-01-01", "2026-01-03"]])

    def test_missing_trades_section_is_honest_not_empty_success(self):
        data = parse_flex(statement("DU123", trades=False), "DU123")
        self.assertEqual(data["trades"], [])
        self.assertEqual(data["trades_windows"], [])
        self.assertEqual(data["portfolio"][-1]["value"], "220")

    def test_wrong_account_trade_invalidates_section_only(self):
        xml = statement("DU123").replace('accountId="DU123" symbol', 'accountId="U123" symbol', 1)
        data = parse_flex(xml, "DU123")
        self.assertEqual(data["trades"], [])
        self.assertEqual(data["trades_windows"], [])

    def test_paper_and_live_history_never_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PrivateHistory(tmp)
            store.write("U123", statement("U123", symbol="LIVE"))
            store.write("DU123", statement("DU123", symbol="PAPER"))
            self.assertEqual({t["symbol"] for t in store.read("U123")["trades"]}, {"LIVE"})
            self.assertEqual({t["symbol"] for t in store.read("DU123")["trades"]}, {"PAPER"})
            # Re-importing the same report dedupes instead of duplicating.
            store.write("DU123", statement("DU123", symbol="PAPER"))
            self.assertEqual(len(store.read("DU123")["trades"]), 2)
            with self.assertRaises(Rejected):
                parse_flex(statement("DU123"), "U123")

    def test_account_flex_paper_separate_from_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = AccountFlex(root / "flex", PrivateHistory(root / "history"))
            registry.configure("U123", "live-token-1", "11")
            self.assertEqual(registry.status("DU123")["status"], "not_configured")
            registry.configure("DU123", "paper-token-1", "22")
            self.assertEqual(registry.status("U123")["query_id"], "11")
            self.assertEqual(registry.status("DU123")["query_id"], "22")
            registry.disable("DU123")
            self.assertEqual(registry.status("U123")["status"], "configured")

    def _sync(self, tmp, account, xml):
        store = PrivateHistory(Path(tmp) / "history")
        store.write(account, xml)
        sync = FlexSync(Path(tmp) / "flex.json", store,
                        fetch=Mock(return_value=xml), clock=lambda: 1767225600)
        sync.configure(account, "synthetic-token", "11")
        sync.save({**sync.config, "status": "ready"})
        return sync, store

    def test_trades_backfill_completes_to_account_opening(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync, store = self._sync(tmp, "DU123", statement("DU123"))
            self.assertTrue(sync.run_trades_once())
            self.assertEqual(sync.config["trades_status"], "complete")
            self.assertEqual(len(store.read("DU123")["trades"]), 2)
            self.assertFalse(sync.run_trades_once())

    def test_trades_backfill_flags_missing_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync, _ = self._sync(tmp, "DU123", statement("DU123", trades=False))
            self.assertTrue(sync.run_trades_once())
            self.assertEqual(sync.config["trades_status"], "section_missing")
            self.assertEqual(sync.status("DU123")["trades_error"], "trades_section_missing")
            sync.retry("DU123")
            self.assertEqual(sync.config["trades_status"], "pending")


if __name__ == "__main__":
    unittest.main()


class PaperParityScenarioTests(unittest.TestCase):
    """Scenario matrix: unit (parse/merge), component (App history/Flex
    boundary), integration (FlexSync worker with mocked Flex fetch)."""

    # --- unit: parse variants ---
    def test_empty_trades_section_is_available_with_zero_rows(self):
        xml = statement("DU123").replace(
            statement("DU123")[statement("DU123").index("<Trades>"):statement("DU123").index("</Trades>") + 9],
            "<Trades></Trades>")
        data = parse_flex(xml, "DU123")
        self.assertEqual(data["trades"], [])
        self.assertEqual(data["trades_windows"], [["2026-01-01", "2026-01-03"]])

    def test_summary_rows_skipped_and_short_side_codes_normalized(self):
        xml = statement("DU123").replace('buySell="BUY"', 'buySell="B"').replace(
            "</Trades>", '<Trade accountId="DU123" symbol="TEST" levelOfDetail="SUMMARY"/></Trades>')
        data = parse_flex(xml, "DU123")
        self.assertEqual([t["side"] for t in data["trades"]], ["BUY", "SELL"])

    def test_missing_execution_id_gets_stable_hash_and_dedupes(self):
        xml = statement("DU123").replace(' ibExecID="e1"', "").replace(' tradeID="t1"', "")
        with tempfile.TemporaryDirectory() as tmp:
            store = PrivateHistory(tmp)
            store.write("DU123", xml)
            store.write("DU123", xml)
            self.assertEqual(len(store.read("DU123")["trades"]), 2)

    def test_conflicting_duplicate_trade_rejected_on_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PrivateHistory(tmp)
            store.write("DU123", statement("DU123"))
            changed = statement("DU123").replace('tradePrice="20"', 'tradePrice="21"')
            with self.assertRaises(Rejected):
                store.write("DU123", changed)

    def test_partial_history_windows_coalesce_and_gap_remains_visible(self):
        from rad.history_import import coalesce_windows
        self.assertEqual(
            coalesce_windows([["2026-01-01", "2026-01-03"], ["2026-01-04", "2026-01-05"],
                              ["2026-02-01", "2026-02-02"]]),
            [["2026-01-01", "2026-01-05"], ["2026-02-01", "2026-02-02"]])

    # --- component: App history boundary, paper vs live switch ---
    def test_app_history_mode_and_flex_isolation_on_account_switch(self):
        from types import SimpleNamespace
        from rad.server import App
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PrivateHistory(root / "history")
            store.write("U123", statement("U123", symbol="LIVE"))
            store.write("DU123", statement("DU123", symbol="PAPER"))
            registry = AccountFlex(root / "flex", store)
            broker = SimpleNamespace(account="DU123", paper=True,
                                     history_identity=lambda: broker.account)
            app = App(SimpleNamespace(broker=broker), "pw", "http://127.0.0.1",
                      history_store=store, flex_sync=registry)
            paper = app.history()
            self.assertEqual(paper["mode"], "PAPER")
            self.assertTrue(paper["paper"])
            self.assertEqual({t["symbol"] for t in paper["trades"]}, {"PAPER"})
            self.assertEqual(paper["flex_sync"]["status"], "not_configured")
            app.configure_flex({"token": "paper-token-1", "query": "22"})
            # Switch to live (logout/login): no paper trades or Flex config leak.
            broker.account, broker.paper = "U123", False
            live = app.history()
            self.assertEqual(live["mode"], "LIVE")
            self.assertEqual({t["symbol"] for t in live["trades"]}, {"LIVE"})
            self.assertEqual(live["flex_sync"]["status"], "not_configured")
            app.configure_flex({"token": "live-token-1", "query": "11"})
            broker.account, broker.paper = "DU123", True
            self.assertEqual(app.history()["flex_sync"]["query_id"], "22")

    def test_app_history_without_login_is_empty_and_modeless(self):
        from types import SimpleNamespace
        from rad.server import App
        with tempfile.TemporaryDirectory() as tmp:
            store = PrivateHistory(Path(tmp) / "history")
            broker = SimpleNamespace(account=None, paper=False,
                                     history_identity=lambda: None)
            app = App(SimpleNamespace(broker=broker), "pw", "http://127.0.0.1",
                      history_store=store, flex_sync=AccountFlex(Path(tmp) / "f", store))
            result = app.history()
            self.assertIsNone(result["mode"])
            self.assertEqual(result["trades"], [])
            self.assertFalse(result["sync_enabled"])
            with self.assertRaises(Rejected):
                app.configure_flex({"token": "x-token-123", "query": "1"})

    # --- integration: FlexSync worker with mocked Flex fetch ---
    def test_worker_backfills_trades_after_recent_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml = statement("DU123")
            sync, store = PaperParityTests._sync(self, tmp, "DU123", xml)
            sync.save({**sync.config, "next_due": 9999999999})
            sync.run_work_once()
            self.assertEqual(sync.config["trades_status"], "complete")
            self.assertEqual(len(store.read("DU123")["trades"]), 2)

    def test_trades_backfill_rate_limit_and_error_retry(self):
        from rad.flex_sync import FlexFailure
        with tempfile.TemporaryDirectory() as tmp:
            sync, _ = PaperParityTests._sync(self, tmp, "DU123", statement("DU123"))
            sync.fetch = Mock(side_effect=FlexFailure("flex_1018"))
            self.assertFalse(sync.run_trades_once())
            self.assertEqual(sync.config["trades_status"], "rate_limited")
            sync.save({**sync.config, "trades_next_due": 0, "ranking_error": None})
            sync.fetch = Mock(side_effect=OSError("down"))
            self.assertFalse(sync.run_trades_once())
            self.assertEqual(sync.config["trades_status"], "retry_pending")
            sync.save({**sync.config, "trades_next_due": 0})
            sync.fetch = Mock(return_value=statement("DU123"))
            self.assertTrue(sync.run_trades_once())
            self.assertEqual(sync.config["trades_status"], "complete")

    def test_trades_backfill_multi_window_gap_scan(self):
        # Account opened long before the latest statement: cursor walks back
        # in bounded windows instead of one unbounded request.
        with tempfile.TemporaryDirectory() as tmp:
            xml = statement("DU123").replace('dateOpened="20260101"', 'dateOpened="20250101"')
            sync, _ = PaperParityTests._sync(self, tmp, "DU123", xml)
            calls = []
            def fetch(token, query, **kw):
                calls.append((kw.get("fd"), kw.get("td")))
                return xml
            sync.fetch = fetch
            for _ in range(20):
                sync.save({**sync.config, "trades_next_due": 0})
                if not sync.run_trades_once():
                    break
                if sync.config["trades_status"] == "complete":
                    break
            self.assertEqual(sync.config["trades_status"], "complete")
            self.assertGreater(len(calls), 1)
            self.assertTrue(all(fd and td for fd, td in calls))
