"""Manual read-only review over the repository's existing private operator route."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from app_log_review import LINK_STAGES, LINK_CODES, LINK_TAIL, LINK_COUNTS, HISTORY_ERROR_REASONS
from app_log_review import UNITS, LOG_EVENTS, LOG_CODES, OUTCOMES, LOG_DAYS, safe_int, audit_window, FERRY_EVENTS, FERRY_FEEDS, FERRY_REASONS, SERVICE_STATES, NATIVE_STATES, RESTART_STATES, LIFECYCLE

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools/ibkr-trader/deploy"))

CATEGORIES=LOG_EVENTS|{"sdk_link","broker_info","broker_callback","http_status","wealth_journal","exception",
                       "journal_warning_or_error","malformed_message","invalid_structured_event","ferry_journal","native_login_state","native_restart_state","unit_lifecycle"}
EXCEPTION_CODES={"TimeoutError","ConnectionError","ConnectionResetError","BrokenPipeError","OperationalError",
                 "PermissionError","OSError","ValueError","RuntimeError"}
STAMP=re.compile(r"^20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
DAY=re.compile(r"^20\d{2}-\d{2}-\d{2}$")

def optional_stamp(value):
    if value is None:
        return None
    if not isinstance(value,str) or not STAMP.fullmatch(value):
        raise ValueError()
    return value

def require_int(value,limit=10**9):
    if safe_int(value,0,limit) is None:
        raise ValueError()
    return value

def validate_span(group,oldest,latest):
    first,last=optional_stamp(group.get("first")),optional_stamp(group.get("last"))
    if (first is None)!=(last is None) or (first is not None and
          (oldest is None or latest is None or not oldest<=first<=last<=latest)):
        raise ValueError()
    return {"first":first,"last":last}

def validate_service_state(value):
    if value is None:
        return None
    result={}
    for name,allowed in SERVICE_STATES.items():
        state=value.get(name)
        if state is not None and state not in allowed:
            raise ValueError()
        result[name]=state
    return result

def validate_unit(value,unit):
    if value.get("unit")!=unit or type(value.get("available")) is not bool or type(value.get("truncated")) is not bool:
        raise ValueError()
    oldest,latest=optional_stamp(value.get("oldest")),optional_stamp(value.get("latest"))
    groups=[]
    for group in value.get("groups",[]):
        name=group.get("event")
        if name not in CATEGORIES:
            raise ValueError()
        status=group.get("status");code=group.get("code");outcome=group.get("outcome")
        if status is not None and safe_int(status,100,599) is None:
            raise ValueError()
        if name=="sdk_link":
            if code not in LINK_STAGES:
                raise ValueError()
        elif name in ("native_login_state","native_restart_state","unit_lifecycle"):
            allowed={"native_login_state":NATIVE_STATES,"native_restart_state":RESTART_STATES,"unit_lifecycle":frozenset(LIFECYCLE.values())}[name]
            if not isinstance(code,str) or code not in allowed:
                raise ValueError()
        elif code is not None and not (isinstance(code,str) and code in LOG_CODES|EXCEPTION_CODES|FERRY_EVENTS or
                                     name in ("broker_info","broker_callback") and safe_int(code,0,99999) is not None):
            raise ValueError()
        allowed_outcomes=OUTCOMES if not (name=="broker_callback" and code==162) else HISTORY_ERROR_REASONS
        if outcome is not None and (not isinstance(outcome,str) or outcome not in allowed_outcomes):
            raise ValueError()
        groups.append({"event":name,"status":status,"code":code,"outcome":outcome,"count":require_int(group.get("count")),**validate_span(group,oldest,latest)})
    tail=[]
    if unit=="rad-trader.service":
        entries=value.get("link_tail",[])
        if not isinstance(entries,list) or len(entries)>LINK_TAIL:
            raise ValueError()
        for stamp,code in entries:
            if (not optional_stamp(stamp) or not oldest or not latest or not oldest<=stamp<=latest
                    or not (type(code) is int and code in LINK_CODES or isinstance(code,str) and code in LINK_STAGES)):
                raise ValueError()
            tail.append([stamp,code])
    return {"unit":unit,"available":value["available"],"truncated":value["truncated"],"link_tail":tail,
            "rows":require_int(value["rows"]),"invalid":require_int(value.get("invalid",0)),
            "oldest":oldest,"latest":latest,"groups":groups,
            "service_state":validate_service_state(value.get("service_state"))}

def validate_wealth(value):
    if value is None:
        return None
    days=value["days"]
    if not isinstance(days,list) or len(days)>LOG_DAYS or any(not isinstance(day,str) or not DAY.fullmatch(day) for day in days):
        raise ValueError()
    groups=[]
    for e in value["groups"]:
        level,op,status,kind=(e[k] for k in ("level","operation","status","kind"))
        if level not in ("INFO","WARN","ERROR") or op not in ("plan","expenses","static","request","storage","service","budget_alert"):
            raise ValueError()
        if status is not None and safe_int(status,100,599) is None:
            raise ValueError()
        if kind is not None and kind not in LOG_CODES:
            raise ValueError()
        groups.append({"level":level,"operation":op,"status":status,"kind":kind,"count":require_int(e["count"])})
    return {"days":days,"groups":groups,"invalid":require_int(value["invalid"]),"unavailable":require_int(value["unavailable"]),
            "scope":"retained_15_days_snapshot"}

def validate_ferry(value):
    if value is None:
        return None
    days=value["days"]
    if not isinstance(days,list) or len(days)>LOG_DAYS+1 or any(not isinstance(day,str) or not DAY.fullmatch(day) for day in days):
        raise ValueError()
    oldest,latest=optional_stamp(value.get("oldest")),optional_stamp(value.get("latest"))
    groups=[]
    for row in value["groups"]:
        name,level,feed,status,reason=(row.get(k) for k in ("event","level","feed","status","reason"))
        if (name not in FERRY_EVENTS or level not in ("INFO","WARN","ERROR") or
                (feed is not None and feed not in FERRY_FEEDS) or (status is not None and safe_int(status,400,599) is None) or
                (reason is not None and reason not in FERRY_REASONS)):
            raise ValueError()
        groups.append({"event":name,"level":level,"feed":feed,"status":status,"reason":reason,"count":require_int(row["count"]),**validate_span(row,oldest,latest)})
    return {"days":days,"rows":require_int(value["rows"]),"invalid":require_int(value["invalid"]),
            "unavailable":require_int(value["unavailable"]),"oldest":oldest,
            "latest":latest,"groups":groups}

def validate_gateway_listener(value):
    if value is not None and value not in ("listening","not_listening"):
        raise ValueError()
    return value

def validate_gateway_links(value):
    if value is None:
        return None
    result={key:require_int(value[key],65536) for key in LINK_COUNTS}
    remote=value.get("gateway_remote_established")
    result["gateway_remote_established"]=None if remote is None else require_int(remote,65536)
    return result

def validate_result(value,role,since,until):
    if value.get("role")!=role or value.get("since")!=since or value.get("until")!=until:
        raise ValueError()
    units=value["units"]
    if len(units)!=len(UNITS[role]):
        raise ValueError()
    return {"role":role,"since":since,"until":until,"free_mib":require_int(value["free_mib"]),
            "units":[validate_unit(v,u) for v,u in zip(units,UNITS[role])],
            "gateway_listener":validate_gateway_listener(value.get("gateway_listener")) if role=="arm" else None,
            "gateway_links":validate_gateway_links(value.get("gateway_links")) if role=="arm" else None,
            "wealth_file":validate_wealth(value.get("wealth_file")) if role=="edge" else None,
            "ferry_file":validate_ferry(value.get("ferry_file")) if role=="edge" else None}

def main():
    from ssh_transport import private_target, proxy_options
    if os.environ.get("GITHUB_REF")!="refs/heads/master" or os.environ.get("GITHUB_EVENT_NAME")!="workflow_dispatch":
        raise ValueError()
    now=int(time.time())
    until_raw=os.environ.get("AUDIT_UNTIL","")
    since_raw=os.environ.get("AUDIT_SINCE","")
    since,until=audit_window(now,int(since_raw) if since_raw else None,
                             int(until_raw) if until_raw else None)
    target,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ["RAD_DEPLOY_JUMP_HOST"])
    if not jump:
        raise ValueError()
    code=(Path(__file__).with_name("app_log_review.py")).read_text()
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        key=root/"operator";known=root/"known_hosts"
        key.touch(mode=0o600);key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n")
        known.touch(mode=0o600);known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options=proxy_options(root,target,jump,key,known,os.environ["RAD_DEPLOY_SSH_KEY"])
        base=["-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes",
              "-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15"]
        failed=False
        for role,host,extra in (("arm",target,options),("edge",jump,[])):
            try:
                payload=code+"\nprint(json.dumps(audit("+repr(role)+","+str(since)+","+str(until)+"),separators=(',',':')))\n"
                result=subprocess.run(["ssh",*extra,*base,"ubuntu@"+host,"sudo -n python3 -"],
                                    input=payload.encode(),capture_output=True,timeout=280)
                if result.returncode or len(result.stdout)>1_000_000:
                    raise ValueError()
                value=validate_result(json.loads(result.stdout),role,since,until)
                print("APP_LOG_REVIEW "+json.dumps(value,separators=(",",":")),flush=True)
            except (ValueError,KeyError,TypeError,AttributeError,OSError,subprocess.SubprocessError):
                # Never print remote stdout/stderr on unsuccessful validation.
                failed=True
                print("APP_LOG_REVIEW "+json.dumps({"role":role,"available":False}),flush=True)
        if failed:
            raise SystemExit(1)

if __name__=="__main__":
    try:
        main()
    except Exception:
        print("Private app log review unavailable; no remote content emitted",file=sys.stderr)
        raise SystemExit(1) from None
