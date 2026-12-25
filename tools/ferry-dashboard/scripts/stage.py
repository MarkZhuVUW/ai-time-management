"""Stage allowlisted public assets and generate dated Auckland Transport GTFS schedule."""
import argparse
import csv
import datetime as dt
import io
import hashlib
import json
import os
from pathlib import Path
import shutil
import urllib.request
import zipfile
from zoneinfo import ZoneInfo

URL = "https://gtfs.at.govt.nz/gtfs.zip"
ROUTES = {"HOBS", "WSTH"}
FILES = ("index.html", "style.css", "model.mjs", "holidays.mjs", "app.mjs", "diagnostics.mjs", "pwa.mjs", "gtfs.mjs", "gtfs-worker.mjs", "realtime.mjs", "realtime-config.mjs", "manifest.webmanifest", "icon.svg", "sw.js")

def read(z, name):
    if name not in z.namelist():
        return []
    with z.open(name) as f:
        return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig", newline="")))

def short_time(t):
    h,m,s = map(int,t.split(":"))
    if not 0 <= m < 60 or not 0 <= s < 60 or not 0 <= h < 48:
        raise ValueError(t)
    return f"{h:02}:{m:02}"

def kind(name):
    n = name.lower().replace("-", " ")
    if "hobsonville" in n and ("ferry" in n or "wharf" in n or "point" in n):
        return "HOBS"
    if "west harbour" in n and ("ferry" in n or "wharf" in n or "marina" in n):
        return "WSTH"
    if "downtown" in n and ("ferry" in n or "pier" in n or "terminal" in n):
        return "CBD"
    return ""

def extract(z, today, horizon=36):
    route_ids = {r["route_id"]:r["route_short_name"].strip().upper() for r in read(z,"routes.txt") if r["route_short_name"].strip().upper() in ROUTES and r.get("route_type")=="4"}
    if set(route_ids.values()) != ROUTES:
        raise ValueError("Both ferry routes were not found")
    trips = {r["trip_id"]:(route_ids[r["route_id"]],r["service_id"],r["route_id"]) for r in read(z,"trips.txt") if r["route_id"] in route_ids}
    stops = {r["stop_id"]:kind(r["stop_name"]) for r in read(z,"stops.txt")}
    seq = {}
    # Stream large network stop_times rather than retaining unrelated records.
    with z.open("stop_times.txt") as f:
        for r in csv.DictReader(io.TextIOWrapper(f,encoding="utf-8-sig",newline="")):
            if r["trip_id"] in trips:
                seq.setdefault(r["trip_id"],[]).append(r)
    journey = []
    for trip, rows in seq.items():
        route,service,route_id = trips[trip]
        rows.sort(key=lambda r:int(r["stop_sequence"]))
        for direction,origin,dest in [("city",route,"CBD"),("home","CBD",route)]:
            # Nearest downstream destination. For a loop via Beach Haven, use the last
            # boardable Hobsonville stop before CBD, not the earlier outward stop.
            pairs = []
            for i,r in enumerate(rows):
                if stops.get(r["stop_id"])!=origin or r.get("pickup_type")=="1":
                    continue
                target=next((s for s in rows[i+1:] if stops.get(s["stop_id"])==dest and s.get("drop_off_type")!="1"),None)
                if target:
                    pairs.append((r,target))
            if pairs:
                r,s = pairs[-1] if direction=="city" else pairs[0]
                journey.append((service,{"route":route,"routeId":route_id,"tripId":trip,"originStop":r["stop_id"],"destStop":s["stop_id"],"originSequence":int(r["stop_sequence"]),"destSequence":int(s["stop_sequence"]),"direction":direction,"departure":short_time(r["departure_time"]),"arrival":short_time(s["arrival_time"])}))
    if {(r["route"],r["direction"]) for _,r in journey}!={(route,d) for route in ROUTES for d in ("city","home")}:
        raise ValueError("Missing route or direction; inspect stop names")
    calendar=read(z,"calendar.txt")
    exceptions={}
    for r in read(z,"calendar_dates.txt"):
        exceptions.setdefault(r["date"],{})[r["service_id"]]=r["exception_type"]
    if not calendar and not exceptions:
        raise ValueError("No service calendar")
    dates={}
    for i in range(horizon):
        date=today+dt.timedelta(days=i)
        key=date.strftime("%Y%m%d")
        active={r["service_id"] for r in calendar if r["start_date"]<=key<=r["end_date"] and r[date.strftime("%A").lower()]=="1"}
        for service,flag in exceptions.get(key,{}).items():
            if flag=="1":active.add(service)
            elif flag=="2":active.discard(service)
        # Outside feed coverage is unknown, not an empty timetable.
        if not any(r["start_date"]<=key<=r["end_date"] for r in calendar) and key not in exceptions:
            continue
        dates[date.isoformat()]=[dict(x) for x in sorted({tuple(r.items()) for service,r in journey if service in active},key=lambda x:(dict(x)["departure"],dict(x)["route"],dict(x)["direction"]))]
    if not dates or not any(dates.values()):
        raise ValueError("No current departures")
    return dates

def stage(dest, frontend_only=False):
    dest.mkdir(parents=True,exist_ok=True)
    site=Path(__file__).resolve().parents[1]/"site"
    for name in FILES:
        shutil.copyfile(site/name,dest/name)
    endpoint="/ferry-realtime" if frontend_only else os.environ.get("FERRY_REALTIME_URL", "").strip()
    if not frontend_only and endpoint and not endpoint.startswith("https://"):
        raise ValueError("FERRY_REALTIME_URL must be HTTPS")
    (dest/"realtime-config.mjs").write_text("export const endpoint="+json.dumps(endpoint)+";\n",encoding="utf-8")
    # Only Ferry app assets determine the app release; fresh timetables do not.
    digest = hashlib.sha256()
    for name in FILES:
        digest.update(name.encode() + b"\0")
        digest.update(hashlib.sha256((dest/name).read_bytes()).digest())
    worker = dest/"sw.js"
    worker.write_text(worker.read_text(encoding="utf-8").replace(
        "ferry-dev-v11", digest.hexdigest()[:16]), encoding="utf-8")
    if frontend_only:
        return
    data=dest/"schedule.json"
    try:
        req=urllib.request.Request(URL,headers={"User-Agent":"FerryExpress/1.0 (AT open data consumer)"})
        with urllib.request.urlopen(req,timeout=40) as response:
            raw=response.read(150_000_001)
        if len(raw)>150_000_000:raise ValueError("GTFS file too large")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            days=extract(z,dt.datetime.now(ZoneInfo("Pacific/Auckland")).date())
        data.write_text(json.dumps({"generated":dt.datetime.now(dt.timezone.utc).isoformat(),"source":URL,"days":days},separators=(",",":")),encoding="utf-8")
        print("GTFS dated schedule:",len(days),"days")
    except Exception as exc:
        data.unlink(missing_ok=True)
        print("::warning::GTFS unavailable; publishing explicitly labelled PDF fallback:",exc)
    assert {p.name for p in dest.iterdir()}<=set(FILES)|{"schedule.json"}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dest",type=Path)
    p.add_argument("--frontend-only", action="store_true")
    args=p.parse_args()
    stage(args.dest, frontend_only=args.frontend_only)
