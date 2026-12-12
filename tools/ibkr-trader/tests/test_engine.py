import copy
import json
from pathlib import Path
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch
from rad.engine import Engine
from rad.journal import Journal
from rad.risk import Rejected
from fakes import FakeBroker, ORDER


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'state.json'
        self.now=100
        self.b=FakeBroker(clock=lambda:self.now)
        self.e=Engine(self.b,Journal(self.path),{'USD':'2'},clock=lambda:self.now)
        self.e.halt(False)

    def preview(self): return self.e.preview(ORDER)

    def release(self):
        self.b.rows=[{'id':'123','status':'Filled','active':False,'ref':self.b.last_ref}]
        self.e.reconcile()
        self.b.rows=[]

    def test_cash_preview_no_submission(self):
        r=self.preview();self.assertEqual(r['debit_nzd'],'404.00');self.assertEqual(self.b.submit_calls,0)

    def test_duplicate_concurrent_and_restart(self):
        p=self.preview()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.e.submit(p['token'],'确认模拟交易'),range(4)))
        self.assertTrue(all(r['order_id']=='123' for r in results));self.assertEqual(self.b.submit_calls,1)
        restored=Engine(self.b,Journal(self.path),{'USD':'2'})
        self.assertTrue(restored.journal.data['halted'])
        self.assertEqual(restored.submit(p['token'],'ignored')['order_id'],'123')

    def test_submit_checks_confirmation_expiry_and_new_cash(self):
        p=self.preview()
        with self.assertRaises(Rejected):self.e.submit(p['token'],'yes')
        self.b.cash['USD']['balance']='200'
        with self.assertRaises(Rejected):self.e.submit(p['token'],'确认模拟交易')
        self.assertEqual(self.b.submit_calls,0)
        self.now=131
        with self.assertRaises(Rejected):self.e.submit(p['token'],'确认模拟交易')
        with self.assertRaises(Rejected):self.e.submit('missing','确认模拟交易')

    def test_recheck_after_whatif_and_fx_change(self):
        self.b.change=lambda:self.b.cash['USD'].update(settled='0')
        with self.assertRaises(Rejected):self.preview()
        self.b.change=None;self.b.cash['USD']['settled']='500'
        p=self.preview();self.b.cash['USD']['fx_nzd']='2.01'
        with self.assertRaises(Rejected):self.e.submit(p['token'],'确认模拟交易')

    def test_quote_expires_during_whatif_and_zero_commission(self):
        self.b.fee='0';self.preview()
        self.b.change=lambda:setattr(self,'now',self.now+16)
        with self.assertRaises(Rejected):self.preview()

    def test_halt_unknown_does_not_retry_and_reconcile_requires_ref(self):
        p=self.preview();self.b.response=TimeoutError()
        with self.assertRaises(Rejected):self.e.submit(p['token'],'确认模拟交易')
        self.assertTrue(self.e.journal.unresolved());self.assertTrue(self.e.state()['halted'])
        self.assertEqual(self.e.submit(p['token'],'确认模拟交易')['state'],'pending')
        with self.assertRaises(Rejected):self.e.halt(False)
        self.assertTrue(self.e.reconcile()['unresolved'])
        self.b.rows=[{'id':'123','status':'Submitted','active':True,'ref':self.b.last_ref}]
        self.assertTrue(self.e.reconcile()['unresolved'])
        self.b.rows[0].update(status='Filled',active=False)
        self.assertFalse(self.e.reconcile()['unresolved'])
        self.e.halt(False);self.assertEqual(self.b.submit_calls,1)
        self.b.rows[0]['active']=True
        with self.assertRaises(Rejected):self.preview()

    def test_warning_confirm_reject_expired_and_failure(self):
        self.b.response=[{'id':'warn-1','message':['SYNTHETIC warning']}]
        p=self.preview();r=self.e.submit(p['token'],'确认模拟交易')
        self.assertEqual(r['state'],'warning');self.assertTrue(self.e.journal.data['halted'])
        self.assertEqual(self.e.warning(p['token'],True)['state'],'accepted')
        with self.assertRaises(Rejected):self.e.warning(p['token'],True)
        self.release()
        self.e.halt(False);p=self.preview();self.e.submit(p['token'],'确认模拟交易')
        self.assertEqual(self.e.warning(p['token'],False)['state'],'rejected')
        self.e.halt(False);p=self.preview();self.e.submit(p['token'],'确认模拟交易');self.now+=31
        with self.assertRaises(Rejected):self.e.warning(p['token'],True)
        self.b.offline=True
        with self.assertRaises(Rejected):self.e.warning(p['token'],False)

    def test_invalid_responses_and_field_validation(self):
        for response in [{},[{}],[{},{}]]:
            self.e.journal.data['requests']={};self.e.journal.halt(False)
            self.b.response=response;p=self.preview()
            self.assertEqual(self.e.submit(p['token'],'确认模拟交易')['state'],'unknown')
        for order in [{}, {**ORDER,'bad':1},{**ORDER,'conid':'bad'},{**ORDER,'quantity':'0'}]:
            with self.assertRaises(Rejected):self.e.normalize(order)
        with self.assertRaises(Rejected):self.e.halt('false')

    def test_expensive_fee_deviant_quote_live_gate_and_halt(self):
        self.b.fee='3'
        with self.assertRaises(Rejected):self.preview()
        self.b.fee='1'
        with self.assertRaises(Rejected):self.e.preview({**ORDER,'price':'120'})
        self.b.paper=False
        with self.assertRaises(Rejected):self.preview()
        with self.assertRaises(Rejected):self.e.cancel('123')
        self.e.live_enabled=True;p=self.preview()
        self.assertEqual(self.e.submit(p['token'],'确认真实交易')['state'],'accepted')
        self.e.halt(True)
        with self.assertRaises(Rejected):self.preview()

    def test_cancellation_does_not_release_cash_until_broker(self):
        with self.assertRaises(Rejected):self.e.cancel('../bad')
        with self.assertRaises(Rejected):self.e.cancel('123')
        self.b.rows=[{'id':'123','active':True}]
        self.e.halt(True);self.assertEqual(self.e.cancel('123')['state'],'cancel_requested')
        self.assertTrue(self.b.rows[0]['active'])
        with patch.object(self.b,'cancel',side_effect=TimeoutError()):
            with self.assertRaises(Rejected):self.e.cancel('123')

    def test_disk_fence_failure_prevents_broker_call(self):
        p=self.preview()
        with patch('rad.journal.os.replace',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.e.submit(p['token'],'确认模拟交易')
        self.assertEqual(self.b.submit_calls,0)
        self.assertFalse(self.e.journal.unresolved())
        self.assertEqual(list(self.path.parent.glob('.pending-*')),[])
        self.assertEqual(self.path.stat().st_mode&0o777,0o600)

    def test_corrupt_journal_fails_closed(self):
        self.path.write_text('{"requests": [], "halted": false}')
        with self.assertRaises(Rejected):Journal(self.path)

    def test_acceptance_is_not_cash_release_and_terminal_requires_new_ledger(self):
        p=self.preview();self.e.submit(p['token'],'确认模拟交易')
        # Even if the new order has not appeared in the broker window yet, no
        # second buy may spend the same apparently unchanged settled cash.
        with self.assertRaises(Rejected):self.preview()
        self.assertTrue(self.e.reconcile()['unresolved'])
        self.b.rows=[{'id':'123','status':'Filled','active':False,'ref':self.b.last_ref}]
        original=self.b.snapshot
        with patch.object(self.b,'snapshot',side_effect=lambda:{**original(),'timestamp':'99'}):
            self.assertTrue(self.e.reconcile()['unresolved'])
        self.assertFalse(self.e.reconcile()['unresolved'])
        self.assertFalse(self.e.reconcile()['unresolved'])
        self.preview()
