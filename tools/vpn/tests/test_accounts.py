import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.accounts import Accounts
from control.store import Store,Invalid,Conflict
class TestAccounts(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.now=1000000
        self.store=Store(Path(t.name)/"db",lambda:self.now);self.accounts=Accounts(self.store)
        self.email="one@example.org";self.password="fixture strong password"
    def test_invite_login_reset(self):
        d={"email":self.email,"purpose":"invite"}
        a=self.accounts.issue(d);b=self.accounts.issue(d)
        with self.assertRaises(Invalid):self.accounts.redeem({"code":a["code"],"password":self.password})
        self.accounts.redeem({"code":b["code"],"password":self.password})
        with self.assertRaises(Invalid):self.accounts.redeem({"code":b["code"],"password":self.password})
        token=self.accounts.login({"email":self.email,"password":self.password})["token"]
        uid=self.store.customer_auth(token);self.assertTrue(uid)
        with self.assertRaises(Conflict):self.accounts.issue(d)
        code=self.accounts.issue({**d,"purpose":"reset"})["code"]
        self.accounts.redeem({"code":code,"password":"new fixture password"})
        self.assertIsNone(self.store.customer_auth(token))
        with self.assertRaises(Invalid):self.accounts.login({"email":self.email,"password":self.password})
        self.assertTrue(self.accounts.login({"email":self.email,"password":"new fixture password"})["token"])
        self.store.set_enabled("users",uid,False)
        with self.assertRaises(Invalid):self.accounts.login({"email":self.email,"password":"new fixture password"})
    def test_expired_and_invalid(self):
        code=self.accounts.issue({"email":self.email,"purpose":"invite"})["code"]
        with self.assertRaises(Invalid):self.accounts.redeem({"code":code,"password":"short"})
        self.now+=3600
        with self.assertRaises(Invalid):self.accounts.redeem({"code":code,"password":self.password})
        with self.assertRaises(Invalid):self.accounts.login({"email":self.email,"password":self.password})
