"""Account-bound, short-lived observations bridging the Flex statement delay."""
import hashlib
import json
import re
import threading
import time
from datetime import datetime,timedelta,date
from pathlib import Path
from zoneinfo import ZoneInfo
from .account_identity import valid_account_id
from .risk import Rejected,number
from .eventlog import event

NY=ZoneInfo("America/New_York")
RETENTION_DAYS=30
SAVE_INTERVAL=30
MAX_ROWS=40

def covered(day, reports):
    return any(r.get("start",r["date"])<=day<=r["date"] for r in reports if r.get("rows"))

def rows_for_day(holdings,day,now):
    rows={};stamps=[]
    for holding in holdings:
        try:
            if holding.get("daily_pnl_date")!=day:continue
            stamp=float(holding["daily_pnl_timestamp"])
            if not 0<=now-stamp<=60:continue
            conid,symbol=str(holding["conid"]),holding["symbol"]
            if not re.fullmatch(r"[1-9][0-9]{0,15}",conid) or not isinstance(symbol,str) or not 0<len(symbol)<=80 or conid in rows:continue
            rows[conid]={"conid":conid,"symbol":symbol,"amount":str(number(holding["daily_pnl_nzd"]))}
            stamps.append(stamp)
        except (Rejected,KeyError,ValueError,TypeError,OverflowError):continue
    return list(rows.values()),min(stamps) if stamps else None

class LivePnlStore:
    def __init__(self,root,write,clock=time.time):
        self.root=Path(root)
        self.write,self.clock=write,clock
        self.lock=threading.RLock()
        self.next_save={}

    def path(self,account):
        if not valid_account_id(account):raise Rejected("账户未就绪")
        return self.root/(hashlib.sha256(account.encode()).hexdigest()+".json")

    def _read(self,path,now):
        if not path.exists():return [],False
        try:
            if (self.root.is_symlink() or self.root.stat().st_mode&0o077 or path.is_symlink()
                    or path.stat().st_mode&0o077 or path.stat().st_size>512_000):raise ValueError()
            records=json.loads(path.read_text())
            if not isinstance(records,list) or len(records)>RETENTION_DAYS+1:raise ValueError()
            today=datetime.fromtimestamp(now,NY).date()
            cutoff=today-timedelta(days=RETENTION_DAYS-1)
            result={}
            for r in records:
                d=date.fromisoformat(r["date"])
                stamp=float(r["as_of"])
                missing=int(r["missing"])
                if (not cutoff<=d<=today or datetime.fromtimestamp(stamp,NY).date()!=d
                        or not 0<stamp<=now or not 0<=missing or not 0<len(r["rows"])<=MAX_ROWS):continue
                rows={}
                for item in r["rows"]:
                    conid,symbol=item["conid"],item["symbol"]
                    if not re.fullmatch(r"[1-9][0-9]{0,15}",conid) or not isinstance(symbol,str) or not 0<len(symbol)<=80 or conid in rows:raise ValueError()
                    rows[conid]={"conid":conid,"symbol":symbol,"amount":str(number(item["amount"]))}
                result[d.isoformat()]={"date":d.isoformat(),"as_of":stamp,"missing":missing,"rows":list(rows.values())}
            return [result[d] for d in sorted(result)],len(result)!=len(records)
        except (OSError,ValueError,Rejected,KeyError,TypeError,OverflowError):
            event("flex_sync",outcome="live_pnl_cache_invalid")
            return [],False

    def record(self,account,snapshot):
        if snapshot.get("authenticated") is not True:return
        now=self.clock()
        path=self.path(account)
        with self.lock:
            if now<self.next_save.get(account,0):return
            self.next_save[account]=now+SAVE_INTERVAL
            day=datetime.fromtimestamp(now,NY).date().isoformat()
            holdings=snapshot.get("holdings",[])
            rows,as_of=rows_for_day(holdings,day,now)
            if not rows or len(rows)>MAX_ROWS:return
            records={r["date"]:r for r in self._read(path,now)[0]}
            # Store one coherent observation per date, not an append-only log.
            # It only describes positions open at the time of observation.
            existing=records.get(day)
            if existing and existing["as_of"]>=as_of:return
            records[day]={"date":day,"as_of":as_of,"missing":len(holdings)-len(rows),"rows":rows}
            self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
            if self.root.is_symlink() or self.root.stat().st_mode&0o077 or path.is_symlink():raise Rejected("临时盈亏缓存权限无效")
            self.write(path,[records[d] for d in sorted(records)])

    def pending(self,account,reports):
        path=self.path(account)
        with self.lock:
            records,pruned=self._read(path,self.clock())
            remaining=[r for r in records if not covered(r["date"],reports)]
            if pruned or len(remaining)!=len(records):
                try:
                    if remaining:self.write(path,remaining)
                    else:path.unlink(missing_ok=True)
                except OSError:event("flex_sync",outcome="live_pnl_cache_prune_failed")
            return remaining
