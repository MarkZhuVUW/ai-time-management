import os,sys,tempfile,sqlite3,unittest,zipfile,json,hashlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Conflict
from control.billing import Billing
from control.backup import copy_db
from control.release import build,FILES
from control.security import RateGate

class TestOperations(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.source=self.root/"live.sqlite3";self.now=1000000
        self.store=Store(self.source,lambda:self.now);self.source.chmod(0o600)
        self.user=self.store.add_user({"email":"a@example.org"})
    def test_backup_restore(self):
        token=self.store.issue_customer_token(self.user)["token"]
        backup=self.root/"backup.sqlite3";restored=self.root/"restored.sqlite3"
        info=copy_db(self.source,backup)
        self.assertEqual(backup.stat().st_mode&0o777,0o600)
        self.assertEqual(Store(backup,lambda:self.now).customer_auth(token),self.user)
        copy_db(backup,restored,info["sha256"],True)
        self.assertIsNone(Store(restored,lambda:self.now).customer_auth(token))
        self.assertEqual(Store(restored).snapshot()["users"][0]["email"],"a@example.org")
        with self.assertRaises(ValueError): copy_db(self.source,backup)
        with self.assertRaises(ValueError): copy_db(backup,self.root/"bad.sqlite3","0"*64,True)
    def test_online_wal(self):
        c=sqlite3.connect(self.source)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("UPDATE users SET email='changed@example.org'");c.commit()
            b=self.root/"wal.sqlite3";copy_db(self.source,b)
            self.assertEqual(Store(b).snapshot()["users"][0]["email"],"changed@example.org")
        finally:c.close()
    def test_reject_unsafe_db(self):
        self.source.chmod(0o644)
        with self.assertRaises(ValueError):copy_db(self.source,self.root/"bad")
        self.source.chmod(0o600)
        link=self.root/"link";link.symlink_to(self.source)
        with self.assertRaises(ValueError):copy_db(link,self.root/"bad")
        with sqlite3.connect(self.source) as c:c.execute("CREATE VIEW unexpected AS SELECT * FROM users")
        with self.assertRaises(ValueError):copy_db(self.source,self.root/"bad")
    def test_disable_token_permanently(self):
        token=self.store.issue_customer_token(self.user)["token"]
        self.store.set_enabled("users",self.user,False)
        self.store.set_enabled("users",self.user,True)
        self.assertIsNone(self.store.customer_auth(token))
    def test_gate(self):
        gate=RateGate(3,60,lambda:self.now)
        for _ in range(3):gate.fail()
        self.assertTrue(gate.blocked());self.now+=60;self.assertFalse(gate.blocked())
    def test_retry_window(self):
        b=Billing(self.store);pid=self.store.add_plan(dict(name="Test",price_cents=500,currency="NZD",days=30,quota_gb=1,device_limit=1))
        order=b.create(self.user,pid)
        self.assertEqual(b.create(self.user,pid)["id"],order["id"])
        self.now+=23*3600
        with self.assertRaises(Conflict):b.create(self.user,pid)
        b.bind(order["id"],"cs_test_fixture")
        self.assertEqual(b.create(self.user,pid)["id"],order["id"])
    def test_release(self):
        root=Path(__file__).resolve().parents[1];a=self.root/"a.zip";b=self.root/"b.zip"
        revision="a"*40
        first=build(root,a,revision);second=build(root,b,revision)
        self.assertEqual(first["sha256"],second["sha256"])
        with zipfile.ZipFile(a) as z:
            self.assertEqual(set(z.namelist()),set(FILES)|{"MANIFEST.json"})
            manifest=json.loads(z.read("MANIFEST.json"))
            for name,sha in manifest["files"].items():self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),sha)
        with self.assertRaises(FileExistsError):build(root,a,revision)
