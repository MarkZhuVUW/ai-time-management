import copy
import json
from pathlib import Path
import tempfile
import unittest
from rad.history import load
from rad.risk import Rejected
from fakes import history_fixture


class HistoryTests(unittest.TestCase):
    def test_empty_and_valid(self):
        self.assertEqual(load(None)['portfolio'],[])
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'history.json';path.write_text(json.dumps(history_fixture()))
            self.assertEqual(load(path)['portfolio'][-1]['value'],'13000')

    def test_bad_provenance_dates_and_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'history.json'
            for mutate in [lambda d:d.update(currency='USD'),lambda d:d.update(method='TWR'),lambda d:d.update(source=''),
                           lambda d:d['portfolio'].append(d['portfolio'][0]),lambda d:d['portfolio'][0].update(date='2026-1-1'),
                           lambda d:d['benchmarks'][0].update(method='PRICE'),lambda d:d['benchmarks'][0].update(id='unknown'),
                           lambda d:d['benchmarks'].append(d['benchmarks'][0]),lambda d:d['benchmarks'][0].update(source=''),
                           lambda d:d['portfolio'][0].update(value='NaN')]:
                data=history_fixture();mutate(data);path.write_text(json.dumps(data))
                with self.assertRaises((Rejected,ValueError)):load(path)
