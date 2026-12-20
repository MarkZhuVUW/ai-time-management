"""Daily read-only Flex synchronization. Credentials stay on the private host."""
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import date,datetime,timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlencode
from urllib.request import Request,build_opener,HTTPRedirectHandler
from .history_import import atomic_json,PrivateHistory,parse_flex
from .risk import Rejected
from .eventlog import event

BASE="https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService/"
# One completed archive batch per minute; no parallel requests per account.
# IBKR caps Flex at 10 requests/min per token, including report generation.
RANKING_BATCH_INTERVAL=60
RECENT_RETRY_INTERVAL=3600

def expected_report_date(now):
    local=datetime.fromtimestamp(now,ZoneInfo("America/New_York"))
    day=local.date() if local.hour>=18 else local.date()-timedelta(days=1)
    while day.weekday()>=5:day-=timedelta(days=1)
    return day.isoformat()

def recent_retry_delay(data,now):
    target=expected_report_date(now)
    latest=data.get("confirmed_through") or ""
    ranking_latest=max((r["date"] for r in data.get("ranking_days",[]) if r.get("rows")),default="")
    if latest<target or ranking_latest>latest or any(d>=target for d in ranking_repair_missing(data)):
        return RECENT_RETRY_INTERVAL
    # A successful afternoon check only confirms yesterday's report. Do not
    # sleep through the next New York statement window. Retain the normal
    # retry cadence for unavailable reports and the separate rate-limit fence.
    local=datetime.fromtimestamp(now,ZoneInfo("America/New_York"))
    if local.weekday()<5 and local.hour<18 and latest<local.date().isoformat():
        window=local.replace(hour=18,minute=0,second=0,microsecond=0)
        return min(21600,max(RANKING_BATCH_INTERVAL,window.timestamp()-now))
    return 21600

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def download(action,token,query,**override):
    # Fixed HTTPS endpoint, no redirect or token in any application log.
    url=BASE+action+"?"+urlencode({"t":token,"q":query,"v":"3",**override})
    with build_opener(NoRedirect()).open(Request(url,headers={"User-Agent":"RadTrader/1.0"}),timeout=20) as response:
        body=response.read(4_000_001)
    if len(body)>4_000_000: raise FlexFailure("flex_report_too_large")
    return body.decode("utf-8")

class FlexFailure(Rejected):
    def __init__(self,code):
        self.code=code
        super().__init__("Flex 服务未返回有效报告，请检查授权和报表设置")

def parse_response(xml):
    if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper(): raise FlexFailure("invalid_xml")
    try:return ET.fromstring(xml)
    except ET.ParseError:raise FlexFailure("invalid_xml") from None

def error_code(root):
    code=root.findtext("ErrorCode") or ""
    return "flex_"+code if re.fullmatch(r"[0-9]{4}",code) else "flex_invalid_response"

def retrieve(token,query,fetch=download,sleep=time.sleep,period=None,fd=None,td=None):
    # Always use the saved query template; optionally override its date range.
    if period is not None and (type(period) is not int or not 1<=period<=365):raise ValueError("Invalid Flex period")
    args={"p":period} if period is not None else {}
    if fd is not None or td is not None:
        if period is not None or not all(isinstance(v,str) and re.fullmatch(r"[0-9]{8}",v) for v in (fd,td)) or fd>td:
            raise ValueError("Invalid Flex date range")
        args={"fd":fd,"td":td}
    root=parse_response(fetch("SendRequest",token,query,**args))
    ref=root.findtext("ReferenceCode") or ""
    if root.findtext("Status")!="Success" or not re.fullmatch(r"[0-9]{1,40}",ref):
        raise FlexFailure(error_code(root))
    for attempt in range(6):
        if attempt:sleep(5)
        xml=fetch("GetStatement",token,ref)
        root=parse_response(xml)
        if root.tag=="FlexQueryResponse":return xml
        code=error_code(root)
        if code not in {"flex_1019","flex_1009"}:raise FlexFailure(code)
    raise FlexFailure("flex_report_pending")

def nav_gap_window(data,cursor=None):
    """Find a bounded suspect weekday gap with a verified opening anchor.
    A weekday may be a holiday: absence remains unknown, never zero.
    """
    days=[date.fromisoformat(p["date"]) for p in data.get("portfolio",[])]
    for left,right in zip(days,days[1:]):
        candidate=left+timedelta(days=1)
        while candidate<right and candidate.weekday()>=5:candidate+=timedelta(days=1)
        if candidate<right and (cursor is None or candidate.isoformat()>cursor):
            return left,min(right,left+timedelta(days=29))
    return None

def ranking_missing(data,period=None):
    """Only compare verified NAV observation dates with verified MTM intervals."""
    ranges=[]
    ordered=sorted(data.get("ranking_days",[]),key=lambda r:r.get("start",r["date"]))
    ordered.sort(key=lambda r:r["date"],reverse=True)
    for report in ordered:
        if not report.get("rows"):continue
        first=report.get("start",report["date"])
        if period and not (first.startswith(period) and report["date"].startswith(period)):continue
        if ranges and report["date"]>=ranges[-1][0]:continue
        ranges.append((first,report["date"]))
    points=data.get("portfolio",[])
    expected=points if data.get("inception") else points[1:]
    opened=data.get("account_opened")
    return [p["date"] for p in expected if (not opened or p["date"]>=opened)
            and (not period or p["date"].startswith(period)) and not any(a<=p["date"]<=b for a,b in ranges)]

def ranking_repair_missing(data):
    # A month/year view cannot split a broker aggregate crossing its boundary.
    # Repair those current-period holes even when "all history" is covered.
    last=data.get("confirmed_through")
    dates=set(ranking_missing(data))
    if last:
        for period in (last[:4],last[:7]):dates.update(ranking_missing(data,period))
    return sorted(dates)

def ranking_window(data,cursor=None):
    missing=ranking_repair_missing(data)
    if not missing:return None
    last=date.fromisoformat(data["confirmed_through"])
    cutoff=date(last.year-4,1,1)
    if data.get("account_opened"):cutoff=max(cutoff,date.fromisoformat(data["account_opened"]))
    candidates=[date.fromisoformat(d) for d in missing if d>=cutoff.isoformat() and (cursor is None or d<=cursor)]
    if not candidates:return None
    end=candidates[-1]
    start=max(cutoff,end-timedelta(days=29))
    # Current period repairs must request an interval contained in that period.
    if end.strftime("%Y-%m")==last.strftime("%Y-%m"):start=max(start,end.replace(day=1))
    elif end.year==last.year:start=max(start,date(end.year,1,1))
    return start,end

class FlexSync:
    def __init__(self,path,store,fetch=retrieve,clock=time.time):
        self.path=Path(path)
        self.store,self.fetch,self.clock=store,fetch,clock
        self.lock=threading.RLock()
        self.generation=0
        self.running=False
        self.repair_cursor=0
        self.config=self.read_config()
        # Re-attempt saved authorizations once after the NAV parser upgrade.
        # Do not ask users to re-enter a valid token or reset repeated failures.
        if self.config and self.config.get("schema",0)<11:
            # Reconcile opening cash flow while preserving archive progress and rate-limit fences.
            limited=self.config.get("error_code")=="flex_1018" or self.config.get("ranking_error")=="flex_1018"
            upgrade={**self.config,"schema":11}
            if not limited:
                upgrade.update(status="configured",error_code=None,next_due=0)
            else:
                upgrade["next_due"]=max(self.config["next_due"],self.config.get("ranking_next_due") or 0)
            self.save(upgrade)
        if self.config and self.config.get("freshness_schema",0)<1:
            cfg={**self.config,"freshness_schema":1,"gap_next_due":0}
            if cfg.get("status")=="ready" and cfg.get("error_code")!="flex_1018" and cfg.get("ranking_error")!="flex_1018":
                cfg["next_due"]=min(cfg["next_due"],self.clock()+60)
                cfg["ranking_next_due"]=min(cfg.get("ranking_next_due",0),self.clock()+60)
            self.save(cfg)
    def read_config(self):
        if not self.path.exists():return {}
        try:
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:raise ValueError()
            data=json.loads(self.path.read_text())
            self.validate(data.get("account"),data.get("token"),data.get("query"))
            if not isinstance(data.get("next_due"),(int,float)):raise ValueError()
            return data
        except (OSError,ValueError,TypeError,AttributeError):
            event("flex_sync",outcome="invalid_config")
            return {}
    @staticmethod
    def validate(account,token,query):
        if not isinstance(account,str) or not re.fullmatch(r"(?:U|DU)[0-9]+",account):raise Rejected("账户未连接")
        if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}",token):raise Rejected("Flex Token 格式无效")
        if not isinstance(query,str) or not re.fullmatch(r"[0-9]{1,30}",query):raise Rejected("Flex Query ID 格式无效")
    def save(self,data):
        atomic_json(self.path,data)
        self.config=data
    def configure(self,account,token,query):
        self.validate(account,token,query)
        with self.lock:
            self.save({"account":account,"token":token,"query":query,"next_due":0,"status":"configured","schema":11,"freshness_schema":1,
                       "trades_status":"pending","trades_cursor":None,"trades_next_due":0,"trades_error":None})
            self.generation+=1
        event("flex_sync",outcome="configured")
    def disable(self,account):
        with self.lock:
            if self.config.get("account")!=account: return
            self.path.unlink(missing_ok=True)
            self.config={}
            self.generation+=1
        event("flex_sync",outcome="disabled")
    def status(self,account):
        with self.lock:
            if not account or self.config.get("account")!=account:return {"status":"not_configured"}
            status=self.config.get("status","configured")
            if status=="syncing" and not self.running:status="configured"
            return {"status":"syncing" if self.running and status!="ready" else status,"query_id":self.config["query"],
                    "last_success":self.config.get("last_success"),"error_code":self.config.get("error_code"),
                    "ranking_status":self.config.get("ranking_status","pending"),
                    "ranking_missing_dates":self.config.get("ranking_missing_dates"),
                    "ranking_error":self.config.get("ranking_error"),
                    "trades_status":self.config.get("trades_status","pending"),
                    "trades_cursor":self.config.get("trades_cursor"),
                    "trades_error":self.config.get("trades_error")}
    def retry(self,account):
        with self.lock:
            if self.config.get("account")!=account:raise Rejected("请先启用自动同步")
            if self.running:return
            if self.clock()-self.config.get("last_attempt",-1000)<60:
                raise Rejected("请至少间隔一分钟再同步")
            self.save({**self.config,"next_due":0,"status":"configured","error_code":None,"ranking_next_due":0,"ranking_cursor":None,"ranking_status":"pending","ranking_error":None,
                       "trades_next_due":0,"trades_status":"pending" if self.config.get("trades_status")=="section_missing" else self.config.get("trades_status","pending"),"trades_error":None})

    def recent_report(self,cfg):
        # The original daily query works, but a long XML statement may exceed
        # the small host's memory budget. Never request unbounded reports.
        for period in (30,7,1):
            try:return self.fetch(cfg["token"],cfg["query"],period=period)
            except FlexFailure as exc:
                if exc.code!="flex_report_too_large" or period==1:raise
                event("flex_sync",outcome="smaller_report",code=exc.code)
                time.sleep(10)

    def anchored_report(self,cfg,gen,anchor,end):
        # Include an already verified date so cumulative deposits can be
        # reconciled. Shrink oversized windows without losing the anchor.
        for span in (29,6,1):
            with self.lock:
                if gen!=self.generation:return None
            finish=min(end,anchor+timedelta(days=span))
            if finish<=anchor:raise FlexFailure("flex_no_progress")
            try:
                return self.fetch(cfg["token"],cfg["query"],fd=anchor.strftime("%Y%m%d"),td=finish.strftime("%Y%m%d"))
            except FlexFailure as exc:
                if exc.code!="flex_report_too_large" or span==1:raise
                time.sleep(10)

    def backfill(self,cfg,gen,data,max_batches=64):
        # Only real broker report points, in overlapping bounded date windows.
        # A successful latest sync remains usable if old history is unavailable.
        if data.get("inception") or not data.get("portfolio"):return
        last=date.fromisoformat(data["confirmed_through"])
        retention=date(last.year-4,1,1)
        cutoff=max(retention,date.fromisoformat(data["account_opened"])) if data.get("account_opened") else retention
        # Resume from the oldest stored observation, up to the archive boundary.
        for _ in range(max_batches):
            first=date.fromisoformat(data["portfolio"][0]["date"])
            if data.get("inception"):return
            if first<=cutoff:
                # First NAV date alone cannot prove opening capital was a deposit.
                if not data.get("account_opened") or date.fromisoformat(data["account_opened"])<retention:return
                opened=date.fromisoformat(data["account_opened"])
                start=max(retention,min(first,opened)-timedelta(days=7))
                end=min(last,max(first,opened)+timedelta(days=7))
                if start>end:return
                # Try the opening range, then the exact funding and opening
                # days. Every attempt uses the same account-bound validation,
                # cancellation fence and broker pacing.
                attempts=[(start,end)]
                if start<opened<=end:
                    attempts.append((opened,end))
                attempts.extend((boundary,boundary) for boundary in sorted({first,opened}) if boundary<=last)
                for start_day,end_day in dict.fromkeys(attempts):
                    with self.lock:
                        if gen!=self.generation:return
                    time.sleep(10)
                    with self.lock:
                        if gen!=self.generation:return
                    try:
                        xml=self.fetch(cfg["token"],cfg["query"],fd=start_day.strftime("%Y%m%d"),td=end_day.strftime("%Y%m%d"))
                        with self.lock:
                            if gen!=self.generation:return
                            data=self.store.write(cfg["account"],xml)
                        if data.get("inception"):break
                    except FlexFailure as exc:
                        if exc.code=="flex_1018":raise
                        event("flex_sync",outcome="opening_report_unavailable",code=exc.code)
                    except Rejected:
                        event("flex_sync",outcome="opening_report_unverified")
                event("flex_sync",outcome="opening_verified" if data.get("inception") else "opening_unverified")
                return
            with self.lock:
                if gen!=self.generation:return
            time.sleep(10)
            with self.lock:
                if gen!=self.generation:return
            start=max(cutoff,first-timedelta(days=29))
            try:
                xml=self.fetch(cfg["token"],cfg["query"],fd=start.strftime("%Y%m%d"),td=first.strftime("%Y%m%d"))
            except FlexFailure as exc:
                if exc.code!="flex_report_too_large":raise
                time.sleep(10)
                with self.lock:
                    if gen!=self.generation:return
                start=max(cutoff,first-timedelta(days=6))
                xml=self.fetch(cfg["token"],cfg["query"],fd=start.strftime("%Y%m%d"),td=first.strftime("%Y%m%d"))
            with self.lock:
                if gen!=self.generation:return
                updated=self.store.write(cfg["account"],xml)
            if updated.get("inception") or updated["portfolio"][0]["date"]>=first.isoformat():return
            data=updated

    def run_once(self):
        with self.lock:
            if self.running or not self.config or self.clock()<self.config["next_due"]:return False
            cfg=self.config.copy()
            gen=self.generation
            # Persist attempt fence before making network requests.
            cfg["last_attempt"]=self.clock()
            self.save({**cfg,"next_due":self.clock()+21600,"status":"syncing"})
            self.running=True
        try:
            if isinstance(self.store,PrivateHistory) and cfg.get("archive_replay_schema",0)<11:
                with self.lock:
                    if gen!=self.generation:return False
                    self.store.replay_archive(cfg["account"])
                    cfg["archive_replay_schema"]=11
                    self.save({**self.config,"archive_replay_schema":11})
            # A long offline interval may exceed the latest Flex window.
            # Advance the persisted ledger in overlapping forward batches.
            old=self.store.read(cfg["account"]) if isinstance(self.store,PrivateHistory) else {}
            target=date.fromisoformat(expected_report_date(self.clock()))
            anchor=date.fromisoformat(old["confirmed_through"]) if old.get("confirmed_through") else None
            catching_up=anchor is not None and (target-anchor).days>7
            xml=self.anchored_report(cfg,gen,anchor,target) if catching_up else self.recent_report(cfg)
            if xml is None:return False
            if anchor is not None and not catching_up and target>anchor:
                incoming=parse_flex(xml,cfg["account"])
                known={p["date"] for p in old["portfolio"]}
                if not any(p["date"] in known for p in incoming["portfolio"]):
                    time.sleep(10)
                    xml=self.anchored_report(cfg,gen,anchor,target)
                    if xml is None:return False
                    catching_up=True
            with self.lock:
                if gen!=self.generation:return False
                data=self.store.write(cfg["account"],xml)
                now=self.clock()
                changes={"next_due":now+recent_retry_delay(data,now),"last_success":now,"status":"ready","error_code":None}
                if catching_up and data["confirmed_through"]<target.isoformat():
                    changes["next_due"]=now+(RANKING_BATCH_INTERVAL if data["confirmed_through"]>anchor.isoformat() else RECENT_RETRY_INTERVAL)
                    changes["status"]="configured"
                # New missing recent dates must not wait behind an old archive cursor.
                missing=ranking_repair_missing(data)
                recent=(date.fromisoformat(expected_report_date(now))-timedelta(days=7)).isoformat()
                if any(d>=recent for d in missing) and cfg.get("ranking_error")!="flex_1018":
                    changes.update(ranking_cursor=None,ranking_next_due=min(cfg.get("ranking_next_due",0),now+RANKING_BATCH_INTERVAL),ranking_status="pending")
                self.save({**self.config,**changes})
            event("flex_sync",outcome="ready")
            if catching_up and data["confirmed_through"]<target.isoformat():return True
            try:self.backfill(cfg,gen,data,max_batches=1)
            except Exception as exc:
                code=exc.code if isinstance(exc,FlexFailure) else "report_validation" if isinstance(exc,Rejected) else "network_or_storage"
                event("flex_sync",outcome="history_partial",code=code)
                if code=="flex_1018":
                    with self.lock:
                        if gen==self.generation:self.save({**self.config,"next_due":self.clock()+900,"ranking_next_due":self.clock()+900,"ranking_status":"rate_limited","ranking_error":code})
            return True
        except Exception as exc:
            code=exc.code if isinstance(exc,FlexFailure) else "report_validation" if isinstance(exc,Rejected) else "network_or_storage"
            with self.lock:
                if gen==self.generation:
                    self.save({**self.config,"next_due":self.clock()+(900 if code=="flex_1018" else 21600),"status":"failed","error_code":code})
            event("flex_sync",outcome="failed",code=code,error_type=type(exc).__name__)
            return False
        finally:
            with self.lock:self.running=False
    def run_gap_once(self):
        # Independently revisit holes inside the ledger even after inception
        # is verified. Scan at most one window per worker tick.
        with self.lock:
            if self.running or not self.config or self.config.get("status")!="ready" or self.clock()<self.config.get("gap_next_due",0):return False
            cfg=self.config.copy();gen=self.generation
            if cfg.get("ranking_error")=="flex_1018" and self.clock()<cfg.get("ranking_next_due",0):return False
            data=self.store.read(cfg["account"])
            window=nav_gap_window(data,cfg.get("gap_cursor"))
            if window is None:
                self.save({**cfg,"gap_cursor":None,"gap_next_due":self.clock()+604800})
                return False
            start,end=window
            self.running=True
            self.save({**cfg,"gap_next_due":self.clock()+RANKING_BATCH_INTERVAL})
        try:
            xml=self.anchored_report(cfg,gen,start,end)
            if xml is None:return False
            with self.lock:
                if gen!=self.generation:return False
                updated=self.store.write(cfg["account"],xml)
                # Advance only past the requested gap's first candidate;
                # the next weekly scan retries holidays/unsupplied dates.
                candidate=start+timedelta(days=1)
                while candidate.weekday()>=5:candidate+=timedelta(days=1)
                self.save({**self.config,"gap_cursor":candidate.isoformat(),"gap_next_due":self.clock()+RANKING_BATCH_INTERVAL})
            event("flex_sync",outcome="nav_gap_checked",position_count=len(updated["portfolio"]))
            return True
        except Exception as exc:
            code=exc.code if isinstance(exc,FlexFailure) else "report_validation" if isinstance(exc,Rejected) else "network_or_storage"
            with self.lock:
                if gen==self.generation:
                    now=self.clock()
                    changes={"gap_next_due":now+(900 if code=="flex_1018" else 3600)}
                    if code=="flex_1018":
                        changes.update(next_due=max(self.config["next_due"],now+900),ranking_next_due=max(self.config.get("ranking_next_due",0),now+900),ranking_error=code)
                    self.save({**self.config,**changes})
            event("flex_sync",outcome="nav_gap_retry",code=code)
            return False
        finally:
            with self.lock:self.running=False

    def run_ranking_once(self):
        # Ranking is an independent, resumable archive scan, even if NAV
        # inception was already verified. One bounded request per invocation.
        with self.lock:
            if self.running or not self.config or self.config.get("status")!="ready" or self.clock()<self.config.get("ranking_next_due",0):return False
            cfg=self.config.copy();gen=self.generation
            data=self.store.read(cfg["account"])
            if not data.get("portfolio") or not data.get("confirmed_through"):return False
            missing=ranking_repair_missing(data)
            window=ranking_window(data,cfg.get("ranking_cursor"))
            if window is None:
                complete=not missing and data.get("inception") is True
                self.save({**cfg,"ranking_status":"complete" if complete else "partial","ranking_missing_dates":len(missing),"ranking_cursor":None,"ranking_next_due":self.clock()+(86400 if complete else 604800),"ranking_error":None})
                return False
            start,end=window
            self.running=True
            self.save({**cfg,"ranking_status":"backfilling","ranking_missing_dates":len(missing),"ranking_next_due":self.clock()+RANKING_BATCH_INTERVAL,"ranking_error":None})
        try:
            # Use the existing bounded Flex request and account-bound merge.
            # A successful empty section remains missing, not a fabricated zero.
            try:
                xml=self.fetch(cfg["token"],cfg["query"],fd=start.strftime("%Y%m%d"),td=end.strftime("%Y%m%d"))
            except FlexFailure as exc:
                if exc.code!="flex_report_too_large" or (end-start).days<7:raise
                time.sleep(10)
                with self.lock:
                    if gen!=self.generation:return False
                start=max(start,end-timedelta(days=6))
                xml=self.fetch(cfg["token"],cfg["query"],fd=start.strftime("%Y%m%d"),td=end.strftime("%Y%m%d"))
            with self.lock:
                if gen!=self.generation:return False
                updated=self.store.write(cfg["account"],xml)
                self.save({**self.config,"ranking_cursor":(start-timedelta(days=1)).isoformat(),"ranking_missing_dates":len(ranking_repair_missing(updated)),"ranking_next_due":self.clock()+RANKING_BATCH_INTERVAL})
            event("flex_sync",outcome="ranking_backfill_batch",position_count=len(updated.get("ranking_days",[])))
            return True
        except Exception as exc:
            code=exc.code if isinstance(exc,FlexFailure) else "report_validation" if isinstance(exc,Rejected) else "network_or_storage"
            with self.lock:
                if gen==self.generation:
                    # Keep the same cursor on failure; no lost range.
                    now=self.clock()
                    changes={"ranking_status":"rate_limited" if code=="flex_1018" else "retry_pending","ranking_error":code,"ranking_next_due":now+(900 if code=="flex_1018" else 3600)}
                    if code=="flex_1018":changes["next_due"]=max(self.config["next_due"],now+900)
                    self.save({**self.config,**changes})
            event("flex_sync",outcome="ranking_backfill_retry",code=code)
            return False
        finally:
            with self.lock:self.running=False

    def run_inception_once(self):
        with self.lock:
            if self.running or not self.config or self.config.get("status")!="ready" or self.clock()<self.config.get("inception_next_due",0):return False
            cfg=self.config.copy();gen=self.generation
            if cfg.get("ranking_error")=="flex_1018" and self.clock()<cfg.get("ranking_next_due",0):return False
            data=self.store.read(cfg["account"])
            if not data.get("portfolio") or not data.get("confirmed_through") or data.get("inception"):return False
            self.running=True
            self.save({**cfg,"inception_next_due":self.clock()+RANKING_BATCH_INTERVAL})
        try:
            self.backfill(cfg,gen,data,max_batches=1)
            with self.lock:
                if gen!=self.generation:return False
                updated=self.store.read(cfg["account"])
                progress=bool(updated.get("inception") or (updated.get("portfolio") and updated["portfolio"][0]["date"]<data["portfolio"][0]["date"]))
                self.save({**self.config,"inception_next_due":self.clock()+(RANKING_BATCH_INTERVAL if progress else RECENT_RETRY_INTERVAL)})
            return True
        except Exception as exc:
            code=exc.code if isinstance(exc,FlexFailure) else "report_validation" if isinstance(exc,Rejected) else "network_or_storage"
            with self.lock:
                if gen==self.generation:
                    now=self.clock();changes={"inception_next_due":now+(900 if code=="flex_1018" else RECENT_RETRY_INTERVAL)}
                    if code=="flex_1018":
                        changes.update(next_due=max(self.config["next_due"],now+900),ranking_next_due=max(self.config.get("ranking_next_due",0),now+900),ranking_error=code)
                    self.save({**self.config,**changes})
            event("flex_sync",outcome="history_partial",code=code)
            return False
        finally:
            with self.lock:self.running=False

    def run_trades_once(self):
        # Entire trade history: scan bounded windows backwards from the
        # latest confirmed statement to account opening (or the Flex
        # retention boundary), one request per tick, resumable by cursor.
        # Works identically for live (U) and paper (DU) accounts; each has
        # its own Flex token/query and isolated storage.
        with self.lock:
            if self.running or not self.config or self.config.get("status")!="ready" or self.clock()<self.config.get("trades_next_due",0):return False
            if self.config.get("trades_status") in ("complete","section_missing"):return False
            cfg=self.config.copy();gen=self.generation
            if cfg.get("ranking_error")=="flex_1018" and self.clock()<cfg.get("ranking_next_due",0):return False
            data=self.store.read(cfg["account"])
            if not data.get("portfolio") or not data.get("confirmed_through"):return False
            last=date.fromisoformat(data["confirmed_through"])
            retention=date(last.year-4,1,1)
            target=max(retention,date.fromisoformat(data["account_opened"])) if data.get("account_opened") else retention
            cursor=date.fromisoformat(cfg["trades_cursor"]) if cfg.get("trades_cursor") else last
            if cursor<target:
                self.save({**cfg,"trades_status":"complete","trades_next_due":self.clock()+86400,"trades_error":None})
                return False
            start=max(target,cursor-timedelta(days=29))
            self.running=True
            self.save({**cfg,"trades_status":"backfilling","trades_next_due":self.clock()+RANKING_BATCH_INTERVAL,"trades_error":None})
        try:
            try:
                xml=self.fetch(cfg["token"],cfg["query"],fd=start.strftime("%Y%m%d"),td=cursor.strftime("%Y%m%d"))
            except FlexFailure as exc:
                if exc.code!="flex_report_too_large" or (cursor-start).days<7:raise
                time.sleep(10)
                with self.lock:
                    if gen!=self.generation:return False
                start=max(start,cursor-timedelta(days=6))
                xml=self.fetch(cfg["token"],cfg["query"],fd=start.strftime("%Y%m%d"),td=cursor.strftime("%Y%m%d"))
            with self.lock:
                if gen!=self.generation:return False
                updated=self.store.write(cfg["account"],xml)
                # The returned statement range may shift around holidays;
                # section presence is proven by any trades window in this
                # report, not by exact containment of the requested range.
                covered=bool(parse_flex(xml,cfg["account"]).get("trades_windows"))
                if not covered:
                    # Query template lacks the Trades section (or it is
                    # invalid): stop hammering IBKR and surface it so the
                    # owner adds the section to this account's query.
                    self.save({**self.config,"trades_status":"section_missing","trades_next_due":self.clock()+86400,"trades_error":"trades_section_missing"})
                    event("flex_sync",outcome="trades_section_missing")
                    return True
                nxt=start-timedelta(days=1)
                done=nxt<target
                self.save({**self.config,"trades_cursor":nxt.isoformat(),
                           "trades_status":"complete" if done else "backfilling",
                           "trades_next_due":self.clock()+(86400 if done else RANKING_BATCH_INTERVAL),
                           "trades_error":None})
                event("flex_sync",outcome="trades_backfill_batch",position_count=len(updated.get("trades",[])))
            return True
        except Exception as exc:
            code=exc.code if isinstance(exc,FlexFailure) else "report_validation" if isinstance(exc,Rejected) else "network_or_storage"
            with self.lock:
                if gen==self.generation:
                    now=self.clock()
                    changes={"trades_status":"rate_limited" if code=="flex_1018" else "retry_pending","trades_error":code,"trades_next_due":now+(900 if code=="flex_1018" else 3600)}
                    if code=="flex_1018":changes["next_due"]=max(self.config["next_due"],now+900)
                    self.save({**self.config,**changes})
            event("flex_sync",outcome="trades_backfill_retry",code=code)
            return False
        finally:
            with self.lock:self.running=False

    def run_work_once(self):
        # Latest reports always win; one bounded repair job per tick prevents
        # a multi-year opening scan or NAV hole from starving the MTM queue.
        before=self.config
        if self.run_once() or self.config is not before:return
        jobs=(self.run_trades_once,self.run_ranking_once,self.run_gap_once,self.run_inception_once)
        for offset in range(len(jobs)):
            index=(self.repair_cursor+offset)%len(jobs)
            before=self.config
            # A failed network attempt also persists its retry fence. Yield
            # rather than issuing another request immediately after that failure.
            if jobs[index]() or self.config is not before:
                self.repair_cursor=(index+1)%len(jobs)
                return

    def worker(self,stop,interval=60):
        while not stop.is_set():
            try:
                self.run_work_once()
            except Exception as exc:event("flex_sync",outcome="worker_error",error_type=type(exc).__name__)
            if stop.wait(interval):break
    def start(self,interval=60):
        stop=threading.Event()
        threading.Thread(target=self.worker,args=(stop,interval),daemon=True,name="flex-sync").start()
        return stop
