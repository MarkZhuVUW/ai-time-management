import base64,sqlite3,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.products import GLOBAL,CHINA,catalog,requested
from control.products.global_vpn import capacity_preview
from control.store import Store,Invalid
from control.operations import Operations
from control.billing import Billing

KEY=base64.b64encode(bytes(range(1,33))).decode()
PLAN=dict(name="Test",price_cents=500,currency="NZD",days=30,quota_gb=10,device_limit=2)
NODE=dict(name="Sydney",region="AU",endpoint="192.0.2.1:51820",public_key=KEY,capacity=10)

class ProductTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.path=Path(t.name)/"db"
        self.store=Store(self.path,lambda:1000000)
        self.ops=Operations(self.store)
        self.uid=self.store.add_user({"email":"owner@example.org"})
    def test_catalog(self):
        p={x["id"]:x for x in catalog()}
        self.assertEqual(set(p),{GLOBAL,CHINA})
        self.assertTrue(p[GLOBAL]["local_available"])
        self.assertFalse(p[CHINA]["local_available"])
        self.assertTrue(all(not x["production_available"] for x in p.values()))
        for value in (CHINA,"unknown",None,{},True):
            with self.assertRaises(ValueError):requested({"product_id":value})
    def test_existing_global_workflow_and_capacity(self):
        pid=self.store.add_plan(PLAN)
        self.ops.add_node(NODE)
        self.store.record_receipt(dict(reference="r",user_id=self.uid,plan_id=pid,amount_cents=500,currency="NZD"))
        self.store.add_device(dict(user_id=self.uid,name="Device",public_key=base64.b64encode(bytes(range(2,34))).decode(),product_id=GLOBAL))
        s=self.store.customer_snapshot(self.uid)
        self.assertEqual(s["subscription"]["product_id"],GLOBAL)
        self.assertEqual(s["plans"][0]["product_id"],GLOBAL)
        desired=self.store.desired()
        self.assertEqual(desired["product_id"],GLOBAL)
        report=capacity_preview(self.ops.nodes(),len(desired["peers"]))
        self.assertEqual(report["planned_capacity"],10)
        self.assertEqual(report["remaining_planned_capacity"],9)
        self.assertEqual(report["nodes_live_verified"],0)
        self.assertFalse(report["assigned"])
        self.assertFalse(report["applied"])
        self.ops.enable_node(self.ops.nodes()[0]["id"],False)
        self.assertEqual(capacity_preview(self.ops.nodes(),1)["capacity_shortfall"],1)
    def test_china_cannot_activate(self):
        for value in (CHINA,"invalid"):
            with self.assertRaises(Invalid):self.store.add_plan({**PLAN,"product_id":value})
            with self.assertRaises(Invalid):self.ops.add_node({**NODE,"product_id":value})
            with self.assertRaises(Invalid):self.store.add_device({"product_id":value})
        pid=self.store.add_plan(PLAN)
        # A manually corrupted or future reserved row must not become purchasable.
        with self.store.db(True) as c:c.execute("UPDATE plans SET product_id=? WHERE id=?",(CHINA,pid))
        self.store.set_enabled("plans",pid,False)
        with self.assertRaises(Invalid): self.store.set_enabled("plans",pid,True)
        self.assertEqual(self.store.customer_snapshot(self.uid)["plans"],[])
        with self.assertRaises(Invalid):Billing(self.store).create(self.uid,pid)
        with self.assertRaises(Invalid):self.store.record_receipt(dict(reference="r",user_id=self.uid,plan_id=pid,amount_cents=500,currency="NZD"))
        self.assertEqual(self.store.desired()["peers"],[])
    def test_legacy_migration_preserves_records(self):
        pid=self.store.add_plan(PLAN)
        nid=self.ops.add_node(NODE)
        self.store.record_receipt(dict(reference="r",user_id=self.uid,plan_id=pid,amount_cents=500,currency="NZD"))
        # Recreate the old schema using SQLite's column removal support.
        with self.store.db(True) as c:
            c.execute("ALTER TABLE plans DROP COLUMN product_id")
            c.execute("ALTER TABLE nodes DROP COLUMN product_id")
        reopened=Store(self.path,lambda:1000000)
        ops=Operations(reopened)
        self.assertEqual(reopened.snapshot()["plans"][0]["id"],pid)
        self.assertEqual(reopened.customer_snapshot(self.uid)["subscription"]["product_id"],GLOBAL)
        self.assertEqual(ops.nodes()[0]["id"],nid)
        self.assertEqual(ops.nodes()[0]["product_id"],GLOBAL)
        self.assertEqual(len(reopened.snapshot()["receipts"]),1)
        Store(self.path);Operations(reopened)

    def test_receipt_product_mismatch_does_not_grant_entitlement(self):
        pid=self.store.add_plan(PLAN)
        with self.assertRaises(Invalid):
            self.store.record_receipt(dict(reference="wrong-product",user_id=self.uid,plan_id=pid,amount_cents=500,currency="NZD",product_id=CHINA))
        self.assertEqual(self.store.snapshot()["receipts"],[])
        self.assertEqual(self.store.snapshot()["subscriptions"],[])
