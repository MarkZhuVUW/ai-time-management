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
    """Paper/live parity for full-history PnL. There is deliberately no
    Trade History feature: Flex Trades sections are ignored, and PnL
    comes from NAV history + per-symbol MTM ranking + ChangeInNAV bridge."""

    def test_trades_section_ignored_for_both_modes(self):
        for account in ("U123", "DU123"):
            data = parse_flex(statement(account), account)
            self.assertNotIn("trades", data)
            self.assertNotIn("trades_windows", data)
            self.assertEqual(data["portfolio"][-1]["value"], "220")
        data = parse_flex(statement("DU123", trades=False), "DU123")
        self.assertEqual(data["portfolio"][-1]["value"], "220")

    def test_wrong_account_statement_rejected(self):
        with self.assertRaises(Rejected):
            parse_flex(statement("DU123"), "U123")

    def test_paper_and_live_history_never_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PrivateHistory(tmp)
            store.write("U123", statement("U123"))
            store.write("DU123", statement("DU123"))
            self.assertEqual(store.read("U123")["portfolio"][-1]["value"], "220")
            self.assertEqual(store.read("DU123")["portfolio"][-1]["value"], "220")
            self.assertNotIn("trades", store.read("DU123"))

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
            self.assertEqual(registry.status("DU123")["status"], "not_configured")

    def test_app_history_mode_and_flex_isolation_on_account_switch(self):
        from types import SimpleNamespace
        from rad.server import App
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PrivateHistory(root / "history")
            store.write("U123", statement("U123"))
            store.write("DU123", statement("DU123"))
            registry = AccountFlex(root / "flex", store)
            broker = SimpleNamespace(account="DU123", paper=True,
                                     history_identity=lambda: broker.account)
            app = App(SimpleNamespace(broker=broker), "pw", "http://127.0.0.1",
                      history_store=store, flex_sync=registry)
            paper = app.history()
            self.assertEqual(paper["mode"], "PAPER")
            self.assertTrue(paper["paper"])
            self.assertNotIn("trades", paper)
            self.assertEqual(paper["flex_sync"]["status"], "not_configured")
            app.configure_flex({"token": "paper-token-1", "query": "22"})
            broker.account, broker.paper = "U123", False
            live = app.history()
            self.assertEqual(live["mode"], "LIVE")
            self.assertEqual(live["flex_sync"]["status"], "not_configured")
            app.configure_flex({"token": "live-token-1", "query": "11"})
            broker.account, broker.paper = "DU123", True
            self.assertEqual(app.history()["flex_sync"]["query_id"], "22")

    def test_dur_account_flex_data_and_strategy_scope_are_isolated(self):
        from types import SimpleNamespace
        from rad.server import App
        from rad.strategy_store import StrategyStore
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            history = PrivateHistory(root / "history")
            registry = AccountFlex(root / "flex", history)
            for account, query in (("U901", "11"), ("DU901", "22"), ("DUR901", "33")):
                history.write(account, statement(account))
                registry.configure(account, "synthetic-token", query)
            self.assertEqual(len({history.path(a) for a in ("U901", "DU901", "DUR901")}), 3)
            broker = SimpleNamespace(account="DUR901", paper=True,
                                     history_identity=lambda: broker.account)
            app = App(SimpleNamespace(broker=broker), "pw", "http://127.0.0.1",
                      history_store=history, flex_sync=registry,
                      strategy_store=StrategyStore(root / "strategies.sqlite3"))
            self.assertEqual(app.history()["mode"], "PAPER")
            self.assertEqual(app.history()["flex_sync"]["query_id"], "33")
            self.assertEqual(app.strategy_scope(app), "DUR901")
            self.assertIsNone(app.ensure_strategy_runner())
            broker.account, broker.paper = "DU901", True
            self.assertEqual(app.history()["flex_sync"]["query_id"], "22")
            broker.account, broker.paper = "U901", False
            self.assertEqual(app.history()["flex_sync"]["query_id"], "11")
            with self.assertRaises(Rejected):
                parse_flex(statement("DU901"), "DUR901")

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
            self.assertEqual(result["portfolio"], [])
            self.assertFalse(result["sync_enabled"])
            with self.assertRaises(Rejected):
                app.configure_flex({"token": "x-token-123", "query": "1"})


if __name__ == "__main__":
    unittest.main()
