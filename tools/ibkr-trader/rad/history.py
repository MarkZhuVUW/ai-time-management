"""Reviewed NAV and total-return history. Never substitutes demo observations."""
import json
import re
from datetime import date
from pathlib import Path
from .risk import Rejected, number, positive

BRIDGE_KEYS={"mtm","dividends","withholding_tax","dividend_accruals","interest","interest_accruals","commissions","fees","advisor_fees","fx_translation","net_fx_trading","other"}
BENCHMARKS = {"sp500": "美国 · S&P 500", "nasdaq100": "美国 · Nasdaq 100", "dax": "德国 · DAX",
              "csi300": "中国 · 沪深 300", "hsi": "香港 · 恒生", "nikkei225": "日本 · Nikkei 225",
              "kospi": "韩国 · KOSPI", "asx200": "澳洲 · ASX 200", "nzx50": "新西兰 · NZX 50"}


def load(path):
    if not path:
        return {"portfolio": [], "benchmarks": [], "pnl_bridge": [], "ranking_days": [], "twr_intervals": [],
                "source": "尚未接入历史数据"}
    data = json.loads(Path(path).read_text())
    if data.get("currency") != "NZD" or not data.get("source") or data.get("method") != "CASH_ADJUSTED_GAIN":
        raise Rejected("历史数据来源或口径无效")
    def points(rows, portfolio=False):
        last = ""
        result = []
        for row in rows:
            day = row["date"]
            if date.fromisoformat(day).isoformat() != day or day <= last:
                raise Rejected("历史日期重复或乱序")
            last = day
            value=number(row["value"]) if portfolio else positive(row["value"])
            if value<0:raise Rejected("负净值期间不支持该收益率口径")
            point = {"date": day, "value": str(value)}
            if portfolio:
                point["deposits"] = str(number(row["deposits"]))
            result.append(point)
        return result
    benchmarks, ids = [], set()
    for series in data["benchmarks"]:
        key = series["id"]
        if key not in BENCHMARKS or key in ids or series.get("method") not in {"TOTAL_RETURN_NZD","INDEX_LEVEL_LOCAL"} or not series.get("source"):
            raise Rejected("指数来源或回报口径无效")
        ids.add(key)
        benchmarks.append({"id": key, "name": BENCHMARKS[key], "source": series["source"], "method":series["method"], "currency":series.get("currency","NZD"), "points": points(series["points"])})
    ranking=[];seen_days=set()
    for entry in data.get("ranking_days",[]):
        try:
            d=entry["date"];start=entry.get("start",d)
            if date.fromisoformat(d).isoformat()!=d or date.fromisoformat(start).isoformat()!=start or start>d or (start,d) in seen_days:raise Rejected("个股盈亏日期无效")
            rows=[];seen_ids=set()
            for row in entry["rows"]:
                conid,symbol=row["conid"],row["symbol"]
                if not isinstance(conid,str) or not re.fullmatch(r"(?:[1-9][0-9]{0,15}|fx:[A-Z]{3}(?:[./][A-Z]{3})?)",conid) or conid in seen_ids or not isinstance(symbol,str) or not 0<len(symbol)<=80:raise Rejected("个股盈亏证券无效")
                rows.append({"conid":conid,"symbol":symbol,"amount":str(number(row["amount"]))})
                seen_ids.add(conid)
            if rows:ranking.append({"date":d,**({"start":start} if start!=d else {}),"rows":rows});seen_days.add((start,d))
        except (Rejected,KeyError,ValueError,TypeError):
            continue
    bridge=[];seen_bridge=set()
    for entry in data.get("pnl_bridge",[]):
        try:
            d=entry["date"];start=entry.get("start",d)
            if date.fromisoformat(d).isoformat()!=d or date.fromisoformat(start).isoformat()!=start or start>d or (start,d) in seen_bridge:raise Rejected("bridge date")
            components={k:str(number(v)) for k,v in entry["components"].items() if k in BRIDGE_KEYS}
            if "mtm" not in components:raise Rejected("bridge mtm")
            bridge.append({"date":d,**({"start":start} if start!=d else {}),"components":components});seen_bridge.add((start,d))
        except (Rejected,KeyError,ValueError,TypeError,AttributeError):
            continue
    official=[];seen_twr=set()
    for entry in data.get("twr_intervals",[]):
        try:
            start,end=entry["start"],entry["date"]
            percent=number(entry["percent"])
            if (date.fromisoformat(start).isoformat()!=start or date.fromisoformat(end).isoformat()!=end
                    or start>=end or percent< -100 or (start,end) in seen_twr):
                continue
            official.append({"start":start,"date":end,"percent":str(percent)})
            seen_twr.add((start,end))
        except (Rejected,KeyError,ValueError,TypeError,AttributeError):
            continue
    return {"twr_intervals":sorted(official,key=lambda x:(x["start"],x["date"])),"source": data["source"], "ranking_days":sorted(ranking,key=lambda x:x["date"]),"pnl_bridge":sorted(bridge,key=lambda x:x["date"]), "portfolio": points(data["portfolio"], True), "benchmarks": benchmarks, "inception":data.get("inception") is True,"confirmed_through":data.get("confirmed_through"),"account_opened":data.get("account_opened")}
