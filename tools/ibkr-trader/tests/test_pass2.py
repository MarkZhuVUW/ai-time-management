"""Pass-2 regressions: displaced-session one-entry re-login, IBKR account
Daily P&L verbatim. Synthetic fixtures only."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from rad.gateway_login import response
from rad.risk import Rejected
from rad.tenant import BoundBroker, TenantError
from rad.tws import Session


def displaced(account):
    """Verified resident session displaced by a login elsewhere: the cached
    identity still answers, but authenticated reads fail and the native
    form is back."""
    broker = Mock(paper=account.startswith("DU"))
    broker.snapshot.return_value = {"authenticated": True}
    broker.history_identity.return_value = account
    bridge = Mock()
    bridge.status.return_value = response("window_starting")
    bridge.login.return_value = response("awaiting_confirmation")
    bound = BoundBroker(broker, bridge)
    bound.resident = True
    bound.login({"paper": account.startswith("DU")})
    bound.snapshot()
    assert bound.account == account and bound.verified_session
    # Displacement: reads fail, native login form returns, identity cached.
    broker.snapshot.side_effect = TenantError("broker_disconnected", "displaced")
    bridge.status.return_value = response("login_ready")
    return bound, broker, bridge


def fresh_target(account):
    broker = Mock(paper=account.startswith("DU"))
    broker.snapshot.return_value = {"authenticated": True}
    broker.history_identity.return_value = None  # fresh runtime, pre-login
    bridge = Mock()
    bridge.status.return_value = response("login_ready")
    def login(body):
        broker.history_identity.return_value = account
        return response("awaiting_confirmation")
    bridge.login.side_effect = login
    bound = BoundBroker(broker, bridge)
    bound.resident = True
    return SimpleNamespace(engine=SimpleNamespace(broker=bound)), broker, bridge


class DisplacedReloginTests(unittest.TestCase):
    def test_one_credential_entry_restores_data_paper_and_live(self):
        for account in ("U123", "DU123"):
            with self.subTest(account=account):
                bound, broker, bridge = displaced(account)
                with self.assertRaises(Rejected):
                    bound.snapshot()
                self.assertTrue(bound.reauth_required)
                target, fresh_broker, fresh_bridge = fresh_target(account)
                # One reset call must reach a submittable form, not bounce
                # to a session check that consumes the entered credentials.
                result = bound.reset_login(lambda: target)
                self.assertTrue(result["can_submit"])
                self.assertTrue(result["relogin_ready"])
                # The single credential entry now logs in and data returns.
                bound.login({"paper": account.startswith("DU")})
                data = bound.snapshot()
                self.assertTrue(data["authenticated"])
                self.assertEqual(bound.account, account)
                self.assertFalse(bound.reauth_required)
                self.assertEqual(bound.history_identity(), account)

    def test_healthy_session_reset_still_returns_session_check(self):
        bound, broker, bridge = displaced("U123")
        bound.reauth_required = True
        broker.snapshot.side_effect = None  # session actually recovered
        result = bound.reset_login(lambda: self.fail("must not reset"))
        self.assertTrue(result["check_session"])
        self.assertFalse(bound.reauth_required)


class AccountDailyPnlTests(unittest.TestCase):
    def session(self):
        now = [1_000_000]
        s = Session(clock=lambda: now[0])
        s.client = Mock()
        return s, now

    def test_ibkr_account_daily_pnl_verbatim_and_sticky(self):
        s, now = self.session()
        s.subscribe_account_pnl("U123")
        s.client.reqPnL.assert_called_once()
        req_id = s.client.reqPnL.call_args[0][0]
        s.pnl(req_id, 123.45, 0, 0)
        self.assertEqual(s.account_daily_pnl("U123"), ("123.45", now[0]))
        now[0] += 3600  # stale but still IBKR's figure, never an estimate
        self.assertEqual(s.account_daily_pnl("U123")[0], "123.45")
        self.assertEqual(s.account_daily_pnl("DU999"), (None, None))
        s.pnl(999999, 1, 0, 0)  # unknown request ignored
        self.assertEqual(s.account_daily_pnl("U123")[0], "123.45")
        now[0] += 4 * 86400
        self.assertEqual(s.account_daily_pnl("U123"), (None, None))

    def test_account_switch_resubscribes_and_clears(self):
        s, now = self.session()
        s.subscribe_account_pnl("U123")
        first = s.client.reqPnL.call_args[0][0]
        s.pnl(first, 10, 0, 0)
        s.subscribe_account_pnl("DU123")
        s.client.cancelPnL.assert_called_once_with(first)
        self.assertEqual(s.account_daily_pnl("DU123"), (None, None))
        s.pnl(first, 99, 0, 0)  # old session callback cannot leak
        self.assertEqual(s.account_daily_pnl("DU123"), (None, None))


if __name__ == "__main__":
    unittest.main()
