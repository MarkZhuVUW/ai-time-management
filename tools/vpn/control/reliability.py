"""Aggregate explicit mainland measurements without inventing coverage or live data."""
import csv
import math
from datetime import datetime
from statistics import median
from .store import Invalid
PROTOCOLS={"wireguard","xray-reality","amneziawg"}
CARRIERS={"telecom","unicom","mobile"}
ACCESS={"fixed","cellular"}
WINDOW={"peak","offpeak"}
FIELDS=("timestamp","region","carrier","access","window","protocol","version","source","success","connect_s","reconnect_s","rtt_ms","loss_pct","down_mbps","up_mbps","dns_leak","ipv6_leak")
METRICS=("connect_s","reconnect_s","rtt_ms","loss_pct","down_mbps","up_mbps")
def validate(row):
    if set(row)!=set(FIELDS): raise Invalid("Unexpected measurement schema")
    if row["source"] not in ("measured","fixture"): raise Invalid("Unknown measurement source")
    for col,values in (("carrier",CARRIERS),("access",ACCESS),("window",WINDOW),("protocol",PROTOCOLS)):
        if row[col] not in values: raise Invalid("Unknown "+col)
    for col in ("region","version"):
        value=row[col]
        if not isinstance(value,str) or not value or len(value)>60 or any(ord(c)<32 for c in value): raise Invalid("Invalid "+col)
    try:
        timestamp=datetime.fromisoformat(row["timestamp"].replace("Z","+00:00"))
        if timestamp.tzinfo is None: raise ValueError()
    except (ValueError,AttributeError): raise Invalid("Timestamp must have timezone") from None
    if row["success"] not in ("yes","no","unknown"): raise Invalid("Invalid connection outcome")
    for col in ("dns_leak","ipv6_leak"):
        if row[col] not in ("yes","no","unknown"): raise Invalid("Invalid leak outcome")
    result=dict(row);result["date"]=timestamp.date().isoformat()
    for col in METRICS:
        val=row[col]
        if val=="": result[col]=None;continue
        try: val=float(val)
        except (ValueError,TypeError): raise Invalid("Invalid metric") from None
        if not math.isfinite(val) or val<0 or (col=="loss_pct" and val>100): raise Invalid("Invalid metric")
        result[col]=val
    return result

def summary(rows):
    rows=[validate(r) for r in rows]
    buckets={};seen=set()
    for row in rows:
        identity=tuple(row[k] for k in ("timestamp","region","carrier","access","window","protocol","version","source"))
        if identity in seen: raise Invalid("Duplicate measurement identity")
        seen.add(identity)
        group=tuple(row[k] for k in ("source","protocol","carrier","access","window"))
        buckets.setdefault(group,[]).append(row)
    output=[]
    for group,items in sorted(buckets.items()):
        success=sum(r["success"]=="yes" for r in items);failed=sum(r["success"]=="no" for r in items)
        metrics={}
        for field in METRICS:
            vals=sorted(r[field] for r in items if r[field] is not None and r["success"]=="yes")
            metrics[field]={"n":len(vals),"median":median(vals) if vals else None,"p95":vals[math.ceil(.95*len(vals))-1] if vals else None}
        output.append({"source":group[0],"protocol":group[1],"carrier":group[2],"access":group[3],"window":group[4],"attempts":len(items),"known_outcomes":success+failed,"successful":success,"failed":failed,"unknown":len(items)-success-failed,"success_rate":success/(success+failed) if success+failed else None,"dates":len({r["date"] for r in items}),"regions":len({r["region"] for r in items}),"metrics":metrics,"dns_leak_yes":sum(r["dns_leak"]=="yes" for r in items),"dns_leak_unknown":sum(r["dns_leak"]=="unknown" for r in items),"ipv6_leak_yes":sum(r["ipv6_leak"]=="yes" for r in items),"ipv6_leak_unknown":sum(r["ipv6_leak"]=="unknown" for r in items)})
    expected={(p,c,a,w) for p in PROTOCOLS for c in CARRIERS for a in ACCESS for w in WINDOW}
    complete={tuple(x[k] for k in ("protocol","carrier","access","window")) for x in output if x["source"]=="measured" and x["dates"]>=7 and x["regions"]>=2 and x["known_outcomes"]>=14}
    return {"groups":output,"measured_coverage_cells":len(complete),"required_cells":len(expected),"missing_cells":[list(x) for x in sorted(expected-complete)],"acceptance_ready":expected==complete,"live_tests_run_here":False}

def main():
    import argparse,json
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("csv");args=p.parse_args()
    with open(args.csv,newline="",encoding="utf-8-sig") as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=list(FIELDS): raise SystemExit("Unexpected measurement schema")
        print(json.dumps(summary(reader),indent=2))
if __name__=="__main__":main()
