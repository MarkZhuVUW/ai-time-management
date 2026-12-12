"""Stripe test-mode only. Sandbox orders never grant production entitlements."""
import hashlib
import hmac
import json
import re
import urllib.parse
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None
from .store import Invalid, Conflict, Missing, integer, string
from .products import GLOBAL

SCHEMA = """
CREATE TABLE IF NOT EXISTS sandbox_orders(
 id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),plan_id TEXT NOT NULL REFERENCES plans(id),
 amount_cents INTEGER NOT NULL,currency TEXT NOT NULL,created INTEGER NOT NULL,
 session_id TEXT UNIQUE,payment_intent TEXT UNIQUE,status TEXT NOT NULL,refunded INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sandbox_events(id TEXT PRIMARY KEY,digest TEXT NOT NULL,created INTEGER NOT NULL);
"""

def verify_event(raw,signature,secret,now):
    if not isinstance(raw,bytes) or len(raw)>262144 or not secret or not signature: raise Invalid("Missing or oversized webhook")
    try:
        parts=[x.split("=",1) for x in signature.split(",")]
        ts=[v for k,v in parts if k=="t"]
        if len(ts)!=1: raise ValueError()
        stamp=int(ts[0])
        signatures=[v for k,v in parts if k=="v1"]
        if abs(now-stamp)>300: raise ValueError()
        expected=hmac.new(secret.encode(),str(stamp).encode()+b"."+raw,hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected,x) for x in signatures if x.isascii()): raise ValueError()
        event=json.loads(raw)
        if not isinstance(event,dict) or event.get("livemode") is not False: raise ValueError()
        return event
    except (ValueError,TypeError,UnicodeError): raise Invalid("Invalid test-mode webhook signature or payload") from None

def provider_object(value):
    if not isinstance(value,dict) or value.get("livemode") is not False:
        raise Invalid("Unverified sandbox provider response")
    return value

class StripeTest:
    """Pinned API version; only test keys accepted. No live payments or refunds."""
    def __init__(self,api_key,transport=None):
        if not isinstance(api_key,str) or not api_key.startswith(("sk_test_","rk_test_")):
            raise Invalid("Stripe test key required; live keys forbidden")
        self.key=api_key
        self.transport=transport or self.request
    def request(self,method,path,fields=None,idem=None):
        if not path.startswith("/v1/"): raise Invalid("Invalid Stripe API path")
        headers={"Authorization":"Bearer "+self.key,"Stripe-Version":"2025-02-24.acacia"}
        if idem: headers["Idempotency-Key"]=idem
        body=urllib.parse.urlencode(fields).encode() if fields else None
        req=urllib.request.Request("https://api.stripe.com"+path,data=body,headers=headers,method=method)
        try:
            with urllib.request.build_opener(NoRedirect()).open(req,timeout=15) as r: return json.load(r)
        except Exception: raise Invalid("Stripe test request failed; reconcile before retrying") from None
    def checkout(self,order,return_url):
        fields={
          "mode":"payment","success_url":return_url,"cancel_url":return_url,
          "client_reference_id":order["id"],"metadata[order_id]":order["id"],
          "line_items[0][quantity]":"1",
          "line_items[0][price_data][currency]":order["currency"].lower(),
          "line_items[0][price_data][unit_amount]":str(order["amount_cents"]),
          "line_items[0][price_data][product_data][name]":"VPN sandbox plan"}
        # An existing bound session must be retrieved rather than creating another after the provider idempotency window.
        result=self.retrieve(order["session_id"]) if order.get("session_id") else self.transport("POST","/v1/checkout/sessions",fields,order["id"])
        result=provider_object(result)
        url=result.get("url","")
        if result.get("livemode") is not False or not isinstance(url,str) or urllib.parse.urlsplit(url).netloc!="checkout.stripe.com" or not url.startswith("https://"):
            raise Invalid("Unverified sandbox checkout")
        return result
    def retrieve(self,session):
        if not isinstance(session,str) or not re.fullmatch(r"cs_test_[A-Za-z0-9_]+",session): raise Invalid("Invalid test session")
        result=provider_object(self.transport("GET","/v1/checkout/sessions/"+session,None,None))
        if result.get("id")!=session: raise Invalid("Session identity mismatch")
        return result

    def payment_intent(self,pi):
        if not isinstance(pi,str) or not re.fullmatch(r"pi_[A-Za-z0-9_]+",pi): raise Invalid("Invalid payment intent")
        result=provider_object(self.transport("GET","/v1/payment_intents/"+pi+"?expand%5B%5D=latest_charge",None,None))
        if result.get("id")!=pi: raise Invalid("Payment intent identity mismatch")
        return result
    def refund(self,order):
        pi=order["payment_intent"]
        if not pi or order["status"] not in ("paid","partially_refunded"): raise Invalid("Refund requires paid sandbox order")
        result=self.transport("POST","/v1/refunds",{"payment_intent":pi},"full-refund-"+order["id"])
        result=provider_object(result)
        if result.get("payment_intent")!=pi or result.get("status") not in ("pending","succeeded","requires_action"):
            raise Invalid("Sandbox refund not verified")
        return {"status":result["status"],"sandbox_only":True,"refund_id":result.get("id")}

class Billing:
    def __init__(self,store):
        self.store=store
        with store.db() as c: c.executescript(SCHEMA)
    def create(self,uid,pid):
        import uuid
        with self.store.db(True) as c:
            u=self.store.one(c,"users",uid);p=self.store.one(c,"plans",pid)
            if not u["enabled"] or not p["enabled"] or p["price_cents"]<=0 or p["product_id"]!=GLOBAL: raise Invalid("Paid enabled plan required")
            pending=c.execute("SELECT * FROM sandbox_orders WHERE user_id=? AND plan_id=? AND status=\x27pending\x27 ORDER BY created DESC LIMIT 1",(uid,pid)).fetchone()
            if pending:
                if not pending["session_id"] and self.store.now()-pending["created"]>=23*3600:
                    raise Conflict("Unbound order outside retry window; reconcile with provider before retry")
                return dict(pending)
            id=uuid.uuid4().hex
            c.execute("INSERT INTO sandbox_orders(id,user_id,plan_id,amount_cents,currency,created,status) VALUES(?,?,?,?,?,?,?)",
                      (id,uid,pid,p["price_cents"],p["currency"],self.store.now(),"pending"))
            self.store.audit(c,"sandbox.order.create",id)
            return dict(c.execute("SELECT * FROM sandbox_orders WHERE id=?",(id,)).fetchone())
    def order(self,c,id):
        r=c.execute("SELECT * FROM sandbox_orders WHERE id=?",(id,)).fetchone()
        if r is None: raise Missing("Sandbox order not found")
        return r
    def list(self,uid=None):
        with self.store.db() as c:
            if uid is None: rows=c.execute("SELECT * FROM sandbox_orders ORDER BY created DESC")
            else: rows=c.execute("SELECT * FROM sandbox_orders WHERE user_id=? ORDER BY created DESC",(uid,))
            return [dict(r) for r in rows]
    def bind(self,id,session):
        if not isinstance(session,str) or not re.fullmatch(r"cs_test_[A-Za-z0-9_]+",session): raise Invalid("Invalid test session")
        with self.store.db(True) as c:
            o=self.order(c,id)
            if o["session_id"] not in (None,session): raise Conflict("Order already bound to another session")
            c.execute("UPDATE sandbox_orders SET session_id=? WHERE id=?",(session,id))
    def apply_session(self,c,s):
        if not isinstance(s,dict) or s.get("livemode") is not False: raise Invalid("Test session required")
        order_id=s.get("client_reference_id")
        o=self.order(c,order_id)
        if not o["session_id"] or s.get("id")!=o["session_id"] or s.get("mode")!="payment":
            raise Invalid("Session does not match local order")
        if s.get("amount_total")!=o["amount_cents"] or s.get("currency")!=o["currency"].lower():
            raise Invalid("Checkout amount or currency mismatch")
        status=o["status"]
        if s.get("payment_status")=="paid":
            pi=s.get("payment_intent")
            if not isinstance(pi,str) or not re.fullmatch(r"pi_[A-Za-z0-9_]+",pi): raise Invalid("Missing payment intent")
            if o["payment_intent"] not in (None,pi): raise Conflict("Payment intent mismatch")
            if status not in ("refunded","partially_refunded"):
                c.execute("UPDATE sandbox_orders SET status='paid',payment_intent=? WHERE id=?",(pi,order_id))
        elif s.get("status")=="expired" and status=="pending":
            c.execute("UPDATE sandbox_orders SET status='expired' WHERE id=?",(order_id,))
        return dict(self.order(c,order_id))
    def reconcile(self,id,uid,provider):
        with self.store.db() as c:
            o=self.order(c,id)
            if o["user_id"]!=uid or not o["session_id"]: raise Missing("Sandbox session not found")
            session=o["session_id"]
        result=provider_object(provider.retrieve(session))
        if result.get("id")!=session or result.get("client_reference_id")!=id or result.get("mode")!="payment":
            raise Invalid("Session identity mismatch")
        # Fetch external evidence before any local write. No network calls in a write transaction.
        pi=result.get("payment_intent") if result.get("payment_status")=="paid" else o["payment_intent"]
        charge=None
        if pi:
            if not isinstance(pi,str) or not re.fullmatch(r"pi_[A-Za-z0-9_]+",pi): raise Invalid("Invalid payment intent")
            intent=provider_object(provider.payment_intent(pi))
            if intent.get("id")!=pi: raise Invalid("Payment intent identity mismatch")
            charge=intent.get("latest_charge")
            if charge is not None and (not isinstance(charge,dict) or charge.get("payment_intent")!=pi):
                raise Invalid("Charge identity mismatch")
        with self.store.db(True) as c:
            if result.get("client_reference_id")!=id: raise Invalid("Session identity mismatch")
            order=self.apply_session(c,result)
            if order["payment_intent"]!=pi: raise Conflict("Order changed during reconciliation")
            if charge is not None:
                self.apply_refund(c,charge)
                order=dict(self.order(c,id))
        return order
    def refund(self,id,provider):
        with self.store.db() as c:
            order=dict(self.order(c,id))
        return provider.refund(order)
    def apply_refund(self,c,obj):
        if not isinstance(obj,dict) or obj.get("livemode") is not False: raise Invalid("Invalid test refund")
        o=c.execute("SELECT * FROM sandbox_orders WHERE payment_intent=?",(obj.get("payment_intent"),)).fetchone()
        if not o: raise Missing("Refund order not reconciled")
        if obj.get("amount")!=o["amount_cents"] or obj.get("currency")!=o["currency"].lower(): raise Invalid("Refund amount or currency mismatch")
        amount=integer(obj.get("amount_refunded"),"refund amount",0,o["amount_cents"])
        if amount>=o["refunded"] and amount>0:
            status="refunded" if amount==o["amount_cents"] else "partially_refunded"
            c.execute("UPDATE sandbox_orders SET status=?,refunded=? WHERE id=?",(status,amount,o["id"]))
    def event(self,raw,signature,secret):
        e=verify_event(raw,signature,secret,self.store.now())
        event_id=string(e.get("id"),"event id",150)
        typ=e.get("type")
        digest=hashlib.sha256(raw).hexdigest()
        with self.store.db(True) as c:
            previous=c.execute("SELECT digest FROM sandbox_events WHERE id=?",(event_id,)).fetchone()
            if previous:
                if previous["digest"]!=digest: raise Conflict("Event ID reused with different body")
                return {"duplicate":True}
            obj=e.get("data",{}).get("object") if isinstance(e.get("data"),dict) else None
            if typ in ("checkout.session.completed","checkout.session.async_payment_succeeded","checkout.session.expired"):
                self.apply_session(c,obj)
            elif typ=="charge.refunded":
                self.apply_refund(c,obj)
            else:
                return {"ignored":True}
            c.execute("INSERT INTO sandbox_events VALUES(?,?,?)",(event_id,digest,self.store.now()))
            self.store.audit(c,"sandbox.event",event_id)
            return {"duplicate":False,"sandbox_only":True}
