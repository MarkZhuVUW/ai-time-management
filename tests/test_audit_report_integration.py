"""End-to-end report artifacts using only fictional source records."""
import csv
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from audit import opportunities, routines


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def write_gzip(path, value):
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump(value, stream)


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


class ReportIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def assert_png(self, path):
        self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(path.stat().st_size, 1000)

    def test_historical_opportunities_exports_reconcile_across_artifacts(self):
        model = {"plans": [{
            "id": "P", "name": "Fixture workflow", "short": "Fixture",
            "baseline_minutes": [12, 15, 18],
            "new_minutes_when_covered": [2, 3, 4],
            "replaceable_fraction": [.25, .5, .75],
            "maintenance_minutes_per_event": [1, 2, 3],
            "setup_minutes": [5, 8, 12],
        }]}
        events = {"events": [
            {"event_id": "a", "plan_id": "P", "date_local": "2024-12-31",
             "measured_minutes": None, "evidence": [{"message_ref": "fixture1"}]},
            {"event_id": "b", "plan_id": "P", "date_local": "2025-01-02",
             "measured_minutes": None, "evidence": [{"message_ref": "fixture2"}]},
        ]}
        source = self.root / "history-data"
        source.mkdir()
        write_gzip(source / "history-analysis.json.gz", {"metrics": {
            "monthly_counts": {"2024-12": 3, "2025-01": 4},
            "monthly_inferred_sessions": {"2024-12": 1, "2025-01": 2},
            "weekly_counts": {"2025-W01": 7},
            "weekly_inferred_sessions": {"2025-W01": 2}}})
        m, e, out = self.root / "model.json", self.root / "events.json.gz", self.root / "reports"
        write_json(m, model)
        write_gzip(e, events)
        with patch.object(opportunities, "ROOT", self.root):
            result = opportunities.generate(m, e, out)
        # 2 × 15 before, 2 × (7.5 + 1.5 + 2) after, 8 setup → 0 net.
        central = result["plans"][0]["central"]
        self.assertEqual((central["before_minutes"], central["after_operations_minutes"],
                          central["setup_minutes"], central["net_minutes"]), (30, 22, 8, 0))
        self.assertIsNone(result["combined_portfolio_savings"])
        self.assertEqual(result["future_weekly_or_monthly_time_savings"], "unknown_no_extrapolation")
        self.assertEqual(json.loads((out / "summary.json").read_text()), result)
        for filename in ("audited-weekly.csv", "audited-monthly.csv"):
            rows = read_rows(out / filename)
            self.assertEqual(sum(int(r["audited_events"]) for r in rows), 2)
            self.assertEqual(sum(float(r["setup_minutes_assumed"]) for r in rows), 8)
            self.assertEqual(sum(float(r["net_after_setup_minutes_assumed"]) for r in rows), 0)
        self.assertEqual(sum(int(r["observed_user_messages"]) for r in read_rows(out / "all-history-monthly-counts.csv")), 7)
        for name in ("per-event-before-after", "historical-before-after", "historical-net-scenarios",
                     "weekly-audited-events-and-time", "monthly-audited-events-and-time", "all-history-activity"):
            self.assert_png(out / (name + ".png"))
        with (out / "time-audit.xlsx").open("rb") as stream:
            wb = load_workbook(stream, read_only=True, data_only=True)
            try:
                self.assertEqual(len(wb.sheetnames), 6)
                self.assertEqual(list(wb["方案耗时假设"].values)[1][:3], ("P", "Fixture workflow", 2))
            finally:
                wb.close()
        self.assertIn("not measured savings", (out / "REPORT.zh-CN.md").read_text())

    def test_routines_csv_workbook_and_plots_include_setup_and_distinct_baselines(self):
        model = {"selection_principle": "synthetic responsibility", "no_aggregate_savings": "possible overlap",
                 "routines": [{
                     "id": "R", "name": "Fixture review", "why_routine": "fixture contract",
                     "cadence": "weekly", "cadence_basis": "fixture weekly contract", "evidence_level": "fixture",
                     "evidence_refs": ["fixture-ref"], "frequency_from_prompt_count": False,
                     "cycles_per_year": 52, "before_minutes": [13, 15, 17],
                     "after_minutes": [4, 5, 6], "maintenance_minutes": [1, 2, 3],
                     "setup_minutes": [10, 20, 30], "added_monthly_minutes": [1, 2, 3],
                     "added_annual_minutes": [4, 6, 8]}]}
        steps = {"assumptions_only": True, "routines": [{
            "id": "R", "before": [{"step": "manual", "minutes": 15}],
            "after": [{"step": "review", "minutes": 5}], "maintenance_per_cycle": 2,
            "added_monthly": 2, "added_annual": 6, "setup": 20}]}
        m, e, s, out = [self.root / name for name in ("model.json", "evidence.json.gz", "steps.json", "reports")]
        write_json(m, model)
        write_gzip(e, {"records": [{"message_ref": "fixture-ref"}]})
        write_json(s, steps)
        with patch.object(routines, "ROOT", self.root):
            result = routines.generate(m, e, out, s)
        # 780 annual manual, 364 cycle expense + 24 monthly + 6 annual = 394, setup 20.
        self.assertEqual(result["results"][0]["central"]["first_year_net_min"], 366)
        self.assertIsNone(result["aggregate_savings"])
        rows = {r["baseline_state"]: r for r in read_rows(out / "baseline-state-comparison.csv")}
        self.assertEqual(float(rows["manual_equivalent"]["first_year_net_min"]), 366)
        self.assertEqual(float(rows["new_coverage"]["first_year_net_min"]), -414)
        self.assertEqual(float(rows["already_covered"]["first_year_net_min"]), 0)
        self.assertEqual(json.loads((out / "summary.json").read_text()), result)
        for name in ("routine-week-month.png", "routine-first-year.png"):
            self.assert_png(out / name)
        with (out / "routine-analysis.xlsx").open("rb") as stream:
            wb = load_workbook(stream, read_only=True, data_only=True)
            try:
                self.assertEqual(set(wb.sheetnames), {"先读口径", "Routine周月预算", "三种当前基线情形", "未测步骤预算"})
                self.assertEqual(len(list(wb["三种当前基线情形"].values)), 4)
            finally:
                wb.close()
        self.assertIn("not measured savings", (out / "REPORT.zh-CN.md").read_text())
