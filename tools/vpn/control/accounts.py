"""Invite-only local registration and operator-assisted password recovery."""
import hashlib,hmac,secrets,re,uuid,threading

KDF_SLOTS=threading.BoundedSemaphore(2)
from .store import Invalid,Conflict,Missing,string

SCHEMA="""
CREATE TABLE IF NOT EXISTS passwords(user_id TEXT PRIMARY KEY REFERENCES users(id),salt TEXT NOT NULL,digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account_codes(digest TEXT PRIMARY KEY,email TEXT NOT NULL,purpose TEXT NOT NULL,expires INTEGER NOT NULL);
"""
def digest(code):
    if not isinstance(code,str) or len(code)!=43 or not code.isascii():raise Invalid("Invalid or expired code")
    return hashlib.sha256(code.encode()).hexdigest()
def email(value):
    value=string(value,"email",254).lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",value):raise Invalid("Invalid email")
    return value
def password(value):
    if not isinstance(value,str) or not 12<=len(value)<=128 or len(value.encode())>512:
        raise Invalid("Password must contain 12–128 characters")
    return value.encode()
def derive(raw,salt):
    with KDF_SLOTS:
        return hashlib.scrypt(raw,salt=bytes.fromhex(salt),n=2**15,r=8,p=1,dklen=32,maxmem=64*1024*1024).hex()
class Accounts:
    def __init__(self,store):
        self.store=store
        with store.db() as c:c.executescript(SCHEMA)
    def issue(self,d):
        address=email(d.get("email"));purpose=d.get("purpose")
        if purpose not in ("invite","reset"):raise Invalid("Invalid code purpose")
        code=secrets.token_urlsafe(32);expiry=self.store.now()+3600
        with self.store.db(True) as c:
            u=c.execute("SELECT * FROM users WHERE email=?",(address,)).fetchone()
            if purpose=="invite" and u:raise Conflict("Account exists; use reset")
            if purpose=="reset" and (not u or not u["enabled"]):raise Missing("Enabled account not found")
            c.execute("DELETE FROM account_codes WHERE email=? AND purpose=?",(address,purpose))
            c.execute("INSERT INTO account_codes VALUES(?,?,?,?)",(digest(code),address,purpose,expiry))
            self.store.audit(c,"account.code.issue."+purpose,u["id"] if u else "new-account")
        return {"code":code,"expires":expiry,"sent":False}
    def redeem(self,d):
        code=digest(d.get("code"));raw=password(d.get("password"));salt=secrets.token_hex(16);hashed=derive(raw,salt)
        with self.store.db(True) as c:
            row=c.execute("SELECT * FROM account_codes WHERE digest=? AND expires>?",(code,self.store.now())).fetchone()
            if not row:raise Invalid("Invalid or expired code")
            u=c.execute("SELECT * FROM users WHERE email=?",(row["email"],)).fetchone()
            if row["purpose"]=="invite":
                if u:raise Conflict("Account already exists")
                uid=uuid.uuid4().hex
                c.execute("INSERT INTO users VALUES(?,?,1,?)",(uid,row["email"],self.store.now()))
            else:
                if not u or not u["enabled"]:raise Invalid("Invalid or expired code")
                uid=u["id"]
            c.execute("INSERT INTO passwords VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET salt=excluded.salt,digest=excluded.digest",(uid,salt,hashed))
            c.execute("DELETE FROM account_codes WHERE email=?",(row["email"],))
            c.execute("DELETE FROM customer_tokens WHERE user_id=?",(uid,))
            self.store.audit(c,"account.code.redeem",uid)
        return {"ok":True}
    def login(self,d):
        address=email(d.get("email"));raw=password(d.get("password"))
        with self.store.db() as c:
            row=c.execute("SELECT p.*,u.enabled FROM passwords p JOIN users u ON u.id=p.user_id WHERE u.email=?",(address,)).fetchone()
        salt=row["salt"] if row else "00"*16
        actual=derive(raw,salt)
        expected=row["digest"] if row else "00"*32
        if not hmac.compare_digest(actual,expected) or not row or not row["enabled"]:raise Invalid("Invalid credentials")
        # Recheck password and enabled state inside the token-writing transaction.
        value=secrets.token_urlsafe(32);expires=self.store.now()+86400
        with self.store.db(True) as c:
            current=c.execute("SELECT p.*,u.enabled FROM passwords p JOIN users u ON u.id=p.user_id WHERE p.user_id=?",(row["user_id"],)).fetchone()
            if not current or not current["enabled"] or current["digest"]!=expected:raise Invalid("Invalid credentials")
            c.execute("INSERT INTO customer_tokens VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET digest=excluded.digest,expires=excluded.expires",(row["user_id"],digest(value),expires))
            self.store.audit(c,"account.password.login",row["user_id"])
        return {"token":value,"expires":expires}
