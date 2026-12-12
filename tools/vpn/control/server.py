"""Loopback control plane with an optional constrained local gateway helper."""
import argparse
import re
from urllib.parse import urlsplit
import hmac
import json
import os
import threading
import sqlite3
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from .store import Store, Invalid, Missing, Conflict
from .billing import Billing, StripeTest
from .metering import Metering
from .security import RateGate
from .operations import Operations
from .accounts import Accounts
from .privacy import Privacy
from .products import requested,global_vpn
from .live_gateway import Gateway

class BoundedServer(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,*args,**kwargs):
        self.slots=threading.BoundedSemaphore(24)
        super().__init__(*args,**kwargs)
    def process_request(self,request,address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try: super().process_request(request,address)
        except BaseException:
            self.slots.release();raise
    def process_request_thread(self,request,address):
        try: super().process_request_thread(request,address)
        finally: self.slots.release()

SITE=Path(__file__).with_name("site")
def configured_origin(value):
    if not value:return None
    if not isinstance(value,str) or value!=value.strip() or len(value)>280 or any(ord(c)<33 or ord(c)>126 for c in value):raise Invalid("Invalid public HTTPS origin")
    try:
        parsed=urlsplit(value);port=parsed.port
    except ValueError:raise Invalid("Invalid public HTTPS origin") from None
    if parsed.scheme!="https" or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.path or parsed.query or parsed.fragment or not re.fullmatch(r"[A-Za-z0-9.-]+",parsed.hostname) or (port is not None and not 1<=port<=65535):raise Invalid("Invalid public HTTPS origin")
    return "https://"+parsed.netloc.lower()


def handler(store,token,port,provider=None,webhook_secret=None,gateway=None,public_origin=None,revision=None):
    public_origin=configured_origin(public_origin)
    if revision is not None and not re.fullmatch(r"[0-9a-f]{40}",revision):raise Invalid("Invalid deployment revision")
    local_origin=f"http://127.0.0.1:{port}"
    origins={local_origin}|({public_origin} if public_origin else set())
    hosts={f"127.0.0.1:{port}"}|({urlsplit(public_origin).netloc} if public_origin else set())
    gate=RateGate()
    started=time.monotonic()
    billing=Billing(store)
    meter=Metering(store)
    ops=Operations(store)
    accounts=Accounts(store)
    privacy=Privacy(store)
    def checkout(uid,d):
        try: requested(d)
        except ValueError as e: raise Invalid(str(e)) from None
        if provider is None: raise Invalid('Stripe sandbox not configured')
        if d.get('order_id'):
            order=next((o for o in billing.list(uid) if o['id']==d['order_id']),None)
            if not order: raise Missing('Sandbox order not found')
            if order['status']!='pending': raise Invalid('Order is not pending')
            if not order['session_id'] and store.now()-order['created']>=23*3600: raise Conflict('Unbound order outside retry window; reconcile with provider before retry')
        else: order=billing.create(uid,d.get('plan_id'))
        result=provider.checkout(order,(public_origin or local_origin)+'/customer')
        billing.bind(order['id'],result.get('id'))
        return {'order_id':order['id'],'url':result['url'],'sandbox_only':True}
    def customer_state(uid):
        state=store.customer_snapshot(uid)
        state.update({'sandbox_orders':billing.list(uid),'sandbox_configured':provider is not None,'usage':meter.report(uid),'privacy_cases':privacy.cases(uid),'connection':ops.connection()})
        if gateway:
            state['gateway']=gateway.report(uid)
            state['mode']='live_gateway'
            state['gateway_connected']=state['gateway']['available']
            state['connection']['gateway_connected']=state['gateway']['available']
            state['usage']['enforced']=state['gateway']['available']
        return state
    def health():
        # No account identifiers, secrets, paths or external network probes.
        # A local DB read is not evidence of gateway or payment readiness.
        try:
            with store.db() as conn:
                conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            database="available"
        except (sqlite3.Error,OSError):
            database="unavailable"
        ok=database=="available"
        return (200 if ok else 503),{"status":"ok" if ok else "degraded",
            "database":database,"uptime_seconds":max(0,int(time.monotonic()-started)),
            "scope":"local_control_plane","gateway_status":("available" if gateway.report()['available'] else "unavailable") if gateway else "unknown",
            "payment_status":"unknown","deployed":bool(public_origin and revision),"revision":revision}
    def admin_state():
        state=store.snapshot()
        state.update({'sandbox_orders':billing.list(),'sandbox_configured':provider is not None,'usage_reports':{u['id']:meter.report(u['id']) for u in state['users']},'nodes':ops.nodes(),'reminders':ops.reminders(),'accounting':ops.report(),'privacy_cases':privacy.cases()})
        state['global_capacity']=global_vpn.capacity_preview(state['nodes'],len(meter.desired()['peers']))
        if gateway:
            state['gateway']=gateway.report()
            state['mode']='live_gateway'
            state['gateway_connected']=state['gateway']['available']
            for report in state['usage_reports'].values():report['enforced']=state['gateway']['available']
            for node in state['nodes']:
                if node['id']==state['gateway'].get('node_id'):
                    node['connected']=state['gateway']['available'];node['live_status']='synchronized' if node['connected'] else 'unavailable'
        return state
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()
        def log_message(self,*args): pass
        def body(self,max_size):
            if self.headers.get_all('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1:
                raise Invalid('Invalid request framing')
            length=self.headers.get('Content-Length','')
            if not length.isascii() or not length.isdecimal() or len(length)>9: raise Invalid('Invalid body length')
            n=int(length)
            if not 0<n<=max_size: raise OverflowError('Body size')
            raw=self.rfile.read(n)
            if len(raw)!=n: raise Invalid('Truncated request')
            return raw
        def auth_error(self):
            gate.fail()
            return self.send(401,{'error':'Authentication required'})
        def send(self,status,body,kind="application/json; charset=utf-8"):
            if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type",kind)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)
        def single_header(self,name):
            values=self.headers.get_all(name,[])
            return values[0] if len(values)==1 else ""
        def host_ok(self): return self.single_header("Host").lower() in hosts
        def authed(self): return hmac.compare_digest(self.single_header("Authorization").encode(),("Bearer "+token).encode())
        def customer(self):
            value=self.single_header("Authorization")
            return store.customer_auth(value[7:]) if value.startswith("Bearer ") else None
        def do_GET(self):
            if not self.host_ok(): return self.send(403,{"error":"Invalid host"})
            assets={"/":("index.html","text/html; charset=utf-8"),"/customer":("customer.html","text/html; charset=utf-8"),"/customer.js":("customer.js","text/javascript; charset=utf-8"),"/onboard.js":("onboard.js","text/javascript; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8")}
            if self.path=="/qr.js":
                qr=SITE.parents[1]/"node_modules"/"qrcode-generator"/"qrcode.js"
                if not qr.is_file(): return self.send(404,{"error":"Install optional QR dependency"})
                return self.send(200,qr.read_bytes(),"text/javascript; charset=utf-8")
            if self.path in assets:
                file,kind=assets[self.path]
                return self.send(200,(SITE/file).read_bytes(),kind)
            if gate.blocked(): return self.send(429,{"error":"Too many failed authentication attempts"})
            if self.path in ("/api/customer/state","/api/customer/export"):
                try:
                    uid=self.customer()
                    if not uid:return self.auth_error()
                    result=privacy.export(uid) if self.path=="/api/customer/export" else customer_state(uid)
                    return self.send(200,result)
                except Missing:return self.send(404,{"error":"Account unavailable"})
                except (sqlite3.Error,OSError):return self.send(503,{"error":"Local data unavailable"})
            if not self.authed(): return self.auth_error()
            if self.path=="/api/health": return self.send(*health())
            try:
                if self.path=="/api/state": return self.send(200,admin_state())
                if self.path=="/api/desired": return self.send(200,meter.desired())
            except (sqlite3.Error,OSError):
                return self.send(503,{"error":"Local data unavailable"})
            return self.send(404,{"error":"Not found"})
        def do_POST(self):
            if self.path=='/api/sandbox/webhook':
                if not self.host_ok() or not webhook_secret: return self.send(403,{'error':'Sandbox webhook disabled'})
                try:
                    result=billing.event(self.body(262144),self.single_header('Stripe-Signature'),webhook_secret)
                    return self.send(200,result)
                except OverflowError: return self.send(413,{'error':'Invalid body size'})
                except (Invalid,ValueError,TypeError,TimeoutError): return self.send(400,{'error':'Sandbox event rejected'})
                except (sqlite3.Error,OSError):return self.send(503,{"error":"Local data unavailable"})
            if not self.host_ok() or self.single_header("Origin") not in origins:
                return self.send(403,{"error":"Invalid origin"})
            if gate.blocked(): return self.send(429,{"error":"Too many failed authentication attempts"})
            public=self.path in ("/api/account/login","/api/account/redeem")
            customer=self.path.startswith("/api/customer/")
            try: uid=self.customer() if customer else None
            except (sqlite3.Error,OSError):return self.send(503,{"error":"Local data unavailable"})
            if not public and ((customer and not uid) or (not customer and not self.authed())): return self.auth_error()
            if self.single_header("Content-Type").split(";")[0]!="application/json":
                return self.send(415,{"error":"Expected JSON"})
            try:
                d=json.loads(self.body(16384))
                if not isinstance(d,dict): raise Invalid("Expected JSON object")
                if public:
                    try:
                        result=accounts.login(d) if self.path.endswith("/login") else accounts.redeem(d)
                        return self.send(200,result)
                    except Invalid:
                        gate.fail()
                        return self.send(400,{"error":"Invalid credentials or code"})
                routes={
                    "/api/gateway-sync":lambda:{"gateway":gateway.tick()} if gateway else (_ for _ in ()).throw(Invalid("Live gateway not configured")),
                    "/api/usage-gap-acknowledge":lambda:meter.acknowledge_gap(d.get("user_id"),d.get("confirm")),
                    "/api/privacy/review":lambda:privacy.review(d),
                    "/api/account/code":lambda:accounts.issue(d),
                    "/api/nodes":lambda:{"id":ops.add_node(d)},
                    "/api/node-enabled":lambda:ops.enable_node(d.get("id"),d.get("enabled")),
                    "/api/node-observation":lambda:ops.observe(d),
                    "/api/reminder-review":lambda:ops.review(d),
                    "/api/expense":lambda:ops.add_expense(d),
                    "/api/sandbox-refund":lambda:billing.refund(d.get("order_id"),provider) if provider else (_ for _ in ()).throw(Invalid("Stripe sandbox not configured")),
                    "/api/usage-import":lambda:meter.record(d),
                    "/api/customer-token":lambda:store.issue_customer_token(d.get("id")),
                    "/api/customer-token-revoke":lambda:store.revoke_customer_token(d.get("id")),
                    "/api/plans":lambda:{"id":store.add_plan(d)},
                    "/api/users":lambda:{"id":store.add_user(d)},
                    "/api/receipt":lambda:store.record_receipt(d),
                    "/api/device":lambda:{"id":store.add_device(d)},
                    "/api/revoke":lambda:store.revoke(d.get("id")),
                    "/api/user-enabled":lambda:store.set_enabled("users",d.get("id"),d.get("enabled")),
                    "/api/plan-enabled":lambda:store.set_enabled("plans",d.get("id"),d.get("enabled")),
                    "/api/cancel":lambda:store.cancel(d.get("id")),
                    "/api/config":lambda:{"template":meter.config(d.get("id"),d.get("server_key"),d.get("endpoint"))}
                }
                if customer:
                    routes={
                        "/api/customer/privacy":lambda:privacy.request(uid,d.get("kind")),
                        "/api/customer/logout":lambda:store.logout_customer(uid,self.headers.get("Authorization","")[7:]),
                        "/api/customer/checkout":lambda:checkout(uid,d),
                        "/api/customer/reconcile":lambda:billing.reconcile(d.get("order_id"),uid,provider) if provider else (_ for _ in ()).throw(Invalid("Stripe sandbox not configured")),
                        "/api/customer/device":lambda:{"id":store.add_device({**d,"user_id":uid})},
                        "/api/customer/revoke":lambda:store.customer_revoke_device(uid,d.get("id")),
                        "/api/customer/config":lambda:{"template":ops.customer_config(meter,uid,d.get("id"))}
                    }
                if self.path in ("/api/config","/api/customer/config"):
                    try: requested(d)
                    except ValueError as e: raise Invalid(str(e)) from None
                    if customer and any(k in d for k in ("server_key","endpoint")):
                        raise Invalid("Node settings are managed by the administrator")
                action=routes.get(self.path)
                if action is None: return self.send(404,{"error":"Not found"})
                network_mutations=("/api/privacy/review","/api/nodes","/api/node-enabled","/api/usage-import","/api/usage-gap-acknowledge",
                    "/api/receipt","/api/device","/api/revoke","/api/user-enabled","/api/plan-enabled","/api/cancel","/api/customer/device","/api/customer/revoke")
                if gateway and self.path in network_mutations:gateway.tick()
                result=action() or {"ok":True}
                if gateway and self.path in network_mutations:
                    synchronized=gateway.tick()
                    result['gateway']=gateway.report(uid) if customer else synchronized
                    if 'gateway_updated' in result:result['gateway_updated']=result['gateway']['available']
                return self.send(200,result)
            except OverflowError: return self.send(413,{"error":"Invalid body size"})
            except TimeoutError: return self.send(408,{"error":"Request timed out"})
            except Missing as e: return self.send(404,{"error":str(e)})
            except Conflict as e: return self.send(409,{"error":str(e)})
            except (Invalid,ValueError,TypeError) as e:
                return self.send(400,{"error":str(e) if isinstance(e,Invalid) else "Invalid request"})
            except (sqlite3.Error,OSError):return self.send(503,{"error":"Local data unavailable"})
            except Exception:
                return self.send(500,{"error":"Internal server error"})
    return Handler

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8787)
    parser.add_argument("--db",default="vpn-local.sqlite3")
    args=parser.parse_args()
    token=os.environ.get("VPN_ADMIN_TOKEN","")
    if len(token)<32 or not token.isascii() or not token.isprintable(): parser.error("Set VPN_ADMIN_TOKEN to a random ASCII token (at least 32 characters)")
    os.umask(0o077)
    store=Store(args.db)
    stripe_key=os.environ.get("VPN_STRIPE_TEST_KEY")
    webhook_secret=os.environ.get("VPN_STRIPE_WEBHOOK_SECRET")
    provider=StripeTest(stripe_key) if stripe_key else None
    if webhook_secret and (not provider or not webhook_secret.startswith("whsec_")): parser.error("Test provider and webhook secret required")
    try:public_origin=configured_origin(os.environ.get("VPN_PUBLIC_ORIGIN"))
    except Invalid as error:parser.error(str(error))
    revision=os.environ.get("VPN_DEPLOYMENT_REVISION")
    if revision and not re.fullmatch(r"[0-9a-f]{40}",revision):parser.error("Invalid deployment revision")
    gateway=Gateway(store) if os.environ.get("VPN_GATEWAY_ENABLED")=="1" else None
    if gateway:gateway.start()
    server=BoundedServer(("127.0.0.1",args.port),handler(store,token,args.port,provider,webhook_secret,gateway,public_origin,revision))
    print(f"Local VPN admin: http://127.0.0.1:{args.port}",flush=True)
    try: server.serve_forever()
    finally:
        server.server_close()
        if gateway:gateway.close()
if __name__=="__main__": main()
