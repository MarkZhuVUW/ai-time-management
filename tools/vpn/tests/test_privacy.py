import base64,json,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Invalid,Missing,Conflict
from control.accounts import Accounts
from control.privacy import Privacy
from control.billing import Billing
from control.metering import Metering

class TestPrivacy(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.store=Store(Path(t.name)/"db",lambda:1000000)
        self.accounts=Accounts(self.store);self.privacy=Privacy(self.store);Billing(self.store);Metering(self.store)
        self.u=self.store.add_user({"email":"one@example.org"});self.other=self.store.add_user({"email":"two@example.org"})
        self.pid=self.store.add_plan(dict(name="Plan",price_cents=500,currency="NZD",days=30,quota_gb=10,device_limit=1))
        self.store.record_receipt(dict(reference="receipt-one",user_id=self.u,plan_id=self.pid,amount_cents=500,currency="NZD"))
        self.device=self.store.add_device(dict(user_id=self.u,name="Test device",public_key=base64.b64encode(bytes(range(1,33))).decode()))
    def test_export_isolation(self):
        token=self.store.issue_customer_token(self.u)["token"]
        self.privacy.request(self.other,"support")
        self.privacy.request(self.u,"access")
        data=self.privacy.export(self.u);raw=json.dumps(data)
        self.assertIn("one@example.org",raw);self.assertNotIn("two@example.org",raw)
        self.assertNotIn(token,raw);self.assertNotIn("digest",raw);self.assertNotIn("salt",raw)
        self.assertEqual(len(data["privacy_cases"]),1);self.assertEqual(data["devices"][0]["id"],self.device)
    def test_dedup_review(self):
        a=self.privacy.request(self.u,"support")
        self.assertEqual(self.privacy.request(self.u,"support"),{"id":a["id"],"duplicate":True})
        with self.assertRaises(Invalid):self.privacy.request(self.u,"bad")
        with self.assertRaises(Invalid):self.privacy.review(dict(id=a["id"],decision="close_account",confirm=True))
        self.privacy.review(dict(id=a["id"],decision="reviewed"))
        with self.assertRaises(Conflict):self.privacy.review(dict(id=a["id"],decision="declined"))
        self.assertFalse(self.privacy.request(self.u,"support")["duplicate"])
    def test_close_account(self):
        token=self.store.issue_customer_token(self.u)["token"]
        a=self.privacy.request(self.u,"closure")
        with self.assertRaises(Invalid):self.privacy.review(dict(id=a["id"],decision="close_account"))
        result=self.privacy.review(dict(id=a["id"],decision="close_account",confirm=True))
        self.assertFalse(result["deletion_performed"]);self.assertFalse(result["gateway_updated"])
        self.assertIsNone(self.store.customer_auth(token))
        self.assertEqual(self.store.desired()["peers"],[])
        self.assertEqual(len(self.store.snapshot()["receipts"]),1)
        self.assertEqual(self.privacy.cases(self.u)[0]["status"],"close_account")
        with self.assertRaises(Missing):self.privacy.export(self.u)
        with self.assertRaises(Missing):self.privacy.request(self.u,"support")
    def test_logout_only_current_token(self):
        old=self.store.issue_customer_token(self.u)["token"]
        new=self.store.issue_customer_token(self.u)["token"]
        self.assertFalse(self.store.logout_customer(self.u,old)["revoked"])
        self.assertEqual(self.store.customer_auth(new),self.u)
        self.assertTrue(self.store.logout_customer(self.u,new)["revoked"])
        self.assertIsNone(self.store.customer_auth(new))
