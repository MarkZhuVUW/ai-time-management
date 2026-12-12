import base64,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Invalid,Conflict
from control.operations import Operations
KEY=base64.b64encode(bytes(range(1,33))).decode()
class TestRegistry(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.now=1000000
        self.store=Store(Path(t.name)/"db",lambda:self.now);self.ops=Operations(self.store)
        self.uid=self.store.add_user({"email":"one@example.org"})
        self.pid=self.store.add_plan(dict(name="Test",price_cents=500,currency="NZD",days=30,quota_gb=10,device_limit=1))
    def test_node(self):
        data=dict(name="Sydney",region="AU",endpoint="192.0.2.1:51820",public_key=KEY,capacity=10)
        id=self.ops.add_node(data)
        with self.assertRaises(Conflict):self.ops.add_node(data)
        with self.assertRaises(Invalid):self.ops.add_node({**data,"endpoint":"https://bad"})
        obs=dict(id="one",node_id=id,observed=self.now,status="reachable",source="fixture",rtt_ms=50)
        self.ops.observe(obs);self.assertIsNone(self.ops.nodes()[0]["last_imported_observation"])
        self.ops.observe({**obs,"id":"two","source":"operator-import"})
        self.assertTrue(self.ops.observe({**obs,"id":"two","source":"operator-import"})["duplicate"])
        self.assertEqual(self.ops.nodes()[0]["live_status"],"unknown")
        self.assertFalse(self.ops.nodes()[0]["observation_stale"])
        self.now+=901;self.assertTrue(self.ops.nodes()[0]["observation_stale"])
        self.ops.enable_node(id,False);self.assertFalse(self.ops.nodes()[0]["enabled"])
    def test_reminders(self):
        self.store.record_receipt(dict(reference="r",user_id=self.uid,plan_id=self.pid,amount_cents=500,currency="NZD"))
        self.now+=23*86400
        r=self.ops.reminders()[0];self.assertEqual(r["threshold_days"],7);self.assertFalse(r["sent"])
        self.ops.review(r);self.assertEqual(self.ops.reminders(),[])
        self.now+=4*86400
        r=self.ops.reminders()[0];self.assertEqual(r["threshold_days"],3)
        self.store.record_receipt(dict(reference="r2",user_id=self.uid,plan_id=self.pid,amount_cents=500,currency="NZD"))
        with self.assertRaises(Conflict):self.ops.review(r)
        self.assertEqual(self.ops.reminders(),[])
    def test_accounting(self):
        self.store.record_receipt(dict(reference="r",user_id=self.uid,plan_id=self.pid,amount_cents=500,currency="NZD"))
        d=dict(reference="cost",amount_cents=120,currency="NZD",category="Hosting",created=self.now)
        self.assertFalse(self.ops.add_expense(d)["duplicate"]);self.assertTrue(self.ops.add_expense(d)["duplicate"])
        self.ops.add_expense({**d,"reference":"usd","currency":"USD"})
        with self.assertRaises(Conflict):self.ops.add_expense({**d,"amount_cents":2})
        r=self.ops.report();self.assertEqual(r["currencies"]["NZD"]["recorded_net_cents"],380)
        self.assertEqual(r["currencies"]["USD"]["recorded_net_cents"],-120)
        self.assertFalse(r["fx_applied"]);self.assertEqual(r["counts"]["active"],1)
