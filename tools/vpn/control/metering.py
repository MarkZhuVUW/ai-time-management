"""Offline reconciliation of imported measured intervals, not live gateway usage."""
from .store import Invalid, Conflict, Missing, integer, string
import hashlib
import json

SCHEMA="""
CREATE TABLE IF NOT EXISTS usage_intervals(
 id TEXT PRIMARY KEY,device_id TEXT NOT NULL REFERENCES devices(id),start INTEGER NOT NULL,end INTEGER NOT NULL,
 rx INTEGER NOT NULL,tx INTEGER NOT NULL,source TEXT NOT NULL,digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gateway_cursors(public_key TEXT PRIMARY KEY,epoch TEXT NOT NULL,time_ns INTEGER NOT NULL,
 rx INTEGER NOT NULL,tx INTEGER NOT NULL,period_start INTEGER,period_end INTEGER);
CREATE TABLE IF NOT EXISTS gateway_usage(id TEXT PRIMARY KEY,device_id TEXT NOT NULL REFERENCES devices(id),
 start_ns INTEGER NOT NULL,end_ns INTEGER NOT NULL,period_start INTEGER NOT NULL,period_end INTEGER NOT NULL,rx INTEGER NOT NULL,tx INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS gateway_gaps(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),period_start INTEGER NOT NULL,
 reason TEXT NOT NULL,created INTEGER NOT NULL,acknowledged INTEGER);
"""
class Metering:
    def __init__(self,store):
        self.store=store
        with store.db() as c: c.executescript(SCHEMA)
    def period(self,c,uid,now):
        s=self.store.active(c,uid)
        if not s: return None
        plan=self.store.one(c,"plans",s["plan_id"])
        seconds=plan["days"]*86400
        end=s["expires"]-((s["expires"]-now-1)//seconds)*seconds
        return end-seconds,end,plan["quota_bytes"]
    def record(self,d):
        id=string(d.get("id"),"interval ID",150)
        device=string(d.get("device_id"),"device ID")
        start=integer(d.get("start"),"start",0,2**62)
        end=integer(d.get("end"),"end",1,2**62)
        rx=integer(d.get("rx"),"received bytes",0,2**50)
        tx=integer(d.get("tx"),"sent bytes",0,2**50)
        source=string(d.get("source"),"measurement source",100)
        if source not in ("operator-import","fixture"): raise Invalid("Unknown measurement source")
        if start>=end or end>self.store.now(): raise Invalid("Invalid measurement time range")
        digest=hashlib.sha256(json.dumps([device,start,end,rx,tx,source],separators=(",",":")).encode()).hexdigest()
        with self.store.db(True) as c:
            old=c.execute("SELECT digest FROM usage_intervals WHERE id=?",(id,)).fetchone()
            if old:
                if old["digest"]!=digest: raise Conflict("Interval ID reused")
                return {"duplicate":True}
            dev=self.store.one(c,"devices",device)
            if start<dev["created"]: raise Invalid("Interval predates device")
            if c.execute("SELECT 1 FROM usage_intervals WHERE device_id=? AND (source=? OR (source!='fixture' AND ?!='fixture')) AND start<? AND end>?",(device,source,source,end,start)).fetchone():
                raise Conflict("Overlapping interval; split or reconcile before import")
            if source!='fixture' and c.execute("SELECT 1 FROM gateway_usage WHERE device_id=? AND start_ns<? AND end_ns>?",(device,end*1000000000,start*1000000000)).fetchone():
                raise Conflict("Interval overlaps live gateway accounting")
            period=self.period(c,dev["user_id"],self.store.now())
            if not period or start<period[0] or end>period[1]:
                raise Invalid("Import must fit current subscription period; historical/cross-period allocation needs separate review")
            c.execute("INSERT INTO usage_intervals VALUES(?,?,?,?,?,?,?,?)",(id,device,start,end,rx,tx,source,digest))
            self.store.audit(c,"usage.import."+source,id)
            return {"duplicate":False}
    def report(self,uid):
        with self.store.db() as c:
            self.store.one(c,"users",uid)
            period=self.period(c,uid,self.store.now())
            if not period: return {"active":False,"available":False,"enforced":False}
            start,end,quota=period
            rows=c.execute("""SELECT i.source,COUNT(*) AS samples,SUM(i.rx+i.tx) AS total
                FROM usage_intervals i JOIN devices d ON d.id=i.device_id
                WHERE d.user_id=? AND i.start>=? AND i.end<=? GROUP BY i.source""",(uid,start,end)).fetchall()
            by_source={r["source"]:dict(r) for r in rows}
            measured=by_source.get("operator-import")
            fixture=by_source.get("fixture")
            live=c.execute("SELECT COUNT(*) AS samples,COALESCE(SUM(g.rx+g.tx),0) AS total FROM gateway_usage g JOIN devices d ON d.id=g.device_id WHERE d.user_id=? AND g.period_start=? AND g.period_end=?",(uid,start,end)).fetchone()
            gaps=[dict(r) for r in c.execute("SELECT id,reason,created,acknowledged FROM gateway_gaps WHERE user_id=? AND period_start=? ORDER BY created",(uid,start))]
            used=(measured["total"] if measured else 0)+live["total"] if measured or live["samples"] else None
            return {"active":True,"period_start":start,"period_end":end,"quota_bytes":quota,
                "imported_bytes":used,"fixture_bytes":fixture["total"] if fixture else None,
                "available":used is not None,"quota_exceeded":used>=quota if used is not None else None,
                "gateway_bytes":live["total"] if live["samples"] else None,"usage_gaps":gaps,
                "usage_uncertain":any(r["acknowledged"] is None for r in gaps),"measurement_complete":bool(live["samples"]) and not bool(gaps),
                "allocation":"counter deltas charged to the period containing collection; ended-session final sample uses the last entitled period",
                "enforced":False,"source":"gateway counters and operator imports" if live["samples"] else "operator import; completeness not verified"}
    def acknowledge_gap(self,uid,confirm):
        if confirm is not True:raise Invalid("Explicit measurement-gap acknowledgement required")
        with self.store.db(True) as c:
            self.store.one(c,"users",uid)
            c.execute("UPDATE gateway_gaps SET acknowledged=? WHERE user_id=? AND acknowledged IS NULL",(self.store.now(),uid))
            self.store.audit(c,"gateway.measurement_gap_acknowledged",uid)
        return {"measurement_complete":False,"acknowledged":True}
    def desired(self):
        desired=self.store.desired()
        reports={p["user_id"]:self.report(p["user_id"]) for p in desired["peers"]}
        desired["peers"]=[p for p in desired["peers"] if reports[p["user_id"]]["quota_exceeded"] is not True and reports[p["user_id"]].get("usage_uncertain") is not True]
        desired["quota_decision"]="offline desired state only; imported quota exhaustion excludes peer; no live enforcement"
        return desired

    def config(self,id,server_key,endpoint,uid=None):
        """Use the same imported-quota decision as the gateway desired state."""
        with self.store.db() as c:
            device=self.store.one(c,"devices",id)
            if uid is not None and device["user_id"]!=uid:raise Missing("Record not found")
            user_id=device["user_id"]
        report=self.report(user_id)
        if report.get("usage_uncertain") is True:raise Invalid("Gateway usage requires operator review")
        if report.get("quota_exceeded") is True:
            raise Invalid("Imported traffic quota exhausted")
        return self.store.config(id,server_key,endpoint)

def counter_delta(previous,current):
    """Adapter boundary: never assume a counter reset represents zero lost bytes."""
    for sample in (previous,current):
        for field in ("rx","tx","time"):
            integer(sample.get(field),field,0,2**62)
        string(sample.get("epoch"),"counter epoch")
    if current["time"]<=previous["time"]: raise Invalid("Out-of-order sample")
    if previous["epoch"]!=current["epoch"] or any(current[k]<previous[k] for k in ("rx","tx")):
        return {"known":False,"reason":"counter reset or restart; interval incomplete"}
    return {"known":True,"start":previous["time"],"end":current["time"],
            "rx":current["rx"]-previous["rx"],"tx":current["tx"]-previous["tx"]}
