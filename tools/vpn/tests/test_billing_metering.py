import base64
import hashlib
import hmac
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Invalid,Conflict,Missing
from control.billing import Billing,StripeTest,verify_event
from control.metering import Metering,counter_delta
from control.transports import reality_config

class TestOffline(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.t=1_000_000
        self.store=Store(Path(tmp.name)/"test.sqlite3",lambda:self.t)
        self.uid=self.store.add_user({"email":"a@example.org"})
        self.pid=self.store.add_plan(dict(name="Basic",price_cents=500,currency="NZD",days=30,quota_gb=1,device_limit=2))
        self.bill=Billing(self.store);self.meter=Metering(self.store)
        self.secret="fixture-webhook-only"
    def order(self):
        o=self.bill.create(self.uid,self.pid)
        self.bill.bind(o["id"],"cs_test_fixture")
        return o
    def session(self,o,**updates):
        return {"id":"cs_test_fixture","livemode":False,"client_reference_id":o["id"],"mode":"payment","payment_status":"paid","status":"complete","amount_total":500,"currency":"nzd","payment_intent":"pi_fixture",**updates}
    def signed(self,obj,typ="checkout.session.completed",id="evt_1",stamp=None,live=False):
        raw=json.dumps({"id":id,"type":typ,"livemode":live,"data":{"object":obj}}).encode()
        ts=self.t if stamp is None else stamp
        sig=hmac.new(self.secret.encode(),str(ts).encode()+b"."+raw,hashlib.sha256).hexdigest()
        return raw,f"t={ts},v1={sig}",self.secret
    def test_signed_payment_replay_and_refund(self):
        o=self.order(); s=self.session(o)
        args=self.signed(s)
        self.assertFalse(self.bill.event(*args)["duplicate"])
        self.assertTrue(self.bill.event(*args)["duplicate"])
        self.assertEqual(self.bill.list()[0]["status"],"paid")
        self.assertEqual(self.store.snapshot()["subscriptions"],[])
        self.assertEqual(self.store.snapshot()["receipts"],[])
        with self.assertRaises(Conflict): self.bill.event(*self.signed({**s,"status":"changed"}))
        charge={"livemode":False,"payment_intent":"pi_fixture","amount":500,"currency":"nzd","amount_refunded":200}
        self.bill.event(*self.signed(charge,"charge.refunded","evt_2"))
        self.assertEqual(self.bill.list()[0]["status"],"partially_refunded")
        self.bill.event(*self.signed({**charge,"amount_refunded":500},"charge.refunded","evt_3"))
        self.bill.event(*self.signed(charge,"charge.refunded","evt_4"))
        self.bill.event(*self.signed(s,id="evt_5"))
        self.assertEqual(self.bill.list()[0]["status"],"refunded")
        self.assertEqual(self.bill.list()[0]["refunded"],500)
    def test_webhook_reject(self):
        o=self.order();s=self.session(o)
        for args in (self.signed(s,stamp=self.t-301),self.signed(s,live=True),self.signed({**s,"amount_total":499}),self.signed({**s,"id":"cs_test_other"}),self.signed({**s,"currency":"usd"})):
            with self.assertRaises(Invalid): self.bill.event(*args)
        raw,sig,secret=self.signed(s)
        with self.assertRaises(Invalid): self.bill.event(raw+b" ",sig,secret)
        self.assertEqual(self.bill.list()[0]["status"],"pending")
    def test_sandbox_provider(self):
        o=self.order()
        calls=[]
        def fake(method,path,fields,idem):
            calls.append((method,path,fields,idem))
            if path=="/v1/checkout/sessions": return {"id":"cs_test_fixture","url":"https://checkout.stripe.com/c/pay/cs_test_fixture","livemode":False}
            if path.startswith("/v1/checkout/sessions/"): return self.session(o)
            if path.startswith("/v1/payment_intents/"): return {"id":"pi_fixture","livemode":False,"latest_charge":{"livemode":False,"payment_intent":"pi_fixture","amount":500,"currency":"nzd","amount_refunded":500}}
            if path=="/v1/refunds": return {"livemode":False,"payment_intent":"pi_fixture","status":"succeeded","id":"re_fixture"}
            raise AssertionError(path)
        provider=StripeTest("sk_test_fixture",fake)
        self.assertEqual(provider.checkout(o,"http://127.0.0.1:8787/customer")["id"],"cs_test_fixture")
        self.assertEqual(calls[0][2]["line_items[0][price_data][unit_amount]"],"500")
        self.bill.event(*self.signed(self.session(o)))
        self.assertEqual(self.bill.refund(o["id"],provider)["status"],"succeeded")
        self.assertEqual(self.bill.reconcile(o["id"],self.uid,provider)["status"],"refunded")
        other=self.store.add_user({"email":"b@example.org"})
        with self.assertRaises(Missing): self.bill.reconcile(o["id"],other,provider)
        with self.assertRaises(Invalid): StripeTest("sk_live_bad",fake)
    def test_usage_and_desired(self):
        self.store.record_receipt(dict(reference="manual",user_id=self.uid,plan_id=self.pid,amount_cents=500,currency="NZD"))
        device=self.store.add_device(dict(user_id=self.uid,name="Phone",public_key=base64.b64encode(bytes(range(1,33))).decode()))
        start=self.t;self.t+=300
        row=dict(id="sample-1",device_id=device,start=start,end=start+100,rx=500000000,tx=500000000,source="fixture")
        self.meter.record(row)
        self.assertFalse(self.meter.report(self.uid)["available"])
        self.assertEqual(len(self.meter.desired()["peers"]),1)
        row={**row,"id":"real-1","source":"operator-import"}
        self.assertFalse(self.meter.record(row)["duplicate"])
        self.assertTrue(self.meter.record(row)["duplicate"])
        with self.assertRaises(Conflict): self.meter.record({**row,"rx":1})
        with self.assertRaises(Conflict): self.meter.record({**row,"id":"overlap"})
        with self.assertRaises(Invalid): self.meter.record({**row,"id":"future","end":self.t+1})
        u=self.meter.report(self.uid)
        self.assertEqual(u["imported_bytes"],1000000000)
        self.assertTrue(u["quota_exceeded"])
        self.assertFalse(u["enforced"])
        self.assertEqual(self.meter.desired()["peers"],[])
        self.t+=30*86400
        self.assertFalse(self.meter.report(self.uid)["active"])
    def test_counter_reset(self):
        a={"rx":12,"tx":5,"time":1,"epoch":"boot1"}
        b={"rx":20,"tx":8,"time":2,"epoch":"boot1"}
        self.assertEqual(counter_delta(a,b)["rx"],8)
        self.assertFalse(counter_delta(a,{**b,"epoch":"boot2"})["known"])
        self.assertFalse(counter_delta(a,{**b,"rx":1})["known"])
        with self.assertRaises(Invalid): counter_delta(b,a)
    def test_reality_template(self):
        k=base64.urlsafe_b64encode(bytes(range(1,33))).decode().rstrip("=")
        pub=base64.urlsafe_b64encode(bytes(range(2,34))).decode().rstrip("=")
        d=dict(endpoint="192.0.2.1",port=443,server_name="example.org",target="example.org",private_key=k,public_key=pub,short_id="0123456789abcdef",clients=["12345678-1234-4234-9234-123456789abc"])
        result=reality_config(**d)
        self.assertFalse(result["applied"])
        self.assertIn(k,json.dumps(result["server"]))
        self.assertNotIn(k,json.dumps(result["clients"]))
        self.assertIn("169.254.0.0/16",json.dumps(result["server"]))
        for bad in ({"short_id":""},{"port":0},{"target":"http://example.org"},{"clients":[]},{"private_key":"bad"}):
            with self.assertRaises(Invalid): reality_config(**{**d,**bad})

    def test_provider_response_shape_and_identity(self):
        o=self.order()
        for bad in (None,[],{"livemode":True},{"livemode":False,"id":"cs_test_wrong"}):
            with self.subTest(response=bad):
                provider=StripeTest("sk_test_fixture",lambda *args:bad)
                with self.assertRaises(Invalid): provider.retrieve("cs_test_fixture")
        for bad in (None,[],{"livemode":True},{"livemode":False,"id":"pi_other"}):
            with self.subTest(intent=bad):
                provider=StripeTest("sk_test_fixture",lambda *args:bad)
                with self.assertRaises(Invalid): provider.payment_intent("pi_fixture")
        provider=StripeTest("sk_test_fixture",lambda *args:None)
        with self.assertRaises(Invalid): provider.checkout(o,"http://127.0.0.1:8787/customer")
        with self.assertRaises(Invalid): provider.refund({**o,"status":"paid","payment_intent":"pi_fixture"})

    def test_reconciliation_does_not_partially_commit_on_provider_failure(self):
        o=self.order()
        for bad_charge in (
            {"livemode":False,"payment_intent":"pi_other","amount":500,"currency":"nzd","amount_refunded":100},
            {"livemode":False,"payment_intent":"pi_fixture","amount":499,"currency":"nzd","amount_refunded":100},
            {"livemode":True,"payment_intent":"pi_fixture","amount":500,"currency":"nzd","amount_refunded":100},
            "ch_unexpanded",
        ):
            with self.subTest(charge=bad_charge):
                def fake(method,path,fields,idem):
                    if "/checkout/sessions/" in path:return self.session(o)
                    return {"id":"pi_fixture","livemode":False,"latest_charge":bad_charge}
                provider=StripeTest("sk_test_fixture",fake)
                with self.assertRaises(Invalid):self.bill.reconcile(o["id"],self.uid,provider)
                order=self.bill.list()[0]
                self.assertEqual(order["status"],"pending")
                self.assertIsNone(order["payment_intent"])
        def good(method,path,fields,idem):
            if "/checkout/sessions/" in path:return self.session(o)
            return {"id":"pi_fixture","livemode":False,"latest_charge":{"livemode":False,"payment_intent":"pi_fixture","amount":500,"currency":"nzd","amount_refunded":200}}
        order=self.bill.reconcile(o["id"],self.uid,StripeTest("sk_test_fixture",good))
        self.assertEqual(order["status"],"partially_refunded")
        self.assertEqual(order["refunded"],200)
        self.assertEqual(self.store.snapshot()["receipts"],[])
        self.assertEqual(self.store.snapshot()["subscriptions"],[])
