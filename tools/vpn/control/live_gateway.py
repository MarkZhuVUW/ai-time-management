"""Single-node gateway reconciliation and measured accounting through a constrained helper."""
import hashlib
import json
import os
import sqlite3
import subprocess
import threading
import time
from .store import Invalid,integer,key,string
from .gateway import parse_allowed_ips,parse_transfer,plan
from .metering import Metering
from .operations import Operations


class Gateway:
    def __init__(self,store,helper=None):
        self.store=store;self.meter=Metering(store);self.ops=Operations(store)
        self.helper=helper or ["sudo","-n",os.environ.get("VPN_GATEWAY_HELPER","/usr/local/sbin/vpn-peer-agent")]
        self.lock=threading.Lock();self.stopped=threading.Event();self.thread=None
        self.status={"configured":True,"available":False,"applied":False,"error":"Waiting for first gateway synchronization","peers":[]}
    def call(self,payload):
        result=subprocess.run(self.helper,input=json.dumps(payload).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=12)
        if result.returncode or len(result.stdout)>262144:raise Invalid("Gateway helper unavailable")
        body=json.loads(result.stdout)
        if not isinstance(body,dict) or body.get("ok") is not True:raise Invalid("Gateway helper rejected operation")
        return body
    def observation(self,body,historical=False):
        public=key(body.get("server_public_key"));epoch=string(body.get("epoch"),"gateway epoch",120)
        observed=integer(body.get("observed"),"gateway time",0,2**62)
        stamp=integer(body.get("observed_ns"),"gateway sample time",0,2**63-1)
        if observed>self.store.now()+30 or (not historical and abs(observed-self.store.now())>30) or stamp//1000000000!=observed:raise Invalid("Gateway clock mismatch")
        allowed=parse_allowed_ips(body.get("allowed_ips"));counters=parse_transfer(body.get("transfer"),epoch,observed)
        if set(allowed)!=set(counters):raise Invalid("Inconsistent gateway observation")
        hands={}
        raw=body.get("handshakes")
        if not isinstance(raw,str) or len(raw)>65536:raise Invalid("Invalid handshake observation")
        for line in raw.splitlines():
            parts=line.split()
            if len(parts)!=2 or not parts[1].isascii() or not parts[1].isdecimal():raise Invalid("Invalid handshake observation")
            pub=key(parts[0])
            if pub in hands:raise Invalid("Duplicate handshake observation")
            hands[pub]=integer(int(parts[1]),"handshake",0,self.store.now()+30)
        if set(hands)!=set(allowed):raise Invalid("Incomplete handshake observation")
        return {"public":public,"epoch":epoch,"time_ns":stamp,"time":observed,"allowed":allowed,"counters":counters,"handshakes":hands}
    def consume(self,obs,fresh=None,activation_ns=None,checkpoint=False):
        fresh=fresh or set()
        with self.store.db(True) as c:
            devices={r["public_key"]:dict(r) for r in c.execute("SELECT id,user_id,public_key FROM devices")}
            for pub,sample in obs["counters"].items():
                device=devices.get(pub)
                if not device:continue
                period=self.meter.period(c,device["user_id"],obs["time"])
                previous=c.execute("SELECT * FROM gateway_cursors WHERE public_key=?",(pub,)).fetchone()
                previous=dict(previous) if previous else None
                if pub in fresh:
                    previous={"epoch":obs["epoch"],"time_ns":activation_ns,"rx":0,"tx":0,
                        "period_start":period[0] if period else None,"period_end":period[1] if period else None}
                bucket=period or ((previous["period_start"],previous["period_end"],None) if previous and previous["period_start"] is not None else None)
                reason=None
                if previous and obs["time_ns"]<=previous["time_ns"]:
                    if checkpoint:continue
                    raise Invalid("Out-of-order gateway sample")
                if not previous:reason="missing_baseline"
                elif previous["epoch"]!=obs["epoch"] or sample["rx"]<previous["rx"] or sample["tx"]<previous["tx"]:reason="counter_reset"
                elif bucket:
                    start=previous["time_ns"];end=obs["time_ns"]
                    overlap=c.execute("SELECT 1 FROM usage_intervals WHERE device_id=? AND source!='fixture' AND start*1000000000<? AND end*1000000000>?",(device["id"],end,start)).fetchone()
                    if overlap:reason="import_overlap"
                    else:
                        rx=sample["rx"]-previous["rx"];tx=sample["tx"]-previous["tx"]
                        id=hashlib.sha256(json.dumps([pub,obs["epoch"],start,end,sample["rx"],sample["tx"]]).encode()).hexdigest()
                        c.execute("INSERT OR IGNORE INTO gateway_usage VALUES(?,?,?,?,?,?,?,?)",(id,device["id"],start,end,bucket[0],bucket[1],rx,tx))
                if reason and bucket:
                    id=hashlib.sha256(json.dumps([pub,obs["epoch"],obs["time_ns"],reason]).encode()).hexdigest()
                    c.execute("INSERT OR IGNORE INTO gateway_gaps VALUES(?,?,?,?,?,NULL)",(id,device["user_id"],bucket[0],reason,self.store.now()))
                    self.store.audit(c,"gateway.measurement_gap."+reason,device["id"])
                c.execute("INSERT INTO gateway_cursors VALUES(?,?,?,?,?,?,?) ON CONFLICT(public_key) DO UPDATE SET epoch=excluded.epoch,time_ns=excluded.time_ns,rx=excluded.rx,tx=excluded.tx,period_start=excluded.period_start,period_end=excluded.period_end",
                    (pub,obs["epoch"],obs["time_ns"],sample["rx"],sample["tx"],bucket[0] if bucket else None,bucket[1] if bucket else None))
    def retire_absent(self,obs,checkpoint=None):
        """Only a verified final checkpoint can close an unexpectedly absent peer."""
        with self.store.db(True) as c:
            if checkpoint:
                for pub in set(checkpoint["counters"])-set(obs["allowed"]):
                    c.execute("DELETE FROM gateway_cursors WHERE public_key=? AND time_ns<=?",(pub,checkpoint["time_ns"]))
            rows=c.execute("SELECT g.*,d.id AS device_id,d.user_id FROM gateway_cursors g JOIN devices d ON d.public_key=g.public_key").fetchall()
            for row in rows:
                pub=row["public_key"]
                if pub in obs["allowed"]:continue
                if obs["time_ns"]<=row["time_ns"]:raise Invalid("Out-of-order missing-peer observation")
                period=self.meter.period(c,row["user_id"],obs["time"])
                start=period[0] if period else row["period_start"]
                if start is not None:
                    id=hashlib.sha256(json.dumps([pub,row["epoch"],row["time_ns"],"missing_peer"]).encode()).hexdigest()
                    c.execute("INSERT OR IGNORE INTO gateway_gaps VALUES(?,?,?,?,?,NULL)",(id,row["user_id"],start,"missing_peer",self.store.now()))
                    self.store.audit(c,"gateway.measurement_gap.missing_peer",row["device_id"])
                c.execute("DELETE FROM gateway_cursors WHERE public_key=?",(pub,))
    def tick(self):
        with self.lock:
            try:
                raw=self.call({"action":"snapshot"});obs=self.observation(raw)
                nodes=[n for n in self.ops.nodes() if n["product_id"]=="global_vpn" and n["public_key"]==obs["public"]]
                connection=self.ops.connection()
                if len(nodes)!=1 or (nodes[0]["enabled"] and (not connection["configured"] or connection["node_id"]!=nodes[0]["id"])):
                    raise Invalid("Register exactly one Global VPN node matching the actual gateway key")
                checkpoint=self.observation(raw["watchdog_snapshot"],historical=True) if raw.get("watchdog_snapshot") else None
                if checkpoint:self.consume(checkpoint,checkpoint=True)
                self.consume(obs)
                self.retire_absent(obs,checkpoint)
                desired=self.meter.desired()
                if not nodes[0]["enabled"]:desired["peers"]=[]
                if len(desired["peers"])>nodes[0]["capacity"]:raise Invalid("Registered node capacity exceeded")
                changes=plan(desired,raw["allowed_ips"])
                if any(changes[name] for name in ("add","remove","replace")):
                    payload={"action":"apply","server_public_key":obs["public"],"peers":[{k:peer[k] for k in ("public_key","address")} for peer in desired["peers"]]}
                    result=self.call(payload);self.consume(self.observation(result["previous_snapshot"]));after=self.observation(result)
                    target={r["public_key"] for r in desired["peers"]}
                    activation=integer(result.get("activation_ns"),"activation time",0,after["time_ns"]-1)
                    self.consume(after,target-set(obs["allowed"]),activation)
                    with self.store.db(True) as c:
                        for pub in set(obs["allowed"])-target:c.execute("DELETE FROM gateway_cursors WHERE public_key=?",(pub,))
                    obs=after;raw=result
                checked=plan(desired,raw["allowed_ips"])
                if any(checked[name] for name in ("add","remove","replace")):raise Invalid("Gateway readback mismatch")
                self.call({"action":"confirm","server_public_key":obs["public"],"peers":[{k:peer[k] for k in ("public_key","address")} for peer in desired["peers"]]})
                ids={r["public_key"]:r["id"] for r in desired["peers"]}
                peers=[{"id":ids[pub],"rx":sample["rx"],"tx":sample["tx"],"last_handshake":obs["handshakes"][pub],
                    "connected":obs["handshakes"][pub]>0 and obs["time"]-obs["handshakes"][pub]<=180} for pub,sample in obs["counters"].items() if pub in ids]
                self.status={"configured":True,"available":True,"applied":True,"error":None,"updated":self.store.now(),"node_id":nodes[0]["id"],
                    "node_enabled":bool(nodes[0]["enabled"]),"peers":peers,"quota_enforced":True,"source":"actual local WireGuard helper"}
            except Exception as error:
                reason=str(error) if isinstance(error,Invalid) else type(error).__name__
                self.status={"configured":True,"available":False,"applied":False,"error":"Gateway synchronization pending: "+reason,"updated":self.store.now(),"peers":[]}
            return self.report()
    def report(self,uid=None):
        result=dict(self.status);result["peers"]=list(result["peers"])
        if result.get("available") and self.store.now()-result["updated"]>5:
            result.update({"available":False,"applied":False,"quota_enforced":False,"error":"Gateway observation is stale"})
        if uid is not None:
            with self.store.db() as c:owned={r[0] for r in c.execute("SELECT id FROM devices WHERE user_id=?",(uid,))}
            result["peers"]=[p for p in result["peers"] if p["id"] in owned]
        return result
    def start(self):
        def loop():
            while not self.stopped.is_set():self.tick();self.stopped.wait(1)
        self.thread=threading.Thread(target=loop,name="vpn-gateway",daemon=True);self.thread.start()
    def close(self):
        self.stopped.set()
        if self.thread:self.thread.join(timeout=15)
