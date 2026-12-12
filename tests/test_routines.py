"""Guards for responsibility-led routine forecasts; no account/user measurements."""
import copy,json,unittest
from audit.routines import ROOT,project,validate,validate_cost_steps

def r():
 return {'id':'R','why_routine':'ongoing contract','cadence_basis':'explicit weekly requirement','evidence_refs':['one'],'frequency_from_prompt_count':False,'cycles_per_year':52,'before_minutes':[10,10,10],'after_minutes':[4,4,4],'maintenance_minutes':[1,1,1],'setup_minutes':[40,40,40],'added_monthly_minutes':[0,0,0],'added_annual_minutes':[0,0,0]}

class RoutineTests(unittest.TestCase):
 def test_delivered_step_budgets_match_all_model_totals_and_reject_drift(self):
  model={'routines':[r()]}
  steps={'assumptions_only':True,'routines':[{'id':'R','before':[{'step':'manual review','minutes':10}],'after':[{'step':'automated review','minutes':4}],'maintenance_per_cycle':1,'added_monthly':0,'added_annual':0,'setup':40}]}
  validate_cost_steps(model,steps)
  bad=copy.deepcopy(steps);bad['routines'][0]['after'][0]['minutes']+=1
  with self.assertRaises(ValueError):validate_cost_steps(model,bad)
 def test_one_explicit_weekly_need_does_not_require_repeated_questions(self):
  x=r();validate({'routines':[x]},{'records':[{'message_ref':'one'}]})
  p=project(x);self.assertEqual(p['annual_saved_min'],260);self.assertEqual(p['first_year_net_min'],220);self.assertAlmostEqual(p['monthly_saved_min'],260/12)
 def test_new_control_adds_cost_instead_of_claiming_saved_old_work(self):
  p=project(r(),baseline='new_coverage');self.assertEqual(p['annual_before_min'],0);self.assertEqual(p['annual_after_min'],260);self.assertEqual(p['first_year_net_min'],-300)
 def test_existing_automation_creates_no_incremental_reimplementation_benefit(self):
  p=project(r(),baseline='already_covered');self.assertEqual(p['annual_saved_min'],0);self.assertEqual(p['first_year_net_min'],0);self.assertEqual(p['setup_min'],0)
 def test_annual_tax_pack_includes_monthly_filing_and_annual_maintenance(self):
  x=r();x.update(cycles_per_year=1,before_minutes=[150]*3,after_minutes=[45]*3,maintenance_minutes=[15]*3,setup_minutes=[60]*3,added_monthly_minutes=[3]*3)
  p=project(x);self.assertEqual(p['annual_after_min'],96);self.assertEqual(p['annual_saved_min'],54);self.assertEqual(p['first_year_net_min'],-6);self.assertEqual(p['monthly_after_min'],8)
 def test_missing_evidence_or_chat_count_cadence_is_rejected(self):
  x=r();x['frequency_from_prompt_count']=True
  with self.assertRaises(ValueError):validate({'routines':[x]},{'records':[{'message_ref':'one'}]})
  x=r();x['cadence_basis']=''
  with self.assertRaises(ValueError):validate({'routines':[x]},{'records':[{'message_ref':'one'}]})
 def test_invalid_states_and_nonfinite_costs_are_rejected(self):
  with self.assertRaises(ValueError):project(r(),baseline='observed_without_measurement')
  x=r();x['setup_minutes']=[0,float('inf'),float('inf')]
  with self.assertRaises(ValueError):validate({'routines':[x]},{'records':[{'message_ref':'one'}]})

if __name__=='__main__':unittest.main()
