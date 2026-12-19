"""Public daily index data, fetched server-side; no account data is transmitted."""
import csv
import io
import json
import threading
import time
import zipfile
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

def download_bytes(url):
    with urlopen(Request(url,headers={"User-Agent":"RadTrader/1.0"}),timeout=10) as response:
        body=response.read(2_000_001)
        if len(body)>2_000_000: raise ValueError("response size")
        return body

def download(url):
    return download_bytes(url).decode("utf-8")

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
        url="https://query1.finance.yahoo.com/v8/finance/chart/"+quote(symbol,safe="")+"?"+urlencode({"period1":1609459200,"period2":int(time.time())+86400,"interval":"1d"})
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

def fetch_index(key, downloader=download):
    # Preserve the published index methodology; never substitute an ETF.
    return fetch_local_index(key,downloader)

# One official, public daily FX history for all markets. ECB quotes units
# of each currency per EUR; NZD per local currency is NZD / local.
FX_SOURCE="ECB daily reference rates"
FX_URL="https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"

def fetch_fx_rates(downloader=download_bytes):
    currencies={ccy for _,_,ccy in SOURCES.values()}-{"NZD"}
    points={ccy:{} for ccy in currencies}
    with zipfile.ZipFile(io.BytesIO(downloader(FX_URL))) as archive:
        entry=archive.getinfo("eurofxref-hist.csv")
        if entry.file_size>4_000_000:raise ValueError("FX history size")
        rows=csv.DictReader(io.StringIO(archive.read(entry).decode("utf-8-sig")))
        if not (currencies-{"EUR"}|{"Date","NZD"})<=set(rows.fieldnames or []):
            raise ValueError("FX columns")
        for row in rows:
            day=date.fromisoformat(row["Date"]).isoformat()
            if day<"2020-12-25" or row["NZD"] in ("N/A",""):continue
            nzd=positive(row["NZD"])
            for ccy in currencies:
                local="1" if ccy=="EUR" else row[ccy]
                if local in ("N/A",""):continue
                points[ccy][day]=str(nzd/positive(local))
    if not all(len(series)>=2 for series in points.values()):
        raise ValueError("insufficient FX data")
    return {ccy:[{"date":day,"value":v} for day,v in sorted(series.items())] for ccy,series in points.items()}

BENCHMARK_REFRESH_INTERVAL=3600

class BenchmarkCache:
    def __init__(self,fetch=fetch_index,clock=time.monotonic,fx_fetch=None):
        self.fetch,self.clock,self.fx_fetch=fetch,clock,fx_fetch
        self.fx={}
        self.lock=threading.Lock()
        self.data={}
        self.last=None
        self.running=False
    def refresh(self):
        try:
            if self.fx_fetch is not None:
                try:
                    rates=self.fx_fetch()
                    with self.lock:
                        for ccy,points in rates.items():
                            previous=self.fx.get(ccy)
                            if not previous or (points[0]["date"]<=previous[0]["date"] and points[-1]["date"]>=previous[-1]["date"]):
                                self.fx[ccy]=points
                    event("benchmark_fetch",stage="fx",outcome="ready")
                except Exception as exc:
                    event("benchmark_fetch",stage="fx",outcome="failed",error_type=type(exc).__name__)
            for key in SOURCES:
                try:
                    series=self.fetch(key)
                    with self.lock:
                        previous=self.data.get(key)
                        # A delayed upstream response must not roll back a verified close.
                        if previous and series["points"][-1]["date"]<previous["points"][-1]["date"]:
                            event("benchmark_fetch",stage=key,outcome="older_response")
                            continue
                        if previous and all(previous.get(field)==series.get(field) for field in ("source","currency","method")):
                            joined={p["date"]:p for p in previous["points"]}
                            joined.update({p["date"]:p for p in series["points"]})
                            series={**series,"points":[joined[d] for d in sorted(joined)]}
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
            series=[{**s,"fx_points":self.fx[s["currency"]],"fx_source":FX_SOURCE}
                    if s["currency"] in self.fx else s for s in self.data.values()]
            return series,"loading" if self.running else "ready" if self.data else "unavailable"
