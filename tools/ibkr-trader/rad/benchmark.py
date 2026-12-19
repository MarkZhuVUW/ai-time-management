"""Public daily index data, fetched server-side; no account data is transmitted."""
import csv
import io
import json
import threading
import time
from datetime import date,datetime
from urllib.parse import urlencode,quote
from urllib.request import Request,urlopen
from zoneinfo import ZoneInfo
from .history import BENCHMARKS
from .risk import positive
from .eventlog import event

# FRED publishes US/Japan closing index levels. Other markets use an unofficial
# Yahoo chart endpoint; an unavailable feed stays unavailable (no bypass).
SOURCES={
 "sp500":("fred","SP500","USD"),"nasdaq100":("fred","NASDAQ100","USD"),
 "nikkei225":("fred","NIKKEI225","JPY"),"dax":("yahoo","^GDAXI","EUR"),
 "csi300":("yahoo","000300.SS","CNY"),"hsi":("yahoo","^HSI","HKD"),
 "kospi":("yahoo","^KS11","KRW"),"asx200":("yahoo","^AXJO","AUD"),
 "nzx50":("yahoo","^NZ50","NZD")
}

def download(url):
    with urlopen(Request(url,headers={"User-Agent":"RadTrader/1.0"}),timeout=10) as response:
        body=response.read(2_000_001)
        if len(body)>2_000_000: raise ValueError("response size")
        return body.decode("utf-8")

def fetch_primary(key, downloader=download, source_override=None):
    provider,symbol,ccy=source_override or SOURCES[key]
    rows=[]
    if provider=="fred":
        url="https://fred.stlouisfed.org/graph/fredgraph.csv?"+urlencode({"id":symbol,"cosd":"2021-01-01"})
        reader=csv.DictReader(io.StringIO(downloader(url)))
        for row in reader:
            d=row.get("observation_date") or row.get("DATE")
            val=row.get(symbol)
            if val not in (None,"","."): rows.append((d,val))
        source="FRED / "+symbol
    else:
        url="https://query1.finance.yahoo.com/v8/finance/chart/"+quote(symbol,safe="")+"?range=5y&interval=1d"
        result=json.loads(downloader(url))["chart"]["result"][0]
        meta=result["meta"]
        if meta.get("symbol")!=symbol or meta.get("currency")!=ccy: raise ValueError("series identity")
        tz=ZoneInfo(meta["exchangeTimezoneName"])
        timestamps=result["timestamp"]
        closes=result["indicators"]["quote"][0]["close"]
        if len(timestamps)!=len(closes): raise ValueError("series length")
        rows=[(datetime.fromtimestamp(ts,tz).date().isoformat(),v) for ts,v in zip(timestamps,closes) if v is not None]
        source="Yahoo Finance / "+symbol+" (unofficial feed)"
    points={}
    for d,val in rows:
        if date.fromisoformat(d).isoformat()!=d: raise ValueError("invalid date")
        points[d]=str(positive(val))
    if len(points)<2: raise ValueError("insufficient index data")
    return {"id":key,"name":BENCHMARKS[key],"source":source,"currency":ccy,
            "method":"INDEX_LEVEL_LOCAL","points":[{"date":d,"value":v} for d,v in sorted(points.items())]}

def fetch_eastmoney(downloader):
    key="csi300"
    # Independent public data source, same Shanghai CSI 300 index, not ETF.
    url="https://push2his.eastmoney.com/api/qt/stock/kline/get?"+urlencode({
        "secid":"1.000300","fields1":"f1,f2,f3,f4,f5","fields2":"f51,f52,f53,f54,f55,f56,f57,f58",
        "klt":"101","fqt":"0","beg":"20210101","end":date.today().strftime("%Y%m%d")})
    result=json.loads(downloader(url))["data"]
    if result.get("code")!="000300" or result.get("market")!=1:raise ValueError("CSI 300 series identity")
    points={}
    for row in result["klines"]:
        fields=row.split(",")
        day=fields[0]
        if date.fromisoformat(day).isoformat()!=day:raise ValueError("invalid date")
        points[day]=str(positive(fields[2]))
    if len(points)<2:raise ValueError("insufficient CSI 300 data")
    return {"id":key,"name":BENCHMARKS[key],"source":"Eastmoney / 000300 (unofficial feed)","currency":"CNY",
            "method":"INDEX_LEVEL_LOCAL","points":[{"date":d,"value":v} for d,v in sorted(points.items())]}

def fetch_tencent_csi300(downloader):
    # Tencent's unadjusted index K-line endpoint, annual chunks to avoid truncation.
    today=datetime.now(ZoneInfo("Asia/Shanghai")).date()
    points={}
    for year in range(2021,today.year+1):
        start=date(year,1,1)
        end=min(date(year,12,31),today)
        url="https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"+urlencode({"param":f"sh000300,day,{start},{end},640,"})
        payload=json.loads(downloader(url))
        if payload.get("code")!=0:raise ValueError("Tencent index response")
        series=payload["data"]["sh000300"]
        for row in series["day"]:
            d=date.fromisoformat(row[0])
            if not start<=d<=end:raise ValueError("Tencent index date outside request")
            points[d.isoformat()]=str(positive(row[2]))
    if len(points)<2:raise ValueError("insufficient CSI 300 data")
    return {"id":"csi300","name":BENCHMARKS["csi300"],"source":"Tencent Finance / sh000300 (unofficial feed)","currency":"CNY",
            "method":"INDEX_LEVEL_LOCAL","points":[{"date":d,"value":v} for d,v in sorted(points.items())]}

def fetch_local_index(key, downloader=download):
    try:
        return fetch_primary(key,downloader)
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        if key in ("sp500","nasdaq100","nikkei225"):
            symbol={"sp500":"^GSPC","nasdaq100":"^NDX","nikkei225":"^N225"}[key]
            return fetch_primary(key,downloader,("yahoo",symbol,SOURCES[key][2]))
        if key!="csi300":raise
    try:
        return fetch_eastmoney(downloader)
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        try:return fetch_tencent_csi300(downloader)
        except (OSError,ValueError,KeyError,IndexError,TypeError) as exc:
            raise ValueError("All CSI 300 index feeds unavailable") from exc

# US-listed unhedged ETF proxies: adjusted closes include distributions,
# net of fund expenses. These are not official gross total-return indices.
# EWH/EWJ/EWY/EWA track different country indices; do not substitute them.
TOTAL_RETURN_PROXIES={"sp500":"SPY","nasdaq100":"QQQ","csi300":"ASHR"}
def fetch_total_return(key,downloader):
    if key in ("dax","nzx50"):
        series=fetch_local_index(key,downloader)
        return series
    if key not in TOTAL_RETURN_PROXIES:
        raise ValueError("No verified total-return series")
    symbol=TOTAL_RETURN_PROXIES[key]
    url="https://query1.finance.yahoo.com/v8/finance/chart/"+quote(symbol,safe="")+"?range=5y&interval=1d"
    result=json.loads(downloader(url))["chart"]["result"][0]
    meta=result["meta"]
    if meta.get("symbol")!=symbol or meta.get("currency")!="USD":raise ValueError("ETF identity")
    tz=ZoneInfo(meta["exchangeTimezoneName"])
    closes=result["indicators"]["adjclose"][0]["adjclose"]
    timestamps=result["timestamp"]
    if len(closes)!=len(timestamps):raise ValueError("adjusted series length")
    points={datetime.fromtimestamp(t,tz).date().isoformat():str(positive(v)) for t,v in zip(timestamps,closes) if v is not None}
    if len(points)<2:raise ValueError("insufficient adjusted history")
    return {"id":key,"name":BENCHMARKS[key],"source":"Yahoo Finance / "+symbol+" (adjusted ETF proxy)","currency":"USD","method":"ETF_TOTAL_RETURN","points":[{"date":d,"value":v} for d,v in sorted(points.items())]}

def fetch_index(key, downloader=download):
    series=fetch_total_return(key,downloader)
    ccy=series["currency"]
    if ccy!="NZD":
        from decimal import Decimal
        symbol="NZD"+ccy+"=X"
        url="https://query1.finance.yahoo.com/v8/finance/chart/"+quote(symbol,safe="")+"?range=5y&interval=1d"
        result=json.loads(downloader(url))["chart"]["result"][0]
        if result["meta"].get("symbol")!=symbol:raise ValueError("FX series identity")
        tz=ZoneInfo(result["meta"]["exchangeTimezoneName"])
        rates={datetime.fromtimestamp(t,tz).date().isoformat():Decimal(str(positive(v))) for t,v in zip(result["timestamp"],result["indicators"]["quote"][0]["close"]) if v is not None}
        points=[{"date":p["date"],"value":str(Decimal(p["value"])/rates[p["date"]])} for p in series["points"] if p["date"] in rates]
        if len(points)<2:raise ValueError("insufficient matched FX history")
        series.update(points=points,source=series["source"]+" / Yahoo FX "+symbol)
    series.update(currency="NZD",method="ETF_TOTAL_RETURN_NZD" if series["method"]=="ETF_TOTAL_RETURN" else "INDEX_TOTAL_RETURN_NZD")
    return series

BENCHMARK_REFRESH_INTERVAL=3600

class BenchmarkCache:
    def __init__(self,fetch=fetch_index,clock=time.monotonic):
        self.fetch,self.clock=fetch,clock
        self.lock=threading.Lock()
        self.data={}
        self.last=None
        self.running=False
    def refresh(self):
        try:
            for key in SOURCES:
                try:
                    series=self.fetch(key)
                    with self.lock:
                        previous=self.data.get(key)
                        # A delayed upstream response must not roll back a verified close.
                        if previous and series["points"][-1]["date"]<previous["points"][-1]["date"]:
                            event("benchmark_fetch",stage=key,outcome="older_response")
                            continue
                        self.data[key]=series
                    event("benchmark_fetch",stage=key,outcome="ready")
                except Exception as exc:
                    event("benchmark_fetch",stage=key,outcome="failed",error_type=type(exc).__name__)
        finally:
            with self.lock:self.last=self.clock();self.running=False
    def read(self):
        with self.lock:
            if not self.running and (self.last is None or self.clock()-self.last>=BENCHMARK_REFRESH_INTERVAL):
                self.running=True
                threading.Thread(target=self.refresh,daemon=True).start()
            return list(self.data.values()),"loading" if self.running else "ready" if self.data else "unavailable"
