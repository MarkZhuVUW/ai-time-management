"""Fail-closed guard tests for the isolated real-Paper acceptance tool."""
import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from rad.risk import Rejected
from paper_credentialed_browser import native_failure_category, paper_credentials, validate_runner, verify_cap


class PaperAcceptanceGuards(unittest.TestCase):
    def test_runner_restricts_repository_event_branch_and_host(self):
        allowed = {"GITHUB_REPOSITORY_ID":"1493607562", "GITHUB_REF":"refs/heads/master",
                   "GITHUB_EVENT_NAME":"workflow_dispatch", "RUNNER_ENVIRONMENT":"github-hosted"}
        validate_runner(allowed)
        pushed={**allowed,"GITHUB_EVENT_NAME":"push"}
        with self.assertRaises(ValueError):validate_runner(pushed)
        validate_runner(pushed,allow_push=True)
        with self.assertRaises(ValueError):validate_runner({**pushed,"GITHUB_REF":"refs/heads/untrusted"},allow_push=True)
        for key, invalid in (("GITHUB_REPOSITORY_ID","1"), ("GITHUB_REF","refs/heads/other"),
                             ("GITHUB_EVENT_NAME","pull_request"), ("RUNNER_ENVIRONMENT","self-hosted")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_runner({**allowed, key:invalid})

    def test_timeout_classification_does_not_return_raw_text(self):
        self.assertEqual(native_failure_category("Please approve login request for synthetic-user"), "authentication_required")
        self.assertEqual(native_failure_category("Another trading session is active"), "competing_session")
        self.assertEqual(native_failure_category("Unable to connect to server"), "gateway_connection_error")
        self.assertEqual(native_failure_category("random private string"), "unclassified")

    def test_cap_requires_real_contract_snapshot_and_new_halt(self):
        strategy = {"symbol": "FIXTURE", "currency": "USD"}
        runner = Mock(mode="PAPER")
        runner.broker.strategy_contract.return_value = {"conid":"123"}
        runner.broker.strategy_snapshot.return_value = {"authenticated":True,"timestamp":"123"}
        runner.serialized.return_value = nullcontext()
        runner.store.control_state.side_effect = [
            {"global_halt":False}, {"global_halt":True,"alert":"No margin or leverage"}
        ]
        runner._pre_trade_check.side_effect = Rejected("超过可用现金/分配资本")
        verify_cap([SimpleNamespace(strategy_runner=runner)], strategy)
        runner._pre_trade_check.assert_called_once_with(strategy,"ENTRY",{"conid":"123"},10**9)

    def test_cap_does_not_pass_on_missing_quote_or_existing_halt(self):
        runner = Mock(mode="PAPER")
        runner.broker.strategy_contract.return_value = {"conid":"123"}
        runner.broker.strategy_snapshot.return_value = {"authenticated":True,"timestamp":"123"}
        runner.serialized.return_value = nullcontext()
        strategy = {"symbol": "FIXTURE", "currency":"USD"}
        runner.store.control_state.return_value = {"global_halt":True}
        with self.assertRaisesRegex(RuntimeError, "new global halt"):
            verify_cap([SimpleNamespace(strategy_runner=runner)], strategy)
        runner._pre_trade_check.assert_not_called()
        runner.store.control_state.return_value = {"global_halt":False}
        runner._pre_trade_check.side_effect = Rejected("行情连接已断开，策略订单已阻止")
        with self.assertRaises(Rejected):
            verify_cap([SimpleNamespace(strategy_runner=runner)], strategy)

    def test_credentials_only_distinct_paper_username_and_password(self):
        self.assertEqual(paper_credentials(json.dumps({"username":"syntheticpaper","password":"fixture"})),
                         ("syntheticpaper","fixture"))
        cases = [{"username":"syntheticlive","password":"fixture"},
                 {"username":"paper","password":""}, {"username":"paper","password":"fixture\n"},
                 {"username":"paper","password":"fixture","live":True}, []]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                paper_credentials(json.dumps(value))


if __name__ == "__main__":
    unittest.main()
