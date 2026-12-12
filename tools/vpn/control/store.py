"""Local-only VPN management model. Desired state is never applied implicitly."""
import base64
import binascii
import ipaddress
import hashlib
import secrets
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from .products import GLOBAL,catalog,requested,local_product,migrate_product_column

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,price_cents INTEGER NOT NULL,currency TEXT NOT NULL,days INTEGER NOT NULL,quota_bytes INTEGER NOT NULL,device_limit INTEGER NOT NULL,enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT NOT NULL UNIQUE,enabled INTEGER NOT NULL DEFAULT 1,created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS subscriptions(user_id TEXT PRIMARY KEY REFERENCES users(id),plan_id TEXT NOT NULL REFERENCES plans(id),expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(ref TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),plan_id TEXT NOT NULL REFERENCES plans(id),amount_cents INTEGER NOT NULL,currency TEXT NOT NULL,created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,public_key TEXT NOT NULL UNIQUE,address TEXT NOT NULL UNIQUE,enabled INTEGER NOT NULL DEFAULT 1,created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS customer_tokens(user_id TEXT PRIMARY KEY REFERENCES users(id),digest TEXT NOT NULL UNIQUE,expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,action TEXT NOT NULL,target TEXT NOT NULL,created INTEGER NOT NULL);
"""
class Invalid(ValueError): pass
class Missing(Invalid): pass
class Conflict(Invalid): pass

def string(value, label, limit=100):
    if not isinstance(value,str) or not value.strip() or len(value)>limit or any(ord(c)<32 or ord(c)==127 for c in value):
        raise Invalid("Invalid "+label)
    return value.strip()

def integer(value,label,lo,hi):
    if type(value) is not int or not lo<=value<=hi: raise Invalid("Invalid "+label)
    return value

def key(value):
    if not isinstance(value,str): raise Invalid("Invalid public key")
    try: raw=base64.b64decode(value,validate=True)
    except (ValueError,binascii.Error): raise Invalid("Invalid public key") from None
    if len(raw)!=32 or not any(raw) or base64.b64encode(raw).decode()!=value:
        raise Invalid("Invalid public key")
    return value

def flag(value):
    if type(value) is not bool: raise Invalid("Expected boolean")
    return int(value)

class Store:
    def __init__(self,path,clock=None):
        self.path=str(path)
        self.clock=clock or time.time
        with self.db() as conn: conn.executescript(SCHEMA)
        with self.db(True) as conn: migrate_product_column(conn,"plans")

    @contextmanager
    def db(self,write=False):
        conn=sqlite3.connect(self.path,timeout=5)
        conn.row_factory=sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            if write: conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            raise Conflict("Duplicate or conflicting record") from None
        except BaseException:
            conn.rollback()
            raise
        finally: conn.close()

    def now(self): return int(self.clock())
    def audit(self,c,action,target):
        c.execute("INSERT INTO audit(action,target,created) VALUES(?,?,?)",(action,target,self.now()))
    def one(self,c,table,id):
        if table not in ("users","plans","devices"): raise RuntimeError("Invalid table")
        row=c.execute(f"SELECT * FROM {table} WHERE id=?",(id,)).fetchone()
        if row is None: raise Missing("Record not found")
        return row

    def add_plan(self,d):
        try: product_id=requested(d)
        except ValueError as e: raise Invalid(str(e)) from None
        name=string(d.get("name"),"plan name",60)
        price=integer(d.get("price_cents"),"price cents",0,100000000)
        currency=d.get("currency")
        if currency not in ("NZD","AUD","USD","CNY"): raise Invalid("Unsupported currency")
        days=integer(d.get("days"),"days",1,366)
        quota=integer(d.get("quota_gb"),"quota GB (decimal)",1,100000)*1000000000
        limit=integer(d.get("device_limit"),"device limit",1,20)
        id=uuid.uuid4().hex
        with self.db(True) as c:
            c.execute("INSERT INTO plans(id,name,price_cents,currency,days,quota_bytes,device_limit,enabled,product_id) VALUES(?,?,?,?,?,?,?,1,?)",(id,name,price,currency,days,quota,limit,product_id))
            self.audit(c,"plan.create",id)
        return id

    def add_user(self,d):
        email=string(d.get("email"),"email",254).lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email): raise Invalid("Invalid email")
        id=uuid.uuid4().hex
        with self.db(True) as c:
            c.execute("INSERT INTO users VALUES(?,?,1,?)",(id,email,self.now()))
            self.audit(c,"user.create",id)
        return id

    def set_enabled(self,table,id,enabled):
        v=flag(enabled)
        with self.db(True) as c:
            row=self.one(c,table,id)
            if table=="plans" and v and row["product_id"]!=GLOBAL: raise Invalid("Product unavailable")
            c.execute(f"UPDATE {table} SET enabled=? WHERE id=?",(v,id))
            if table=="users" and not v:
                c.execute("DELETE FROM customer_tokens WHERE user_id=?",(id,))
                if c.execute("SELECT 1 FROM sqlite_master WHERE type=\x27table\x27 AND name=\x27account_codes\x27").fetchone():
                    c.execute("DELETE FROM account_codes WHERE email=(SELECT email FROM users WHERE id=?)",(id,))
            self.audit(c,table+".enabled",id)

    def record_receipt(self,d):
        """Operator-recorded external settlement; never initiates or verifies payments."""
        try: requested(d)
        except ValueError as e: raise Invalid(str(e)) from None
        ref=string(d.get("reference"),"receipt reference",120)
        uid=string(d.get("user_id"),"user id")
        pid=string(d.get("plan_id"),"plan id")
        amount=integer(d.get("amount_cents"),"amount cents",0,100000000)
        currency=d.get("currency")
        with self.db(True) as c:
            existing=c.execute("SELECT * FROM receipts WHERE ref=?",(ref,)).fetchone()
            if existing:
                if tuple(existing[k] for k in ("user_id","plan_id","amount_cents","currency"))!=(uid,pid,amount,currency):
                    raise Conflict("Receipt reference reused with different details")
                return {"duplicate":True}
            user=self.one(c,"users",uid)
            plan=self.one(c,"plans",pid)
            if not user["enabled"] or not plan["enabled"] or plan["product_id"]!=GLOBAL: raise Invalid("User or plan disabled or product unavailable")
            if amount!=plan["price_cents"] or currency!=plan["currency"]: raise Invalid("Amount or currency does not match plan")
            old=c.execute("SELECT * FROM subscriptions WHERE user_id=?",(uid,)).fetchone()
            now=self.now()
            if old and old["expires"]>now and old["plan_id"]!=pid:
                raise Conflict("Changing an active plan requires explicit cancellation")
            count=c.execute("SELECT COUNT(*) FROM devices WHERE user_id=? AND enabled=1",(uid,)).fetchone()[0]
            if count>plan["device_limit"]: raise Conflict("Revoke excess devices before renewing")
            expiry=max(now,old["expires"] if old else now)+plan["days"]*86400
            c.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",(ref,uid,pid,amount,currency,now))
            c.execute("INSERT INTO subscriptions VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET plan_id=excluded.plan_id,expires=excluded.expires",(uid,pid,expiry))
            self.audit(c,"receipt.record_manual",uid)
            return {"duplicate":False,"expires":expiry}

    def cancel(self,uid):
        with self.db(True) as c:
            self.one(c,"users",uid)
            c.execute("DELETE FROM subscriptions WHERE user_id=?",(uid,))
            self.audit(c,"subscription.cancel",uid)

    def active(self,c,uid):
        return c.execute("""SELECT s.*,p.device_limit,p.quota_bytes FROM subscriptions s
        JOIN users u ON u.id=s.user_id JOIN plans p ON p.id=s.plan_id
        WHERE s.user_id=? AND u.enabled=1 AND s.expires>? AND p.product_id='global_vpn'""",(uid,self.now())).fetchone()

    def add_device(self,d):
        try: requested(d)
        except ValueError as e: raise Invalid(str(e)) from None
        uid=string(d.get("user_id"),"user id")
        name=string(d.get("name"),"device name",80)
        pub=key(d.get("public_key"))
        id=uuid.uuid4().hex
        with self.db(True) as c:
            self.one(c,"users",uid)
            active=self.active(c,uid)
            if not active: raise Invalid("No active subscription")
            count=c.execute("SELECT COUNT(*) FROM devices WHERE user_id=? AND enabled=1",(uid,)).fetchone()[0]
            if count>=active["device_limit"]: raise Conflict("Device limit reached")
            addresses={r[0] for r in c.execute("SELECT address FROM devices")}
            # Never reuse a revoked address implicitly.
            addr=next((str(a)+"/32" for a in ipaddress.ip_network("10.66.0.0/24").hosts() if str(a)!="10.66.0.1" and str(a)+"/32" not in addresses),None)
            if not addr: raise Conflict("Address pool exhausted")
            c.execute("INSERT INTO devices VALUES(?,?,?,?,?,1,?)",(id,uid,name,pub,addr,self.now()))
            self.audit(c,"device.enroll_desired",id)
        return id

    def revoke(self,id):
        self.set_enabled("devices",id,False)

    def desired(self):
        with self.db() as c:
            rows=c.execute("""SELECT d.id,d.public_key,d.address,d.user_id FROM devices d JOIN users u ON u.id=d.user_id
            JOIN subscriptions s ON s.user_id=u.id JOIN plans p ON p.id=s.plan_id WHERE p.product_id='global_vpn' AND d.enabled=1 AND u.enabled=1 AND s.expires>? ORDER BY d.address""",(self.now(),)).fetchall()
            return {"mode":"desired_only","product_id":GLOBAL,"applied":False,"quota_enforced":False,"peers":[dict(r) for r in rows]}

    def snapshot(self):
        with self.db() as c:
            result={t:[dict(r) for r in c.execute(f"SELECT * FROM {t}")] for t in ("plans","users","subscriptions","devices","receipts")}
            result["audit"]=[dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100")]
            result.update({"products":catalog(),"active_product_id":GLOBAL,"now":self.now(),"mode":"local_offline","gateway_connected":False,"payment_gateway_connected":False,"usage_available":False})
            return result

    def config(self,id,server_key,endpoint):
        server_key=key(server_key)
        # Literal IPv4 only for initial server design, no URLs or command fragments.
        if not isinstance(endpoint,str): raise Invalid("Invalid endpoint")
        try:
            host,port=endpoint.rsplit(":",1)
            ipaddress.IPv4Address(host)
            if not port.isascii() or not port.isdecimal() or not 1<=int(port)<=65535: raise ValueError
        except ValueError: raise Invalid("Invalid IPv4 endpoint") from None
        with self.db() as c:
            device=self.one(c,"devices",id)
            if not device["enabled"] or not self.active(c,device["user_id"]): raise Invalid("Device is not entitled")
            return ("# TEMPLATE ONLY: insert private key generated on this device.\n"
                    "# IPv4 only; verify IPv6/DNS leak protection before use.\n"
                    f"[Interface]\nPrivateKey = <LOCAL_PRIVATE_KEY>\nAddress = {device['address']}\nDNS = 1.1.1.1\n\n"
                    f"[Peer]\nPublicKey = {server_key}\nEndpoint = {endpoint}\nAllowedIPs = 0.0.0.0/0, ::/0\nPersistentKeepalive = 25\n")

    def issue_customer_token(self,uid):
        value=secrets.token_urlsafe(32)
        digest=hashlib.sha256(value.encode()).hexdigest()
        with self.db(True) as c:
            u=self.one(c,"users",uid)
            if not u["enabled"]: raise Invalid("User disabled")
            expires=self.now()+30*86400
            c.execute("INSERT INTO customer_tokens VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET digest=excluded.digest,expires=excluded.expires",(uid,digest,expires))
            self.audit(c,"customer_token.rotate",uid)
        return {"token":value,"expires":expires}

    def revoke_customer_token(self,uid):
        with self.db(True) as c:
            self.one(c,"users",uid)
            c.execute("DELETE FROM customer_tokens WHERE user_id=?",(uid,))
            self.audit(c,"customer_token.revoke",uid)

    def customer_auth(self,token):
        if not isinstance(token,str) or len(token)!=43 or not token.isascii(): return None
        digest=hashlib.sha256(token.encode()).hexdigest()
        with self.db() as c:
            row=c.execute("""SELECT t.user_id FROM customer_tokens t JOIN users u ON u.id=t.user_id
                WHERE t.digest=? AND t.expires>? AND u.enabled=1""",(digest,self.now())).fetchone()
            return row["user_id"] if row else None

    def customer_snapshot(self,uid):
        with self.db() as c:
            u=self.one(c,"users",uid)
            if not u["enabled"]: raise Missing("Record not found")
            s=c.execute("""SELECT s.expires,p.name,p.currency,p.price_cents,p.quota_bytes,p.device_limit,p.product_id
                FROM subscriptions s JOIN plans p ON p.id=s.plan_id WHERE s.user_id=?""",(uid,)).fetchone()
            return {"email":u["email"],"subscription":dict(s) if s else None,
                "active":bool(s and s["expires"]>self.now() and s["product_id"]==GLOBAL),
                "devices":[dict(r) for r in c.execute("SELECT id,name,address,enabled,created FROM devices WHERE user_id=?",(uid,))],
                "receipts":[dict(r) for r in c.execute("SELECT ref,amount_cents,currency,created FROM receipts WHERE user_id=?",(uid,))],
                "plans":[dict(r) for r in c.execute("SELECT id,name,price_cents,currency,days,quota_bytes,device_limit,product_id FROM plans WHERE enabled=1 AND product_id=\x27global_vpn\x27")],
                "products":catalog(),"active_product_id":GLOBAL,"mode":"local_offline","payment_gateway_connected":False,"gateway_connected":False,"usage_available":False}

    def customer_revoke_device(self,uid,id):
        with self.db(True) as c:
            d=self.one(c,"devices",id)
            if d["user_id"]!=uid: raise Missing("Record not found")
            c.execute("UPDATE devices SET enabled=0 WHERE id=?",(id,))
            self.audit(c,"device.revoke_customer",id)

    def customer_config(self,uid,id,server_key,endpoint):
        with self.db() as c:
            d=self.one(c,"devices",id)
            if d["user_id"]!=uid: raise Missing("Record not found")
        return self.config(id,server_key,endpoint)

    def logout_customer(self,uid,token):
        if not isinstance(token,str) or len(token)!=43:raise Invalid("Invalid token")
        digest=hashlib.sha256(token.encode()).hexdigest()
        with self.db(True) as c:
            deleted=c.execute("DELETE FROM customer_tokens WHERE user_id=? AND digest=?",(uid,digest)).rowcount
            if deleted:self.audit(c,"customer_token.logout",uid)
        return {"revoked":bool(deleted)}
