import json
import tempfile
import unittest
from pathlib import Path

from audit.economics import evaluate, load_scenarios, net_weekly_minutes


class EconomicsTests(unittest.TestCase):
    def setUp(self):
        self.c = {
            "id": "test", "name_zh": "synthetic fixture",
            "checks_per_week": {"low": 0, "central": 10, "high": 20},
            "automation_fraction": {"low": 0.5, "central": 0.5, "high": 1},
            "manual_minutes_per_check": 5, "review_minutes_per_check": 2,
            "maintenance_minutes_per_week": 3, "exception_minutes_per_week": 2,
            "build_minutes": {"central": 60}, "validation_gate": "fixture",
        }

    def test_partial_coverage_review_and_costs(self):
        self.assertEqual(net_weekly_minutes(self.c, "central"), 10)
        result = evaluate(self.c)
        self.assertEqual(result["central_payback_weeks"], 6)
        self.assertEqual(result["central_annual_net_hours_after_build"], 7.67)
        self.assertEqual(result["net_minutes_per_week"]["low"], -5)

    def test_negative_savings_do_not_get_a_payback(self):
        self.c["review_minutes_per_check"] = 8
        self.assertIsNone(evaluate(self.c)["central_payback_weeks"])

    def test_coverage_and_numeric_validation(self):
        for value in (1.2, -0.2, float("nan"), True):
            with self.subTest(value=value):
                self.c["automation_fraction"]["central"] = value
                with self.assertRaises(ValueError):
                    evaluate(self.c)

    def test_zero_coverage_never_claims_savings(self):
        self.c["automation_fraction"]["central"] = 0
        result = evaluate(self.c)
        self.assertEqual(result["net_minutes_per_week"]["central"], -5)
        self.assertIsNone(result["weekly_checks_to_break_even_within_12_weeks"])

    def test_negative_cost_cannot_be_hidden_in_positive_overhead(self):
        self.c["maintenance_minutes_per_week"] = -2
        self.c["exception_minutes_per_week"] = 10
        with self.assertRaises(ValueError):
            evaluate(self.c)


    def test_load_scenarios_requires_unmeasured_assumption_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scenarios.json"
            for payload in ({}, {"status": "measured", "candidates": []},
                            {"status": None, "candidates": []}):
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    load_scenarios(path)
            path.write_text(json.dumps({
                "status": "illustrative_assumptions_not_user_measurements",
                "candidates": [self.c],
            }), encoding="utf-8")
            data, results = load_scenarios(path)
            self.assertEqual(data["candidates"][0]["id"], "test")
            self.assertEqual(results[0]["central_payback_weeks"], 6)

    def test_each_invalid_numeric_input_fails_closed(self):
        fields = {
            "frequency": ("checks_per_week", "central"),
            "manual": ("manual_minutes_per_check",),
            "review": ("review_minutes_per_check",),
            "maintenance": ("maintenance_minutes_per_week",),
            "exceptions": ("exception_minutes_per_week",),
            "build": ("build_minutes", "central"),
        }
        for name, path in fields.items():
            for value in (True, False, None, "5", -1, float("inf"), float("-inf"), float("nan")):
                with self.subTest(field=name, value=value):
                    self.setUp()
                    target = self.c if len(path) == 1 else self.c[path[0]]
                    target[path[-1]] = value
                    with self.assertRaisesRegex(ValueError, name):
                        net_weekly_minutes(self.c, "central")

    def test_fraction_requires_a_finite_number(self):
        for value in (False, None, "0.5", float("inf"), float("-inf")):
            with self.subTest(value=value):
                self.c["automation_fraction"]["central"] = value
                with self.assertRaisesRegex(ValueError, "automation_fraction"):
                    net_weekly_minutes(self.c, "central")

    def test_equal_manual_and_review_costs_cannot_break_even(self):
        self.c["review_minutes_per_check"] = 5
        self.c["maintenance_minutes_per_week"] = 0
        self.c["exception_minutes_per_week"] = 0
        result = evaluate(self.c)
        self.assertEqual(result["net_minutes_per_week"], {"low": 0, "central": 0, "high": 0})
        self.assertIsNone(result["central_payback_weeks"])
        self.assertIsNone(result["weekly_checks_to_break_even_within_12_weeks"])
        self.assertEqual(result["central_annual_net_hours_after_build"], -1)

    def test_break_even_twelve_weeks_and_annual_build_cost(self):
        original = json.loads(json.dumps(self.c))
        result = evaluate(self.c)
        # (5 overhead + 60 build / 12) / (0.5 coverage * 3 savings)
        self.assertEqual(result["weekly_checks_to_break_even_within_12_weeks"], 6.67)
        self.assertEqual(result["net_minutes_per_week"], {"low": -5, "central": 10, "high": 55})
        self.assertEqual(result["central_annual_net_hours_after_build"], 7.67)
        self.assertEqual(result["status"], "illustrative_assumptions_not_user_measurements")
        self.assertEqual(result["validation_gate"], "fixture")
        self.assertEqual(self.c, original)

    def test_empty_scenario_and_malformed_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scenarios.json"
            payload = {"status": "illustrative_assumptions_not_user_measurements", "candidates": []}
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(load_scenarios(path), (payload, []))
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                load_scenarios(path)


if __name__ == "__main__":
    unittest.main()
