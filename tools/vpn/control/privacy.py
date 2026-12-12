"""Local privacy/support case workflow. No automatic deletion or outbound messages."""
import uuid
from .store import Invalid, Missing, Conflict, string

SCHEMA="""
CREATE TABLE IF NOT EXISTS privacy_cases(
 id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),kind TEXT NOT NULL,
 status TEXT NOT NULL,created INTEGER NOT NULL,reviewed INTEGER,
 UNIQUE(id,user_id));
CREATE UNIQUE INDEX IF NOT EXISTS privacy_open_case ON privacy_cases(user_id,kind) WHERE status='pending';
"""
KINDS=("access","correction","closure","deletion_review","support","abuse_report")

class Privacy:
    def __init__(self,store):
        self.store=store
        with store.db() as c:c.executescript(SCHEMA)
    def request(self,uid,kind):
        if kind not in KINDS:raise Invalid("Invalid request category")
        with self.store.db(True) as c:
            user=self.store.one(c,"users",uid)
            if not user["enabled"]:raise Missing("Account unavailable")
            old=c.execute("SELECT id FROM privacy_cases WHERE user_id=? AND kind=? AND status='pending'",(uid,kind)).fetchone()
            if old:return {"id":old["id"],"duplicate":True}
            id=uuid.uuid4().hex
            c.execute("INSERT INTO privacy_cases VALUES(?,?,?,'pending',?,NULL)",(id,uid,kind,self.store.now()))
            self.store.audit(c,"privacy.request."+kind,id)
            return {"id":id,"duplicate":False}
    def cases(self,uid=None):
        with self.store.db() as c:
            if uid is None:
                rows=c.execute("SELECT p.*,u.email FROM privacy_cases p JOIN users u ON u.id=p.user_id ORDER BY p.created DESC,p.id")
            else:
                rows=c.execute("SELECT id,kind,status,created,reviewed FROM privacy_cases WHERE user_id=? ORDER BY created DESC,id",(uid,))
            return [dict(r) for r in rows]
    def review(self,d):
        id=string(d.get("id"),"case ID")
        decision=d.get("decision")
        if decision not in ("reviewed","declined","close_account"):raise Invalid("Invalid review decision")
        with self.store.db(True) as c:
            case=c.execute("SELECT * FROM privacy_cases WHERE id=?",(id,)).fetchone()
            if not case:raise Missing("Case not found")
            if case["status"]!="pending":raise Conflict("Case already reviewed")
            if decision=="close_account":
                if case["kind"]!="closure" or d.get("confirm") is not True:raise Invalid("Explicit closure confirmation required")
                uid=case["user_id"]
                c.execute("UPDATE users SET enabled=0 WHERE id=?",(uid,))
                c.execute("DELETE FROM customer_tokens WHERE user_id=?",(uid,))
                c.execute("UPDATE devices SET enabled=0 WHERE user_id=?",(uid,))
                c.execute("DELETE FROM subscriptions WHERE user_id=?",(uid,))
                tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "passwords" in tables:c.execute("DELETE FROM passwords WHERE user_id=?",(uid,))
                if "account_codes" in tables:c.execute("DELETE FROM account_codes WHERE email=(SELECT email FROM users WHERE id=?)",(uid,))
            c.execute("UPDATE privacy_cases SET status=?,reviewed=? WHERE id=?",(decision,self.store.now(),id))
            self.store.audit(c,"privacy.review."+decision,id)
        return {"retained_records":True,"deletion_performed":False,"gateway_updated":False}
    def export(self,uid):
        """Read only explicitly selected fields. Never include credentials or other accounts."""
        with self.store.db() as c:
            user=self.store.one(c,"users",uid)
            if not user["enabled"]:raise Missing("Account unavailable")
            result={"account":{k:user[k] for k in ("id","email","created","enabled")},"exported":self.store.now(),"scope":"local records only; credentials excluded"}
            queries={
                "subscriptions":"SELECT s.plan_id,p.name,s.expires FROM subscriptions s JOIN plans p ON p.id=s.plan_id WHERE s.user_id=?",
                "receipts":"SELECT ref,plan_id,amount_cents,currency,created FROM receipts WHERE user_id=?",
                "devices":"SELECT id,name,public_key,address,enabled,created FROM devices WHERE user_id=?",
                "privacy_cases":"SELECT id,kind,status,created,reviewed FROM privacy_cases WHERE user_id=?"
            }
            tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "sandbox_orders" in tables:queries["sandbox_orders"]="SELECT id,plan_id,amount_cents,currency,created,status,refunded FROM sandbox_orders WHERE user_id=?"
            if "usage_intervals" in tables:queries["usage"]="SELECT i.device_id,i.start,i.end,i.rx,i.tx,i.source FROM usage_intervals i JOIN devices d ON d.id=i.device_id WHERE d.user_id=?"
            if "gateway_usage" in tables:queries["gateway_usage"]="SELECT g.device_id,g.start_ns,g.end_ns,g.period_start,g.period_end,g.rx,g.tx FROM gateway_usage g JOIN devices d ON d.id=g.device_id WHERE d.user_id=?"
            if "gateway_gaps" in tables:queries["gateway_gaps"]="SELECT period_start,reason,created,acknowledged FROM gateway_gaps WHERE user_id=?"
            for label,sql in queries.items():result[label]=[dict(r) for r in c.execute(sql,(uid,))]
            return result
