"""Meaningful arithmetic/period/overlap guards; all data is synthetic."""
import gzip,json,tempfile,unittest
from pathlib import Path
from audit.opportunities import load,periods,scenario

def plan():
 return {'id':'P','name':'synthetic','baseline_minutes':[10,10,10],'new_minutes_when_covered':[2,2,2],'replaceable_fraction':[.5,.5,.5],'maintenance_minutes_per_event':[1,1,1],'setup_minutes':[10,10,10]}

class OpportunityTests(unittest.TestCase):
 def test_partial_coverage_remaining_work_and_setup_are_charged(self):
  # Two events: old20; new uncovered10+covered2+maintenance2+setup10=24.
  x=scenario(plan(),2);self.assertEqual(x['after_with_setup_minutes'],24);self.assertEqual(x['net_minutes'],-4);self.assertEqual(x['break_even_events'],4)
 def test_no_coverage_cannot_create_savings_and_no_events_no_setup(self):
  p=plan();p['replaceable_fraction']=[0,0,0]
  self.assertEqual(scenario(p,2)['net_minutes'],-12);self.assertIsNone(scenario(p,2)['break_even_events']);self.assertEqual(scenario(p,0)['after_with_setup_minutes'],0)
 def test_periods_conserve_counts_and_charge_setup_once_across_years(self):
  es=[{'plan_id':'P','date_local':'2024-12-31'},{'plan_id':'P','date_local':'2025-01-02'},{'plan_id':'P','date_local':'2025-02-01'}]
  weekly=periods(es,[plan()],'week');monthly=periods(es,[plan()],'month')
  for rows in [weekly,monthly]:
   self.assertEqual(sum(r['audited_events'] for r in rows),3);self.assertEqual(sum(r['setup_minutes_assumed'] for r in rows),10)
   self.assertAlmostEqual(sum(r['net_after_setup_minutes_assumed'] for r in rows),scenario(plan(),3)['net_minutes'])
  self.assertEqual(weekly[0]['period_start'],'2024-12-30');self.assertEqual(weekly[0]['audited_events'],2)
 def test_reused_source_message_is_not_a_second_saving_event(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);model=root/'m.json';ledger=root/'e.gz';model.write_text(json.dumps({'plans':[plan()]}))
   es=[{'event_id':i,'plan_id':'P','date_local':'2026-10-01','measured_minutes':None,'evidence':[{'message_ref':'same'}]} for i in ['a','b']]
   with gzip.open(ledger,'wt') as f:json.dump({'events':es},f)
   with self.assertRaises(ValueError):load(model,ledger)
 def test_sensitivity_bounds_are_ordered_and_input_ranges_validated(self):
  p=plan();p.update(baseline_minutes=[5,10,20],new_minutes_when_covered=[1,2,4],replaceable_fraction=[.3,.5,.8],maintenance_minutes_per_event=[.5,1,2],setup_minutes=[5,10,20])
  self.assertLessEqual(scenario(p,3,'conservative')['net_minutes'],scenario(p,3)['net_minutes']);self.assertGreaterEqual(scenario(p,3,'optimistic')['net_minutes'],scenario(p,3)['net_minutes'])
  with self.assertRaises(ValueError):scenario(p,-1)

if __name__=='__main__':unittest.main()
