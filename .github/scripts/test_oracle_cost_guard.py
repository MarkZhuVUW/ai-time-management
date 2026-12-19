import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import oci

import oracle_cost_guard as guard


def cost_row(value, currency="NZD"):
    return SimpleNamespace(computed_amount=value, currency=currency,
                           service="Compute", region="example-region",
                           time_usage_ended=None)


class CostGuardTests(unittest.TestCase):
    def test_unavailable_or_invalid_amount_never_becomes_zero(self):
        for value in (None, "NaN", "Infinity", "invalid"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                guard.amount(value)

    def test_credit_cannot_hide_a_positive_charge(self):
        result = guard.summarize_cost([cost_row("0.02"), cost_row("-0.02")])
        self.assertEqual(result["totals"], {"NZD": "0.00"})
        self.assertEqual(len(result["positive_cost_rows"]), 1)

    def test_billing_currencies_are_kept_separate(self):
        result = guard.summarize_cost([cost_row("1", "NZD"), cost_row("2", "USD")])
        self.assertEqual(result["totals"], {"NZD": "1", "USD": "2"})
        with self.assertRaises(ValueError):
            guard.summarize_cost([cost_row(0, None)])

    def test_empty_cost_response_stays_unavailable(self):
        result = guard.summarize_cost([])
        self.assertFalse(result["data_available"])
        self.assertEqual(result["totals"], {})

    def budget(self, **changes):
        fields = dict(id="synthetic-budget", display_name=guard.BUDGET_NAME,
                      lifecycle_state="ACTIVE", target_type="COMPARTMENT",
                      targets=["synthetic-tenancy"], reset_period="MONTHLY", amount=1,
                      freeform_tags=dict(guard.TAGS))
        return SimpleNamespace(**{**fields, **changes})

    def rule(self, kind):
        return SimpleNamespace(id=kind, display_name="zero-spend-" + kind.lower(),
                               lifecycle_state="ACTIVE", type=kind, threshold=0.01,
                               threshold_type="ABSOLUTE", recipients="owner@example.com",
                               freeform_tags=dict(guard.TAGS))

    def client(self, budget, rules):
        client = Mock()
        client.list_budgets.return_value.data = [budget]
        client.get_budget.return_value = SimpleNamespace(data=budget, headers={"etag": "version"})
        client.list_alert_rules.return_value.data = rules
        return client

    def listing(self, call, **kwargs):
        return call(**kwargs).data

    def test_repeated_reconciliation_preserves_valid_alerts(self):
        budget = self.budget()
        client = self.client(budget, [self.rule("ACTUAL"), self.rule("FORECAST")])
        with patch.object(oci.budget, "BudgetClient", return_value=client):
            for _ in range(2):
                _, changes = guard.ensure_alerts({"tenancy": "synthetic-tenancy"},
                    "owner@example.com", True, self.listing)
                self.assertEqual(changes, [])
        client.create_budget.assert_not_called()
        client.update_budget.assert_not_called()
        client.create_alert_rule.assert_not_called()
        client.update_alert_rule.assert_not_called()

    def test_missing_rules_require_explicit_repair(self):
        client = self.client(self.budget(), [])
        with patch.object(oci.budget, "BudgetClient", return_value=client), self.assertRaises(RuntimeError):
            guard.ensure_alerts({"tenancy": "synthetic-tenancy"},
                                "owner@example.com", False, self.listing)
        client.create_alert_rule.assert_not_called()

    def test_repair_creates_both_rules_once_and_checks_readback(self):
        rules = []
        client = self.client(self.budget(), rules)

        def create_rule(budget_id, details, **kwargs):
            values = oci.util.to_dict(details)
            rules.append(SimpleNamespace(id=details.type, lifecycle_state="ACTIVE", **values))

        client.create_alert_rule.side_effect = create_rule
        with patch.object(oci.budget, "BudgetClient", return_value=client):
            _, changes = guard.ensure_alerts({"tenancy": "synthetic-tenancy"},
                "owner@example.com", True, self.listing)
        self.assertEqual(len(changes), 2)
        self.assertEqual({rule.type for rule in rules}, {"ACTUAL", "FORECAST"})
        self.assertTrue(all(guard.rule_matches(rule, rule.type, "owner@example.com") for rule in rules))

    def test_unexpected_budget_target_prevents_repair(self):
        client = self.client(self.budget(targets=["another-compartment"]), [])
        with patch.object(oci.budget, "BudgetClient", return_value=client), self.assertRaises(RuntimeError):
            guard.ensure_alerts({"tenancy": "synthetic-tenancy"},
                                "owner@example.com", True, self.listing)
        client.update_budget.assert_not_called()
        client.create_alert_rule.assert_not_called()

    def test_duplicate_budget_prevents_new_creation(self):
        client = self.client(self.budget(), [])
        client.list_budgets.return_value.data = [self.budget(), self.budget()]
        with patch.object(oci.budget, "BudgetClient", return_value=client), self.assertRaises(RuntimeError):
            guard.ensure_alerts({"tenancy": "synthetic-tenancy"},
                                "owner@example.com", True, self.listing)
        client.create_budget.assert_not_called()

    def test_cost_audit_reads_later_pages(self):
        client = Mock()
        client.request_summarized_usages.side_effect = [
            SimpleNamespace(data=SimpleNamespace(items=[cost_row(0)]),
                            headers={"opc-next-page": "second"}),
            SimpleNamespace(data=SimpleNamespace(items=[cost_row("0.01")]), headers={}),
            SimpleNamespace(data=SimpleNamespace(items=[]), headers={}),
        ]
        with patch.object(oci.usage_api, "UsageapiClient", return_value=client), \
                patch.object(guard, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 15, 13, 25, tzinfo=timezone.utc)
            result = guard.audit_cost({"tenancy": "synthetic-tenancy"})
        self.assertEqual(result["rows"], 2)
        self.assertEqual(len(result["positive_cost_rows"]), 1)
        calls = client.request_summarized_usages.call_args_list
        self.assertEqual(calls[1].kwargs, {"page": "second"})
        daily, hourly = calls[0].args[0], calls[-1].args[0]
        self.assertEqual(daily.granularity, "DAILY")
        self.assertEqual(hourly.granularity, "HOURLY")
        self.assertEqual(daily.time_usage_ended, hourly.time_usage_started)
        self.assertEqual(hourly.time_usage_ended.hour, 13)
        self.assertLessEqual((hourly.time_usage_ended - hourly.time_usage_started).total_seconds(), 36 * 3600)


if __name__ == "__main__":
    unittest.main()

