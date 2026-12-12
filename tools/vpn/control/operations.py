"""Offline node inventory, lifecycle reminders and accounting summaries."""
import ipaddress
import uuid
from datetime import datetime, timezone
from .store import Invalid, Missing, Conflict, integer, string, key, flag
from .products import GLOBAL,requested,migrate_product_column

SCHEMA="""
CREATE TABLE IF NOT EXISTS nodes(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,region TEXT NOT NULL,
 endpoint TEXT NOT NULL UNIQUE,public_key TEXT NOT NULL UNIQUE,capacity INTEGER NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1,created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS node_observations(id TEXT PRIMARY KEY,node_id TEXT NOT NULL REFERENCES nodes(id),
 observed INTEGER NOT NULL,status TEXT NOT NULL,source TEXT NOT NULL,rtt_ms INTEGER,
 UNIQUE(node_id,observed,source));
CREATE TABLE IF NOT EXISTS expenses(id TEXT PRIMARY KEY,reference TEXT NOT NULL UNIQUE,
 amount_cents INTEGER NOT NULL,currency TEXT NOT NULL,category TEXT NOT NULL,created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reminder_reviews(user_id TEXT NOT NULL REFERENCES users(id),expires INTEGER NOT NULL,
 threshold_days INTEGER NOT NULL,reviewed INTEGER NOT NULL,PRIMARY KEY(user_id,expires,threshold_days));
"""
def endpoint(value):
    if not isinstance(value,str): raise Invalid("Invalid IPv4 endpoint")
    try:
        host,port=value.rsplit(":",1)
        host=str(ipaddress.IPv4Address(host))
        if not port.isascii() or not port.isdecimal() or not 1<=int(port)<=65535: raise ValueError()
    except ValueError: raise Invalid("Invalid IPv4 endpoint") from None
    return host+":"+str(int(port))

class Operations:
    def __init__(self,store):
        self.store=store
        with store.db() as c:c.executescript(SCHEMA)
        with store.db(True) as c:migrate_product_column(c,"nodes")
    def node(self,c,id):
        row=c.execute("SELECT * FROM nodes WHERE id=?",(id,)).fetchone()
        if row is None: raise Missing("Node not found")
        return row
    def add_node(self,d):
        try: product_id=requested(d)
        except ValueError as e: raise Invalid(str(e)) from None
        name=string(d.get("name"),"node name",60);region=string(d.get("region"),"region",60)
        addr=endpoint(d.get("endpoint"));pub=key(d.get("public_key"))
        capacity=integer(d.get("capacity"),"capacity",1,253)
        id=uuid.uuid4().hex
        with self.store.db(True) as c:
            c.execute("INSERT INTO nodes(id,name,region,endpoint,public_key,capacity,enabled,created,product_id) VALUES(?,?,?,?,?,?,1,?,?)",(id,name,region,addr,pub,capacity,self.store.now(),product_id))
            self.store.audit(c,"node.register_local",id)
        return id
    def enable_node(self,id,enabled):
        v=flag(enabled)
        with self.store.db(True) as c:
            node=self.node(c,id)
            if v and node["product_id"]!=GLOBAL:raise Invalid("Product unavailable")
            c.execute("UPDATE nodes SET enabled=? WHERE id=?",(v,id))
            self.store.audit(c,"node.enabled_local",id)
    def observe(self,d):
        id=string(d.get("id"),"observation id",120);node=string(d.get("node_id"),"node ID")
        when=integer(d.get("observed"),"observation time",0,self.store.now())
        status=d.get("status");source=d.get("source");rtt=d.get("rtt_ms")
        if status not in ("reachable","unreachable","unknown") or source not in ("operator-import","fixture"):
            raise Invalid("Invalid observation")
        if rtt is not None:
            rtt=integer(rtt,"latency",0,120000)
            if status!="reachable":raise Invalid("Latency requires reachable observation")
        with self.store.db(True) as c:
            self.node(c,node)
            if when<self.node(c,node)["created"]:raise Invalid("Observation predates registry entry")
            existing=c.execute("SELECT * FROM node_observations WHERE id=?",(id,)).fetchone()
            if existing:
                if tuple(existing[k] for k in ("node_id","observed","status","source","rtt_ms"))!=(node,when,status,source,rtt):
                    raise Conflict("Observation ID reused")
                return {"duplicate":True}
            c.execute("INSERT INTO node_observations VALUES(?,?,?,?,?,?)",(id,node,when,status,source,rtt))
            self.store.audit(c,"node.observation."+source,id)
            return {"duplicate":False}
    def nodes(self):
        with self.store.db() as c:
            result=[]
            for r in c.execute("SELECT * FROM nodes ORDER BY name"):
                node=dict(r)
                obs=c.execute("""SELECT observed,status,rtt_ms FROM node_observations
                    WHERE node_id=? AND source='operator-import' ORDER BY observed DESC LIMIT 1""",(r["id"],)).fetchone()
                node["last_imported_observation"]=dict(obs) if obs else None
                node["observation_stale"]=self.store.now()-obs["observed"]>900 if obs else None
                node["live_status"]="unknown";node["connected"]=False
                result.append(node)
            return result
    def connection(self):
        """Resolve the MVP's single registered gateway; never infer live health."""
        nodes=[n for n in self.nodes() if n["enabled"] and n["product_id"]==GLOBAL]
        if len(nodes)!=1:
            return {"configured":False,"reason":"no_node" if not nodes else "multiple_nodes",
                "gateway_connected":False}
        node=nodes[0]
        return {"configured":True,"node_id":node["id"],"name":node["name"],
            "endpoint":node["endpoint"],"public_key":node["public_key"],
            "gateway_connected":False}
    def customer_config(self,meter,uid,id):
        # Check ownership before disclosing any node configuration.
        with self.store.db() as c:
            device=self.store.one(c,"devices",id)
            if device["user_id"]!=uid:raise Missing("Record not found")
        connection=self.connection()
        if not connection["configured"]:
            raise Conflict("Administrator must configure exactly one enabled Global VPN node")
        return meter.config(id,connection["public_key"],connection["endpoint"],uid)
    def reminders(self):
        now=self.store.now()
        with self.store.db() as c:
            rows=c.execute("""SELECT u.id AS user_id,u.email,s.expires,p.name AS plan
                FROM subscriptions s JOIN users u ON u.id=s.user_id JOIN plans p ON p.id=s.plan_id
                WHERE u.enabled=1 AND s.expires>? AND s.expires<=? ORDER BY s.expires""",(now,now+7*86400)).fetchall()
            result=[]
            for r in rows:
                days=(r["expires"]-now+86399)//86400
                threshold=1 if days<=1 else 3 if days<=3 else 7
                if c.execute("SELECT 1 FROM reminder_reviews WHERE user_id=? AND expires=? AND threshold_days=?",(r["user_id"],r["expires"],threshold)).fetchone():continue
                result.append({**dict(r),"days_left":days,"threshold_days":threshold,"sent":False})
            return result
    def review(self,d):
        uid=string(d.get("user_id"),"user ID");expires=integer(d.get("expires"),"expiry",0,2**62)
        threshold=integer(d.get("threshold_days"),"threshold",1,7)
        if threshold not in (1,3,7):raise Invalid("Invalid threshold")
        with self.store.db(True) as c:
            s=self.store.active(c,uid)
            if not s or s["expires"]!=expires:raise Conflict("Subscription changed")
            days=(expires-self.store.now()+86399)//86400
            if days>7 or threshold!=(1 if days<=1 else 3 if days<=3 else 7):raise Conflict("Reminder no longer current")
            c.execute("INSERT OR IGNORE INTO reminder_reviews VALUES(?,?,?,?)",(uid,expires,threshold,self.store.now()))
            self.store.audit(c,"reminder.reviewed_not_sent",uid)
    def add_expense(self,d):
        ref=string(d.get("reference"),"expense reference",120);category=string(d.get("category"),"category",60)
        amount=integer(d.get("amount_cents"),"amount",0,100000000);currency=d.get("currency")
        if currency not in ("NZD","AUD","USD","CNY"):raise Invalid("Unsupported currency")
        created=integer(d.get("created"),"expense timestamp",0,self.store.now())
        with self.store.db(True) as c:
            existing=c.execute("SELECT * FROM expenses WHERE reference=?",(ref,)).fetchone()
            if existing:
                if tuple(existing[k] for k in ("amount_cents","currency","category","created"))!=(amount,currency,category,created):raise Conflict("Expense reference reused")
                return {"id":existing["id"],"duplicate":True}
            id=uuid.uuid4().hex
            c.execute("INSERT INTO expenses VALUES(?,?,?,?,?,?)",(id,ref,amount,currency,category,created))
            self.store.audit(c,"expense.record_manual",id)
            return {"id":id,"duplicate":False}
    def report(self):
        now=self.store.now()
        with self.store.db() as c:
            totals={}
            for table,label in (("receipts","manual_receipts_cents"),("expenses","manual_expenses_cents")):
                for row in c.execute(f"SELECT currency,SUM(amount_cents) AS total FROM {table} GROUP BY currency"):
                    totals.setdefault(row["currency"],{"manual_receipts_cents":0,"manual_expenses_cents":0})[label]=row["total"]
            for item in totals.values():item["recorded_net_cents"]=item["manual_receipts_cents"]-item["manual_expenses_cents"]
            counts=c.execute("""SELECT COUNT(*) AS users,
                COALESCE(SUM(CASE WHEN u.enabled=1 AND s.expires>? THEN 1 ELSE 0 END),0) AS active,
                COALESCE(SUM(CASE WHEN u.enabled=1 AND s.expires<=? THEN 1 ELSE 0 END),0) AS expired
                FROM users u LEFT JOIN subscriptions s ON s.user_id=u.id""",(now,now)).fetchone()
            return {"currencies":totals,"counts":dict(counts),"expenses":[dict(r) for r in c.execute("SELECT * FROM expenses ORDER BY created DESC")],
                "scope":"all recorded history; not profit, tax or verified settlement; sandbox excluded","fx_applied":False}
