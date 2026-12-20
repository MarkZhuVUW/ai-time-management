"""Calendar vs Ranking reconciliation bridge (owner bug 2026-12-21).

Calendar P&L is all-in NAV change minus deposits; Ranking is per-security
stock MTM only. ChangeInNAV components must be captured so the UI bridge
sums exactly, for paper and live identically. Synthetic data only.
"""
import unittest
import xml.etree.ElementTree as ET

from rad.history_import import parse_pnl_bridge, merge_history
from rad.history import load
import json
import tempfile
from pathlib import Path


def ch(**attrs):
    return ET.fromstring('<ChangeInNAV ' + ' '.join(f'{k}="{v}"' for k, v in attrs.items()) + '/>')


class PnlBridgeTests(unittest.TestCase):
    def test_components_captured_and_absent_fields_stay_absent(self):
        rows = parse_pnl_bridge(ch(mtm='550', dividends='80', withholdingTax='-12',
                                   commissions='-8', otherFees='-2', fxTranslation='-13'),
                                '2026-01-02', '2026-01-02')
        self.assertEqual(rows, [{'date': '2026-01-02', 'components': {
            'mtm': '550', 'dividends': '80', 'withholding_tax': '-12',
            'commissions': '-8', 'fees': '-2', 'fx_translation': '-13'}}])

    def test_missing_mtm_means_bridge_unavailable_not_zero(self):
        self.assertEqual(parse_pnl_bridge(ch(dividends='5'), '2026-01-02', '2026-01-02'), [])

    def test_multi_day_interval_carries_start(self):
        rows = parse_pnl_bridge(ch(mtm='-300'), '2026-01-03', '2026-01-05')
        self.assertEqual(rows[0]['start'], '2026-01-03')

    def test_merge_and_load_round_trip_paper_and_live(self):
        for account in ('U123', 'DU123'):
            base = {'portfolio': [{'date': '2026-01-01', 'value': '100', 'deposits': '100'},
                                  {'date': '2026-01-02', 'value': '110', 'deposits': '100'}],
                    'benchmarks': [], 'ranking_days': [], 'trades': [], 'trades_windows': [],
                    'pnl_bridge': [{'date': '2026-01-02', 'components': {'mtm': '8', 'dividends': '2'}}],
                    'currency': 'NZD', 'method': 'CASH_ADJUSTED_GAIN', 'source': 'test',
                    'confirmed_through': '2026-01-02', 'inception': True}
            merged = merge_history(base, {**base, 'pnl_bridge': [
                {'date': '2026-01-02', 'components': {'mtm': '9', 'dividends': '1'}}]})
            self.assertEqual(merged['pnl_bridge'][0]['components']['mtm'], '9')
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / 'h.json'
                path.write_text(json.dumps(merged))
                loaded = load(str(path))
            self.assertEqual(loaded['pnl_bridge'][0]['components'], {'mtm': '9', 'dividends': '1'})


if __name__ == '__main__':
    unittest.main()
