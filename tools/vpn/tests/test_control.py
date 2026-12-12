import base64
import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Invalid,Conflict,Missing
from control.server import handler

KEY=base64.b64encode(bytes(range(1,33))).decode()
KEY2=base64.b64encode(bytes(range(2,34))).decode()
PLAN=dict(name="Basic",price_cents=500,currency="NZD",days=30,quota_gb=100,device_limit=1)

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.t=1000000
        self.store=Store(Path(self.dir.name)/"test.sqlite3",lambda:self.t)
        self.user=self.store.add_user({"email":"user@example.org"})
        self.plan=self.store.add_plan(PLAN)
        self.receipt=dict(reference="external-1",user_id=self.user,plan_id=self.plan,amount_cents=500,currency="NZD")
        self.device=dict(user_id=self.user,name="Phone",public_key=KEY)
    def pay(self): return self.store.record_receipt(self.receipt)
    def test_create_validate(self):
        for data in ({**PLAN,"days":0},{**PLAN,"price_cents":True},{**PLAN,"currency":"bad"},{**PLAN,"name":""}):
            with self.subTest(data=data),self.assertRaises(Invalid): self.store.add_plan(data)
        with self.assertRaises(Conflict): self.store.add_user({"email":"USER@example.org"})
        with self.assertRaises(Invalid): self.store.add_user({"email":"bad"})
        with self.assertRaises(Invalid): self.store.add_device(self.device)
    def test_payment_idempotency(self):
        first=self.pay()
        self.assertFalse(first["duplicate"])
        self.assertTrue(self.pay()["duplicate"])
        with self.assertRaises(Conflict): self.store.record_receipt({**self.receipt,"amount_cents":501})
        second=self.store.record_receipt({**self.receipt,"reference":"external-2"})
        self.assertEqual(second["expires"],first["expires"]+30*86400)
        self.assertEqual(len(self.store.snapshot()["receipts"]),2)
    def test_bad_payment(self):
        for d in ({**self.receipt,"amount_cents":0},{**self.receipt,"currency":"USD"},{**self.receipt,"reference":""}):
            with self.assertRaises(Invalid): self.store.record_receipt(d)
        self.store.set_enabled("plans",self.plan,False)
        with self.assertRaises(Invalid): self.pay()
        self.assertEqual(self.store.snapshot()["receipts"],[])
    def test_device_lifecycle(self):
        self.pay()
        id=self.store.add_device(self.device)
        self.assertEqual(self.store.desired()["peers"][0]["address"],"10.66.0.2/32")
        self.assertFalse(self.store.desired()["applied"])
        self.assertFalse(self.store.desired()["quota_enforced"])
        with self.assertRaises(Conflict): self.store.add_device({**self.device,"public_key":KEY2})
        self.store.revoke(id)
        self.assertEqual(self.store.desired()["peers"],[])
        self.store.add_device({**self.device,"public_key":KEY2})
        self.assertEqual(self.store.desired()["peers"][0]["address"],"10.66.0.3/32")
        self.store.set_enabled("users",self.user,False)
        self.assertEqual(self.store.desired()["peers"],[])
        self.store.set_enabled("users",self.user,True)
        self.t+=31*86400
        self.assertEqual(self.store.desired()["peers"],[])
    def test_configuration(self):
        self.pay()
        id=self.store.add_device(self.device)
        text=self.store.config(id,KEY2,"192.0.2.1:51820")
        self.assertIn("<LOCAL_PRIVATE_KEY>",text)
        self.assertIn("192.0.2.1:51820",text)
        for endpoint in ("https://x","192.0.2.1:0","192.0.2.1:51820\nPostUp=x","invalid:123"):
            with self.assertRaises(Invalid): self.store.config(id,KEY2,endpoint)
        with self.assertRaises(Invalid): self.store.config(id,"bad","192.0.2.1:51820")
        self.store.cancel(self.user)
        with self.assertRaises(Invalid): self.store.config(id,KEY2,"192.0.2.1:51820")
    def test_persist_and_audit(self):
        self.pay()
        other=Store(self.store.path,lambda:self.t)
        self.assertEqual(other.snapshot()["users"][0]["email"],"user@example.org")
        self.assertEqual(other.snapshot()["audit"][0]["action"],"receipt.record_manual")
        with self.assertRaises(Missing): self.store.cancel("missing")
    def test_plan_change(self):
        self.pay()
        other=self.store.add_plan({**PLAN,"name":"Other"})
        with self.assertRaises(Conflict): self.store.record_receipt({**self.receipt,"plan_id":other,"reference":"other"})
        self.store.cancel(self.user)
        self.store.record_receipt({**self.receipt,"plan_id":other,"reference":"other"})

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store=Store(Path(self.dir.name)/"test.sqlite3")
        self.token="test-token"*4
        self.server=ThreadingHTTPServer(("127.0.0.1",0),None)
        self.port=self.server.server_port
        self.server.RequestHandlerClass=handler(self.store,self.token,self.port)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
    def call(self,method,path,data=None,auth=True,origin=True,headers=None):
        c=HTTPConnection("127.0.0.1",self.port,timeout=3)
        h={}
        if auth: h["Authorization"]="Bearer "+self.token
        if origin: h["Origin"]=f"http://127.0.0.1:{self.port}"
        if data is not None: h["Content-Type"]="application/json"
        h.update(headers or {})
        try:
            c.request(method,path,json.dumps(data) if data is not None else None,h)
            r=c.getresponse()
            return r.status,r.read(),dict(r.getheaders())
        finally: c.close()
    def test_security(self):
        self.assertEqual(self.call("GET","/api/state",auth=False)[0],401)
        self.assertEqual(self.call("POST","/api/users",{"email":"owner@example.com"},origin=False)[0],403)
        self.assertEqual(self.call("GET","/api/state",headers={"Host":"evil.example"})[0],403)
        self.assertEqual(self.call("POST","/api/users",{"email":"owner@example.com"},auth=False)[0],401)
        self.assertEqual(self.call("POST","/api/users",{},headers={"Content-Type":"text/plain"})[0],415)
        self.assertEqual(self.call("POST","/api/users",{"email":"x"*17000})[0],413)
        self.assertEqual(self.call("POST","/api/users",[])[0],400)
        self.assertEqual(self.call("GET","/missing")[0],404)
        self.assertEqual(self.call("POST","/missing",{})[0],404)
        self.assertEqual(self.call("GET","/api/state")[2]["Cache-Control"],"no-store")
    def test_workflow(self):
        self.assertEqual(self.call("GET","/",auth=False)[0],200)
        self.assertEqual(self.call("GET","/app.js",auth=False)[0],200)
        self.assertEqual(self.call("GET","/style.css",auth=False)[0],200)
        uid=json.loads(self.call("POST","/api/users",{"email":"owner@example.com"})[1])["id"]
        pid=json.loads(self.call("POST","/api/plans",PLAN)[1])["id"]
        receipt=dict(reference="manual",user_id=uid,plan_id=pid,amount_cents=500,currency="NZD")
        self.assertEqual(self.call("POST","/api/receipt",receipt)[0],200)
        self.assertEqual(self.call("POST","/api/receipt",{**receipt,"amount_cents":2})[0],409)
        did=json.loads(self.call("POST","/api/device",{"name":"phone","user_id":uid,"public_key":KEY})[1])["id"]
        self.assertEqual(self.call("POST","/api/config",{"id":did,"server_key":KEY2,"endpoint":"192.0.2.1:51820"})[0],200)
        self.assertEqual(len(json.loads(self.call("GET","/api/desired")[1])["peers"]),1)
        self.assertEqual(self.call("POST","/api/revoke",{"id":did})[0],200)
        self.assertEqual(self.call("POST","/api/user-enabled",{"id":uid,"enabled":False})[0],200)
        self.assertEqual(self.call("POST","/api/plan-enabled",{"id":pid,"enabled":False})[0],200)
        self.assertEqual(self.call("POST","/api/cancel",{"id":uid})[0],200)
        self.assertEqual(self.call("POST","/api/cancel",{"id":"missing"})[0],404)
        self.assertEqual(self.call("POST","/api/users",{"email":"bad"})[0],400)

    def test_customer_isolation(self):
        uid=self.store.add_user({"email":"first@example.org"})
        other=self.store.add_user({"email":"other@example.org"})
        pid=self.store.add_plan(PLAN)
        for user,ref in ((uid,"first"),(other,"second")):
            self.store.record_receipt(dict(reference=ref,user_id=user,plan_id=pid,amount_cents=500,currency="NZD"))
        other_device=self.store.add_device(dict(user_id=other,name="other",public_key=KEY2))
        issued=json.loads(self.call("POST","/api/customer-token",{"id":uid})[1])["token"]
        h={"Authorization":"Bearer "+issued}
        self.assertEqual(self.call("GET","/customer",auth=False)[0],200)
        self.assertEqual(self.call("GET","/customer.js",auth=False)[0],200)
        self.assertEqual(self.call("GET","/api/customer/state")[0],401)
        status,body,_=self.call("GET","/api/customer/state",headers=h)
        self.assertEqual(status,200)
        self.assertNotIn(b"other@example.org",body)
        self.assertNotIn(issued.encode(),json.dumps(self.store.snapshot()).encode())
        self.assertEqual(self.call("GET","/api/state",headers=h)[0],401)
        self.assertEqual(self.call("POST","/api/users",{"email":"third@example.org"},headers=h)[0],401)
        self.assertEqual(self.call("POST","/api/customer/revoke",{"id":other_device},headers=h)[0],404)
        self.assertEqual(self.call("POST","/api/customer/config",{"id":other_device},headers=h)[0],404)
        status,body,_=self.call("POST","/api/customer/device",{"user_id":other,"name":"mine","public_key":KEY},headers=h)
        self.assertEqual(status,200)
        did=json.loads(body)["id"]
        self.assertEqual(next(d for d in self.store.snapshot()["devices"] if d["id"]==did)["user_id"],uid)
        self.assertEqual(self.call("POST","/api/nodes",{"name":"MVP","region":"AU","endpoint":"192.0.2.1:51820","public_key":KEY2,"capacity":10})[0],200)
        self.assertEqual(self.call("POST","/api/customer/config",{"id":did},headers=h)[0],200)
        self.assertEqual(self.call("POST","/api/customer/revoke",{"id":did},headers=h)[0],200)
        self.assertEqual(self.call("POST","/api/customer-token",{"id":uid})[0],200)
        self.assertEqual(self.call("GET","/api/customer/state",headers=h)[0],401)
        token=self.store.issue_customer_token(uid)["token"]
        self.assertEqual(self.call("POST","/api/customer-token-revoke",{"id":uid})[0],200)
        self.assertIsNone(self.store.customer_auth(token))

    def test_customer_expiry(self):
        uid=self.store.add_user({"email":"first@example.org"})
        self.store.clock=lambda:100
        token=self.store.issue_customer_token(uid)["token"]
        self.assertEqual(self.store.customer_auth(token),uid)
        self.store.set_enabled("users",uid,False)
        self.assertIsNone(self.store.customer_auth(token))
        self.store.set_enabled("users",uid,True)
        self.store.clock=lambda:100+30*86400
        self.assertIsNone(self.store.customer_auth(token))
