"""Private, account-bound Flex imports and compressed source archive; no broker writes."""
import gzip
import hashlib
import json
import os
import re
import tempfile
import threading
import xml.etree.ElementTree as ET
from datetime import date,timedelta
from pathlib import Path
from .account_identity import valid_account_id
from .risk import Rejected, number, positive
from .history import load
from .eventlog import event
from .live_pnl import LivePnlStore
from .trade_history import ArchiveTradeHistory

def day(value):
    if not isinstance(value,str): raise Rejected("报表缺少日期")
    try:
        if re.fullmatch(r"[0-9]{8}",value[:8]):
            return date.fromisoformat(value[:4]+"-"+value[4:6]+"-"+value[6:8]).isoformat()
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        raise Rejected("报表日期格式无效") from None

def parse_flex(xml, account):
    if not isinstance(xml,str) or not 0<len(xml.encode())<=4_000_000 or "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise Rejected("IBKR Flex 报表无效或超过4MB")
    try:
        root=ET.fromstring(xml)
        statements=root.findall("./FlexStatements/FlexStatement")
        if root.tag!="FlexQueryResponse" or not 1<=len(statements)<=366:
            raise Rejected("IBKR Activity Flex 报表结构无效")
        result={}
        for st in sorted(statements,key=lambda s:day(s.get("fromDate"))):
            # IBKR's date-range override returns one statement per trading day.
            # Parse each independently and require overlapping reconciled dates.
            current=parse_statement(st,account)
            previous={row["date"]:number(row["value"]) for row in result.get("portfolio",[])}
            if any(row["date"] in previous and abs(number(row["value"])-previous[row["date"]])>number("0.05") for row in current["portfolio"]):
                raise Rejected("逐日报表重叠净值不一致")
            result=merge_history(result,current)
        # Preserve genuine zero NAV boundary observations from broker reports.
        # Dropping them can break overlap reconciliation with opening statements.
        if len(result["portfolio"])<2:raise Rejected("有效 NAV 数据点不足")
        return result
    except (ET.ParseError,TypeError,KeyError,AttributeError):
        raise Rejected("无法解析 Flex XML，请核对导出字段") from None

def parse_ranking(st,account,first,last):
    """Contract-level MTM totals for the statement period in base currency. Optional data
    must never break the already verified NAV import or invent zero P&L."""
    section=st.find("MTMPerformanceSummaryInBase")
    if section is None:
        event("flex_sync",outcome="ranking_section_missing")
        return []
    if first>last:return []
    rows={}
    try:
        for item in section:
            if item.tag!="MTMPerformanceSummaryUnderlying":continue
            asset=item.get("assetCategory")
            if asset=="CASH":
                # Cash MTM is the broker's realized/marked currency P&L in
                # base NZD, not the amount exchanged. The cash row can have
                # no contract ID; use a separate namespaced currency key.
                symbol=item.get("symbol") or item.get("currency")
                if item.get("accountId")!=account:raise Rejected("Invalid FX account")
                if not isinstance(symbol,str) or not re.fullmatch(r"[A-Z]{3}(?:[./][A-Z]{3})?",symbol):continue
                conid="fx:"+symbol
                if conid in rows:raise Rejected("Duplicate FX row")
                if item.get("reportDate") and day(item.get("reportDate"))!=last:raise Rejected("Invalid FX report date")
                rows[conid]={"conid":conid,"symbol":"FX cash MTM "+symbol,"amount":str(number(item.get("total")))}
                continue
            if asset!="STK":continue
            conid,symbol=item.get("conid"),item.get("symbol")
            if item.get("accountId")!=account or not conid or not re.fullmatch(r"[1-9][0-9]{0,15}",conid) or not symbol or len(symbol)>80 or conid in rows:
                raise Rejected("个股盈亏字段不完整或重复")
            if item.get("reportDate") and day(item.get("reportDate"))!=last:
                raise Rejected("个股盈亏日期不一致")
            rows[conid]={"conid":conid,"symbol":symbol,"amount":str(number(item.get("total")))}
        # Empty sections may be totals-only reports, not evidence of zero.
        if not rows:
            event("flex_sync",outcome="ranking_rows_missing")
            return []
        event("flex_sync",outcome="ranking_available",position_count=len(rows))
        return [{"date":last,**({"start":first} if first!=last else {}),"rows":list(rows.values())}]
    except Rejected:
        event("flex_sync",outcome="ranking_invalid")
        return []

BRIDGE_FIELDS={"mtm":"mtm","dividends":"dividends","withholding_tax":"withholdingTax",
    "dividend_accruals":"changeInDividendAccruals","interest":"interest",
    "interest_accruals":"changeInInterestAccruals","commissions":"commissions",
    "fees":"otherFees","advisor_fees":"advisorFees","fx_translation":"fxTranslation",
    "net_fx_trading":"netFxTrading","other":"other"}

def parse_pnl_bridge(ch,first,last):
    """ChangeInNAV component bridge for Calendar vs Ranking reconciliation.

    Calendar P&L is NAV change minus deposits (all-in). Ranking is the sum
    of per-security stock MTM only. The bridge components (dividends,
    interest, commissions/fees, FX translation, other) plus MTM not in the
    ranking (missing report days, non-stock, intraday timing) explain the
    difference exactly. Absent fields stay absent, never invented zero:
    without an mtm field the bridge is unavailable and the UI must label
    the difference unattributed instead of silently mismatching."""
    if ch.get("mtm") is None:
        return []
    components={}
    for key,attr in BRIDGE_FIELDS.items():
        if ch.get(attr) is not None:
            components[key]=str(number(ch.get(attr)))
    return [{"date":last,**({"start":first} if first!=last else {}),"components":components}]

def parse_statement(st,account):
    info=st.find("AccountInformation")
    if st.get("accountId")!=account or info is None or info.get("accountId")!=account or info.get("currency")!="NZD":
        raise Rejected("报表账户必须与已连接账户相同，且基币为 NZD")
    first,last=day(st.get("fromDate")),day(st.get("toDate"))
    nav_rows={}
    prior=[]
    for row in st.findall("./EquitySummaryInBase/EquitySummaryByReportDateInBase"):
        d=day(row.get("reportDate"))
        if row.get("accountId")!=account or row.get("currency")!="NZD" or d in nav_rows or d>last:
            raise Rejected("NAV 账户、币种或日期无效")
        # IBKR includes the prior statement's closing NAV before fromDate.
        # Accept only a single nearby opening row, then reconcile it below.
        if d<first:
            if (date.fromisoformat(first)-date.fromisoformat(d)).days>7 or prior:
                raise Rejected("NAV 期初日期无效")
            prior.append(d)
        nav_rows[d]=number(row.get("total"))
    if last not in nav_rows: raise Rejected("报表必须包含期末 NAV 数据点")
    changes=st.findall("ChangeInNAV")
    cash_section=st.find("CashTransactions")
    if len(changes)!=1:
        raise Rejected("报表必须包含 Change in NAV")
    ch=changes[0]
    if ch.get("accountId")!=account or day(ch.get("fromDate"))!=first or day(ch.get("toDate"))!=last:
        raise Rejected("Change in NAV 期间或账户不一致")
    opening=number(ch.get("startingValue"))
    opened=day(info.get("dateOpened")) if info.get("dateOpened") else None
    if prior and abs(nav_rows[prior[0]]-opening)>number("0.05"):
        raise Rejected("NAV 期初净值与 Change in NAV 不一致")
    # IBKR may omit a separate opening NAV row for a newly funded account.
    # The statement's own zero Starting Value is direct broker evidence,
    # not a guessed opening deposit or an inferred NAV.
    if len(nav_rows)==1 and not prior and opened and first<=opened and opening==0:
        boundary=(date.fromisoformat(first)-timedelta(days=1)).isoformat()
        nav_rows[boundary]=opening
        prior.append(boundary)
    if len(nav_rows)<2:raise Rejected("报表必须包含期初和期末 NAV 数据点")
    if ch.get("endingValue") is not None and abs(nav_rows[last]-number(ch.get("endingValue")))>number("0.05"):
        raise Rejected("NAV 期末净值与 Change in NAV 不一致")
    # Reject unaccounted external transfers, rather than fabricate gains.
    for key in ("assetTransfers","internalCashTransfers","linkingAdjustments"):
        if key not in ch.attrib or number(ch.get(key))!=0:
            raise Rejected("报表存在或缺少资产转移、内部划转或链接调整字段，无法准确计算现金调整收益")
    if "depositsWithdrawals" not in ch.attrib: raise Rejected("缺少净入金核对字段")
    flows={}
    seen=set()
    # For a daily statement, Change in NAV already contains the exact
    # broker-reported net deposits in base currency. No FX reconstruction.
    if first==last:
        flows[last]=number(ch.get("depositsWithdrawals"))
    elif cash_section is None and number(ch.get("depositsWithdrawals"))!=0:
        raise Rejected("多日汇总缺少入金日期明细")
    for row in cash_section.findall("CashTransaction") if cash_section is not None and first!=last else []:
        kind=re.sub(r"[^a-z]","",row.get("type","").lower())
        if kind not in {"depositswithdrawals","depositsandwithdrawals","depositwithdrawal","deposit","withdrawal"}: continue
        if row.get("accountId")!=account: raise Rejected("现金流水账户不一致")
        ident=row.get("transactionID")
        if not ident or ident in seen: raise Rejected("现金流水缺少唯一编号或重复")
        seen.add(ident)
        d=day(row.get("reportDate") or row.get("dateTime"))
        if not first<=d<=max(nav_rows): raise Rejected("入金日期超出 NAV 覆盖范围")
        ccy=row.get("currency")
        if not ccy or not re.fullmatch(r"[A-Z]{3}",ccy): raise Rejected("现金流水币种无效")
        fx=number(1) if ccy=="NZD" else positive(row.get("fxRateToBase"))
        flows[d]=flows.get(d,number(0))+number(row.get("amount"))*fx
    if abs(sum(flows.values(),number(0))-number(ch.get("depositsWithdrawals")))>number("0.05"):
        raise Rejected("现金流水和券商报告净入金不一致")
    dates=sorted(nav_rows)
    if any(nav_rows[d]<0 for d in dates): raise Rejected("负净值期间不支持该收益率口径")
    points=[]
    for d in dates:
        deposits=sum((v for k,v in flows.items() if k<=d),number(0))
        points.append({"date":d,"value":str(nav_rows[d]),"deposits":str(deposits)})
    inception=bool(opened and (first<=opened or (prior and prior[0]<=opened)) and opening==0)
    # ChangeInNAV includes IBKR's own percentage TWR for the complete
    # statement interval. Retain its actual opening boundary; never apply
    # a multi-day return to a single daily observation by assumption.
    official_twr=[]
    raw_twr=ch.get("twr")
    if raw_twr is not None and str(raw_twr).strip() and (prior or inception):
        try:
            percent=number(str(raw_twr).strip().removesuffix("%"))
            start=prior[0] if prior else (date.fromisoformat(first)-timedelta(days=1)).isoformat()
            if percent>=-100 and start<last:
                official_twr=[{"start":start,"date":last,"percent":str(percent)}]
        except Rejected:
            # Optional performance fields cannot invalidate verified NAV.
            event("flex_sync",outcome="twr_invalid")
    return {"currency":"NZD","twr_intervals":official_twr,"pnl_bridge":parse_pnl_bridge(ch,first,last),"method":"CASH_ADJUSTED_GAIN","source":"IBKR Activity Flex XML · "+first+" 至 "+last,
            "inception":inception,"account_opened":opened,"confirmed_through":last,"portfolio":points,"benchmarks":[],
            "ranking_days":parse_ranking(st,account,first,last)}
def merge_history(old, new):
    """Join only overlapping verified cumulative ledgers, never infer missing flows."""
    if not old.get("portfolio"): return new
    opened=old.get("account_opened") or new.get("account_opened")
    if old.get("account_opened") and new.get("account_opened") and old["account_opened"]!=new["account_opened"]:
        raise Rejected("开户日期不一致")
    a={p["date"]:p for p in old["portfolio"]}
    b={p["date"]:p for p in new["portfolio"]}
    overlap=sorted(a.keys() & b.keys())
    if not overlap: raise Rejected("新旧报表没有共同净值日期，请使用有重叠日期的报表")
    offset=number(a[overlap[0]]["deposits"])-number(b[overlap[0]]["deposits"])
    if any(abs(number(a[d]["deposits"])-number(b[d]["deposits"])-offset)>number("0.05") for d in overlap):
        raise Rejected("重叠期间净入金不一致，请核对报表")
    if old.get("inception") and new.get("inception") and abs(offset)>number("0.05"):
        raise Rejected("开户以来净入金基准不一致")
    for d,row in b.items(): a[d]={**row,"deposits":str(number(row["deposits"])+offset)}
    if new.get("inception") and not old.get("inception"):
        a={d:{**r,"deposits":str(number(r["deposits"])-offset)} for d,r in a.items()}
    ranking={(p.get("start",p["date"]),p["date"]):p for p in old.get("ranking_days",[])}
    ranking.update({(p.get("start",p["date"]),p["date"]):p for p in new.get("ranking_days",[])})
    bridge={(p.get("start",p["date"]),p["date"]):p for p in old.get("pnl_bridge",[])}
    bridge.update({(p.get("start",p["date"]),p["date"]):p for p in new.get("pnl_bridge",[])})
    official={(p["start"],p["date"]):p for p in old.get("twr_intervals",[])}
    official.update({(p["start"],p["date"]):p for p in new.get("twr_intervals",[])})
    return {**new,"twr_intervals":[official[d] for d in sorted(official)],"ranking_days":[ranking[d] for d in sorted(ranking)],"pnl_bridge":[bridge[d] for d in sorted(bridge)],"account_opened":opened,"inception":bool(old.get("inception") or new.get("inception")),
            "confirmed_through":max(old.get("confirmed_through") or max(a),new["confirmed_through"]),
            "source":"IBKR Activity Flex · 已核对合并历史","portfolio":[a[d] for d in sorted(a)]}

def atomic_json(path,data):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,temp=tempfile.mkstemp(dir=path.parent,prefix=".private-")
    try:
        with os.fdopen(fd,"w") as stream:
            json.dump(data,stream,ensure_ascii=False)
            stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path)
        try:
            dir_fd=os.open(path.parent,os.O_RDONLY)
            try:os.fsync(dir_fd)
            finally:os.close(dir_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(temp): os.unlink(temp)

class PrivateHistory:
    def __init__(self, root):
        self.root=Path(root)
        self.lock=threading.RLock()
        self.live_pnl=LivePnlStore(self.root/"live-pnl",atomic_json)
        self.trades=ArchiveTradeHistory(self)
    def path(self, account):
        if not valid_account_id(account):
            raise Rejected("账户未就绪")
        return self.root/(hashlib.sha256(account.encode()).hexdigest()+".json")
    def read(self,account):
        path=self.path(account)
        if not path.exists(): return load(None)
        if path.is_symlink(): raise Rejected("历史文件无效")
        return load(path)
    def archive_dir(self,account):
        root=self.root/"reports"/self.path(account).stem
        # The service's private root is never web-served. Refuse linked or
        # publicly readable archive directories, including their parent.
        for directory in (root.parent,root):
            directory.mkdir(mode=0o700,parents=True,exist_ok=True)
            if directory.is_symlink() or directory.stat().st_mode&0o077:
                raise Rejected("历史归档权限无效")
        return root

    def archive(self,account,xml):
        raw=xml.encode("utf-8")
        digest=hashlib.sha256(raw).hexdigest()
        root=self.archive_dir(account)
        path=root/(digest+".xml.gz")
        if path.exists():
            if path.is_symlink() or path.stat().st_mode&0o077:raise Rejected("历史归档文件无效")
            return
        payload=gzip.compress(raw,compresslevel=6,mtime=0)
        # Bound disk growth; never silently evict verified historic reports.
        if sum(p.stat().st_size for p in root.glob("*.xml.gz"))+len(payload)>256*1024*1024:
            raise Rejected("历史归档容量不足")
        fd,temp=tempfile.mkstemp(dir=root,prefix=".report-")
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(payload);stream.flush();os.fsync(stream.fileno())
            os.replace(temp,path)
        finally:
            if os.path.exists(temp):os.unlink(temp)

    def replay_archive(self,account):
        # Reparse locally after parser upgrades. Existing ledger/intervals
        # win over cached older copies; never overwrite corrections.
        with self.lock:
            root=self.archive_dir(account)
            path=self.path(account)
            data=self.read(account)
            files=sorted(root.glob("*.xml.gz"),key=lambda p:p.stat().st_mtime,reverse=True)
            for report in files:
                try:
                    if report.is_symlink() or report.stat().st_mode&0o077 or not re.fullmatch(r"[a-f0-9]{64}\.xml\.gz",report.name):
                        raise Rejected("历史归档文件无效")
                    with gzip.open(report,"rb") as stream:raw=stream.read(4_000_001)
                    if len(raw)>4_000_000 or hashlib.sha256(raw).hexdigest()!=report.name[:64]:
                        raise Rejected("历史归档校验失败")
                    cached=parse_flex(raw.decode("utf-8"),account)
                    # Merge only reconciled overlapping ledgers. If no ledger
                    # remains, the most recent verified source seeds recovery.
                    if data.get("portfolio"):
                        existing={(r.get("start",r["date"]),r["date"]):r for r in data.get("ranking_days",[])}
                        for fresh in cached.get("ranking_days",[]):
                            old=existing.get((fresh.get("start",fresh["date"]),fresh["date"]))
                            if old is None:continue
                            stock=lambda r:{x["conid"]:x for x in r["rows"] if not x["conid"].startswith("fx:")}
                            if stock(old)==stock(fresh) and not any(x["conid"].startswith("fx:") for x in old["rows"]):
                                old["rows"].extend(x for x in fresh["rows"] if x["conid"].startswith("fx:"))
                        data=merge_history(cached,data)
                    else:data=cached
                except (Rejected,OSError,UnicodeError,EOFError):
                    event("flex_sync",outcome="archive_report_skipped")
            if data.get("portfolio"):
                # load() returns the public shape, restore private metadata.
                atomic_json(path,{**data,"currency":"NZD","method":"CASH_ADJUSTED_GAIN"})
            event("flex_sync",outcome="archive_replayed",position_count=len(data.get("ranking_days",[])))
            return self.read(account)

    def write(self,account,xml):
        data=parse_flex(xml,account)
        path=self.path(account)
        with self.lock:
            old=self.read(account)
            data=merge_history(old,data)
            self.archive(account,xml)
            atomic_json(path,data)
            return self.read(account)
