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


TRADE_FIELDS = ("id", "date", "datetime", "symbol", "conid", "asset_category", "currency",
                "side", "quantity", "price", "proceeds", "commission", "realized_pnl",
                "open_close", "exchange", "order_id")

def _trades(rows):
    result, seen = [], set()
    for row in rows or []:
        if not isinstance(row, dict) or set(row) != set(TRADE_FIELDS):
            raise Rejected("成交记录字段无效")
        ident, day, symbol = row["id"], row["date"], row["symbol"]
        if (not isinstance(ident, str) or not 0 < len(ident) <= 128 or ident in seen
                or date.fromisoformat(day).isoformat() != day
                or not isinstance(symbol, str) or not 0 < len(symbol) <= 80
                or row["side"] not in ("BUY", "SELL")
                or not isinstance(row["currency"], str) or not re.fullmatch(r"[A-Z]{3}", row["currency"])):
            raise Rejected("成交记录无效")
        seen.add(ident)
        clean = dict(row)
        for key in ("quantity", "price", "proceeds", "commission", "realized_pnl"):
            clean[key] = str(number(row[key])) if row[key] is not None else None
        result.append(clean)
    return sorted(result, key=lambda r: (r["datetime"] or r["date"], r["id"]))

def _trade_windows(rows):
    result = []
    for row in rows or []:
        first, last = row
        if date.fromisoformat(first).isoformat() != first or date.fromisoformat(last).isoformat() != last or first > last:
            raise Rejected("成交记录覆盖范围无效")
        result.append([first, last])
    return sorted(result)

def load(path):
    if not path:
        return {"portfolio": [], "benchmarks": [], "trades": [], "trades_windows": [], "pnl_bridge": [], "ranking_days": [],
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
                if not isinstance(conid,str) or not re.fullmatch(r"[1-9][0-9]{0,15}",conid) or conid in seen_ids or not isinstance(symbol,str) or not 0<len(symbol)<=80:raise Rejected("个股盈亏证券无效")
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
    return {"source": data["source"], "ranking_days":sorted(ranking,key=lambda x:x["date"]),"pnl_bridge":sorted(bridge,key=lambda x:x["date"]), "portfolio": points(data["portfolio"], True), "benchmarks": benchmarks, "inception":data.get("inception") is True,"confirmed_through":data.get("confirmed_through"),"account_opened":data.get("account_opened"),
            "trades": _trades(data.get("trades")), "trades_windows": _trade_windows(data.get("trades_windows"))}
