"""Bounded read-only diagnostics for existing app hosts.

Run remotely using the existing private operator transport. Never print a
journal MESSAGE, URL, request identifier, path, credential or broker/account
data. A failure or truncation is explicit, not evidence of a clean log.
"""
import gzip
import ipaddress
import json
import os
import re
import subprocess
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

UNITS = {
    "arm": ("rad-trader.service", "rad-gateway-app.service", "rad-gateway-desktop.service",
            "rad-gateway-window.service", "rad-tenant-reset.service", "ferry-express.service"),
    "edge": ("wealth-akahu.service", "ferry-express.service"),
}
LOG_EVENTS = frozenset({"http_response","http_exception","bridge_error","sdk_error","sdk_timeout",
    "sdk_thread_failed","account_read_failed","account_selection_failed","nav_missing","cash_missing",
    "benchmark_fetch","history_import","flex_sync","manual_order_monitor","resident_reauth",
    "resident_identity","tenant_slot","memory_sample","auth_stage"})
LOG_CODES = frozenset({"handshake_timeout","broker_disconnected","website_auth_required","captcha_required",
    "owner_reauth_required","tenant_capacity","request_timeout","invalid_response","broker_unavailable",
    "session_expired","invalid_request","upstream_timeout","upstream_auth","upstream_http","upstream_io",
    "upstream_parse","upstream_size","upstream_shape","feed_invalid","sqlite_error","io_error","validation",
    "type_error","attribute_error","connection_error","timeout","unexpected","feed_error",
    "diagnostic_write_failed","daily_log_capacity_reached","diagnostic_overflow_count",
    "read_failed","broker_upstream_unavailable","sdk_connect_failed","account_auth_timeout"})
OUTCOMES = frozenset({"pending","unavailable","failed","denied","error","pressure","partial","timeout",
                      "background_read_failed","resident_check_failed","restore_pending","required"})
FERRY_EVENTS = frozenset({"startup","startup_failed","heartbeat","feed_failed","feed_recovered","request_rejected",
                          "client_disconnected","handler_failed","log_cap_reached","log_sink_failed"})
FERRY_REASONS = frozenset({"http_error","network_error","timeout","oversized","invalid_json","invalid_shape",
                           "unexpected","origin","route","client_closed","configuration"})
FERRY_FEEDS = frozenset({"tripupdates","servicealerts"})
HISTORY_ERROR_REASONS = frozenset({"history_pacing","history_permission","history_no_data",
                                   "history_cancelled","history_service_unavailable","history_unknown"})
BROKER_INFO = frozenset({2104,2106,2158})
LINK_STAGES = frozenset({"connect_73","socket_open","socket_failed","next_id","identity_ready","closed"})
LINK_CODES = frozenset({326,502,504,1100,1101,1102,1300,2110})
LINK_TAIL = 24
LINK_COUNTS = ("web_processes","gateway_processes","gateway_listeners","web_established",
               "other_established","unknown_established","web_owners","gateway_established",
               "client_close_wait","gateway_close_wait","closing")
NATIVE_STATES = frozenset({"login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting"})
RESTART_STATES = frozenset({"session_restart_ready","session_restart_blocked","verified","unverified"})
# Fixed systemd manager Message IDs, from systemd sd-messages.h.
LIFECYCLE = {"7d4958e842da4a758f6c1cdc7b36dcc5":"starting",
             "39f53479d3a045ac8e11786248231fbf":"started",
             "be02cf6855d2428ba40df7e9d022f03d":"start_failed",
             "de5b426a63be47a7b6ac3eaac82e2f6f":"stopping",
             "9d1aaa27d60140bd96365438aad20286":"stopped",
             "5eb03494b6584870a536b337290809b3":"restart_scheduled",
             "7ad2d189f7e94e70a38c781354912448":"unit_success",
             "d9b373ed55a64feb8242e02dbe79a49c":"unit_failure",
             "98e322203f7a4ed290d09fe03c09fe15":"process_exit",
             "fe6faa94e7774663a0da52717891d8ef":"out_of_memory"}
MAX_LINE = 65536
MAX_ROWS = 150000
LOG_DAYS = 15
DAY_SECONDS = 86400
CLOCK_SKEW_SECONDS = 60
SERVICE_STATES = {
    "ActiveState": frozenset({"active","inactive","failed","activating","deactivating","reloading","maintenance","refreshing"}),
    "SubState": frozenset({"running","dead","failed","exited","auto-restart","start","start-pre","start-post",
                          "stop","stop-sigterm","stop-sigkill","stop-post","final-sigterm","final-sigkill","reload"}),
    "Result": frozenset({"success","resources","timeout","exit-code","signal","core-dump","watchdog","start-limit-hit",
                        "oom-kill","protocol","skipped","exec-condition"}),
}


def safe_int(value,lo,hi):
    if type(value) is int and lo<=value<=hi:
        return value
    return None

def journal_category(entry):
    """Return fixed category tuple or None; examine text only inside host."""
    # Trusted manager metadata, not free-form message text or command lines.
    message_id=entry.get("MESSAGE_ID")
    if entry.get("_PID")=="1" and isinstance(message_id,str) and message_id in LIFECYCLE and entry.get("UNIT") in UNITS["arm"]+UNITS["edge"]:
        return ("unit_lifecycle",None,LIFECYCLE[message_id],None)
    message=entry.get("MESSAGE")
    priority=entry.get("PRIORITY","6")
    if not isinstance(message,str):
        return ("malformed_message",None,None,None)
    if message.startswith("RAD_EVENT "):
        try:
            event=json.loads(message[len("RAD_EVENT "):])
            if not isinstance(event,dict):
                return ("invalid_structured_event",None,None,None)
            name=event.get("event")
            if name=="sdk_connect" and event.get("stage")=="socket_connect" and event.get("client_id")==73:
                return ("sdk_link",None,"connect_73",None)
            if name=="sdk_connect" and event.get("stage")=="socket_returned" and type(event.get("connected")) is bool:
                return ("sdk_link",None,"socket_open" if event["connected"] else "socket_failed",None)
            if name=="sdk_connected" and event.get("stage")=="next_valid_id":
                return ("sdk_link",None,"next_id",None)
            if name=="sdk_wait" and event.get("stage")=="identity_callbacks" and event.get("connected") is True:
                return ("sdk_link",None,"identity_ready",None)
            if name=="sdk_closed":
                return ("sdk_link",None,"closed",None)
            # Existing native status events are fixed signals, not credentials or account identity.
            if name=="bridge_status":
                state=event.get("state")
                if event.get("stage")=="session_restart":
                    state=event.get("outcome") or state
                    return ("native_restart_state",None,state,None) if isinstance(state,str) and state in RESTART_STATES else None
                if event.get("stage") is None and isinstance(state,str) and state in NATIVE_STATES:
                    return ("native_login_state",None,state,None)
                return None
            if name=="resident_reauth" and event.get("outcome")=="required":
                return ("resident_reauth",None,None,"required")
            if name not in LOG_EVENTS:
                return None
            status=safe_int(event.get("status"),100,599)
            code=event.get("code")
            if name=="sdk_error":
                code=safe_int(code,0,99999)
                reason=event.get("outcome")
                reason=reason if code==162 and isinstance(reason,str) and reason in HISTORY_ERROR_REASONS else None
                return ("broker_info" if code in BROKER_INFO else "broker_callback",None,code,reason)
            code=code if isinstance(code,str) and code in LOG_CODES else None
            outcome=event.get("outcome")
            outcome=outcome if isinstance(outcome,str) and outcome in OUTCOMES else None
            if (status is not None and status>=400) or outcome or name in {
                    "http_exception","bridge_error","sdk_timeout","sdk_thread_failed","account_read_failed",
                    "account_selection_failed","nav_missing","cash_missing"}:
                return (name,status,code,outcome)
            return None
        except (ValueError,TypeError):
            return ("invalid_structured_event",None,None,None)
    # Python HTTPServer legacy access statements are deliberately reduced to
    # status only. Never copy client addresses or request paths.
    match=re.search(r'"\s+([45]\d\d)\s+(?:-|\d+)\s*$',message)
    if match:
        return ("http_status",int(match.group(1)),None,None)
    if message.startswith("{") and len(message)<=MAX_LINE:
        try:
            event=json.loads(message)
            if isinstance(event,dict) and event.get("component")=="wealth" and event.get("level") in ("WARN","ERROR"):
                kind=event.get("kind")
                return ("wealth_journal",None,kind if isinstance(kind,str) and kind in LOG_CODES else None,None)
            if isinstance(event,dict) and event.get("component")=="ferry_proxy" and event.get("event") in FERRY_EVENTS and event.get("level") in ("WARN","ERROR"):
                return ("ferry_journal",safe_int(event.get("status"),400,599),
                        event["event"],None)
        except (ValueError,TypeError):
            pass
    # Plain exception text may contain sensitive values, so only fixed
    # exception category names, regardless of its text or identifiers.
    for prefix in ("TimeoutError","ConnectionError","ConnectionResetError","BrokenPipeError",
                   "OperationalError","PermissionError","OSError","ValueError","RuntimeError"):
        if message.startswith(prefix+":"):
            return ("exception",None,prefix,None)
    if str(priority) in ("0","1","2","3","4"):
        return ("journal_warning_or_error",None,None,None)
    return None

def iso_timestamp(value):
    try:
        value=int(value)
        if not 0<value<4102444800000000:
            return None
        return datetime.fromtimestamp(value/1_000_000,timezone.utc).isoformat(timespec="seconds")
    except (ValueError,TypeError,OverflowError,OSError):
        return None

def summarize(lines, limit=MAX_ROWS):
    counts=Counter()
    link_tail=deque(maxlen=LINK_TAIL)
    spans={}
    oldest=latest=None
    invalid=0
    rows=0
    truncated=False
    for line in lines:
        if rows>=limit:
            truncated=True
            break
        rows+=1
        if len(line)>MAX_LINE:
            invalid+=1
            continue
        try:
            entry=json.loads(line)
            if not isinstance(entry,dict):
                raise ValueError()
            stamp=iso_timestamp(entry.get("__REALTIME_TIMESTAMP"))
            if stamp:
                oldest=min(oldest,stamp) if oldest else stamp
                latest=max(latest,stamp) if latest else stamp
            category=journal_category(entry)
            if category:
                counts[category]+=1
                if stamp:
                    if category[0]=="sdk_link" or (category[0]=="broker_callback" and category[2] in LINK_CODES):
                        link_tail.append([stamp,category[2]])
                    first,last=spans.get(category,(stamp,stamp))
                    spans[category]=(min(first,stamp),max(last,stamp))
        except (ValueError,TypeError,AttributeError):
            invalid+=1
    return {"rows":rows,"oldest":oldest,"latest":latest,"invalid":invalid,"truncated":truncated,
            "link_tail":list(link_tail),
            "groups":[{"event":event,"status":status,"code":code,"outcome":outcome,"count":count,
                       "first":spans.get((event,status,code,outcome),(None,None))[0],
                       "last":spans.get((event,status,code,outcome),(None,None))[1]}
                      for (event,status,code,outcome),count in sorted(counts.items(),key=lambda p:str(p[0]))]}

def bounded_lines(stdout):
    # Do not load an oversized journal line into memory.
    while part:=stdout.readline(MAX_LINE+1):
        if len(part)>MAX_LINE and not part.endswith(b"\n"):
            while part2:=stdout.readline(MAX_LINE+1):
                if part2.endswith(b"\n"):
                    break
        yield part

def service_state(unit):
    """Read only the fixed service's enumerated lifecycle state, never arguments or processes."""
    if unit not in {name for units in UNITS.values() for name in units}:
        raise ValueError("Unknown fixed unit")
    try:
        result=subprocess.run(["systemctl","show","--no-pager",*("--property="+name for name in SERVICE_STATES),unit],
                              capture_output=True,timeout=5)
        if result.returncode or len(result.stdout)>1024:
            return None
        values=dict(line.split("=",1) for line in result.stdout.decode("utf-8").splitlines() if "=" in line)
        return {name:values.get(name) if values.get(name) in allowed else None
                for name,allowed in SERVICE_STATES.items()}
    except (OSError,ValueError,subprocess.SubprocessError):
        return None

def gateway_listener_state():
    """Inspect the fixed local Gateway API port, without opening a socket or returning addresses."""
    try:
        result=subprocess.run(["ss","-H","-ltn","sport = :4001"],capture_output=True,timeout=5)
        if result.returncode or len(result.stdout)>8192:
            return None
        if not result.stdout.strip():
            return "not_listening"
        for row in result.stdout.decode("utf-8").splitlines():
            fields=row.split()
            if len(fields)<5 or fields[0]!="LISTEN" or not fields[3].endswith(":4001"):
                return None
        return "listening"
    except (OSError,ValueError,subprocess.SubprocessError):
        return None

def gateway_links():
    """Count local API sockets by service, never export peers, PIDs or process names.

    An open TCP connection proves neither an IBKR client ID nor authentication.
    """
    def loopback(peer):
        address=ipaddress.ip_address(peer.rsplit(":",1)[0].strip("[]"))
        return (getattr(address,"ipv4_mapped",None) or address).is_loopback
    def members(unit):
        data=(Path("/sys/fs/cgroup/system.slice")/unit/"cgroup.procs").read_bytes()
        if not data or len(data)>8192:
            raise ValueError()
        return {int(pid) for pid in data.split()}
    def sockets(selector):
        result=subprocess.run(["ss","-Hntap",selector],capture_output=True,timeout=5)
        if result.returncode or len(result.stdout)>65536:
            raise ValueError()
        for row in result.stdout.decode().splitlines():
            state,_,_,local,peer,*extra=row.split()
            owners={int(pid) for pid in re.findall(r"\bpid=(\d+)\b"," ".join(extra))}
            yield state,local,peer,owners
    try:
        web=members("rad-trader.service")
        gateway=members("rad-gateway-app.service")
        result=dict.fromkeys(LINK_COUNTS,0)
        result.update(web_processes=len(web),gateway_processes=len(gateway))
        owners=set()
        for state,local,peer,pids in sockets("sport = :4001 or dport = :4001"):
            server=local.endswith(":4001")
            if state=="LISTEN" and server and pids&gateway:
                result["gateway_listeners"]+=1
            elif state=="ESTAB" and server and pids&gateway:
                result["gateway_established"]+=1
            elif not server and state=="ESTAB" and peer.endswith(":4001") and loopback(peer):
                if pids&web:
                    result["web_established"]+=1
                    owners.update(pids&web)
                else:
                    result["other_established" if pids else "unknown_established"]+=1
            elif state=="CLOSE-WAIT":
                result["gateway_close_wait" if server else "client_close_wait"]+=1
            elif state in {"FIN-WAIT-1","FIN-WAIT-2","LAST-ACK","CLOSING"}:
                result["closing"]+=1
        result["web_owners"]=len(owners)
    except (OSError,ValueError,subprocess.SubprocessError):
        return None
    try:
        # Restrict the second query to Gateway's cgroup. Remote TCP is only
        # a transport hint, and can include unrelated Gateway services.
        remote=0
        for state,_,peer,pids in sockets("cgroup = /system.slice/rad-gateway-app.service"):
            if state=="ESTAB" and pids&gateway:
                if not loopback(peer):
                    remote+=1
        result["gateway_remote_established"]=remote
    except (OSError,ValueError,subprocess.SubprocessError):
        result["gateway_remote_established"]=None
    return result

def journal_review(unit,since,until):
    cert={"unit":unit,"service_state":service_state(unit)}
    try:
        # timeout and row caps are explicit. Read-only; no vacuum, rotate,
        # reload, service restart, or live broker/account request.
        cmd=["timeout","35s","journalctl","--unit",unit,"--since",f"@{since}",
             "--until",f"@{until}","--output=json","--no-pager","--quiet"]
        proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        try:
            result=summarize(bounded_lines(proc.stdout))
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate();proc.wait(timeout=3)
        cert.update(result)
        cert["available"]=proc.returncode==0 and not result["truncated"]
    except (OSError,subprocess.SubprocessError):
        cert.update(available=False,rows=0,groups=[],truncated=True)
    return cert

def wealth_file_review():
    """Use the app's read-only summary, never open a plan/history database."""
    try:
        result=subprocess.run(["/usr/bin/python3","-I","/opt/wealth-akahu/expense_service.py","--review-diagnostics"],
            env={"STATE_DIRECTORY":"/var/lib/wealth-akahu","PATH":"/usr/bin:/bin"},
            capture_output=True,timeout=20)
        if result.returncode or len(result.stdout)>1_000_000:
            return None
        value=json.loads(result.stdout)
        return value if isinstance(value,dict) else None
    except (OSError,ValueError,subprocess.SubprocessError):
        return None

def ferry_file_review(since,until,state=Path("/var/lib/private/ferry-express-diagnostics")):
    """Read only fixed capped daily Ferry diagnostic files, aggregate safe fields."""
    if not state.is_dir() or state.is_symlink():
        return None
    counts=Counter()
    spans={}
    days=set()
    invalid=unavailable=rows=0
    oldest=latest=None
    first=datetime.fromtimestamp(since,timezone.utc).date()
    last=datetime.fromtimestamp(until,timezone.utc).date()
    for day_index in range(min(LOG_DAYS+1,(last-first).days+1)):
        day=(first+timedelta(days=day_index)).isoformat()
        raw=state/(day+".jsonl")
        compressed=state/(day+".jsonl.gz")
        if raw.is_symlink() or compressed.is_symlink():
            unavailable+=1
            continue
        # A raw file and compressed counterpart after an interrupted rotation
        # describe the same day; never double count. The raw copy wins.
        path=raw if raw.is_file() else compressed if compressed.is_file() else None
        if path is None:
            continue
        try:
            opener=gzip.open if path.suffix==".gz" else open
            with opener(path,"rb") as stream:
                content=stream.read(128*1024+1)
            if len(content)>128*1024:
                unavailable+=1
                continue
            days.add(day)
            for line in content.splitlines():
                try:
                    entry=json.loads(line)
                    stamp=datetime.fromisoformat(entry["at"])
                    if stamp.tzinfo is None or entry.get("component")!="ferry_proxy":
                        raise ValueError()
                    timestamp=stamp.timestamp()
                    if not since<=timestamp<=until:
                        continue
                    name,level=entry.get("event"),entry.get("level")
                    if name not in FERRY_EVENTS or level not in ("INFO","WARN","ERROR"):
                        raise ValueError()
                    feed=entry.get("feed")
                    feed=feed if isinstance(feed,str) and feed in FERRY_FEEDS else None
                    reason=entry.get("reason")
                    reason=reason if isinstance(reason,str) and reason in FERRY_REASONS else None
                    status=safe_int(entry.get("status"),400,599)
                    group=(name,level,feed,status,reason)
                    counts[group]+=1
                    rows+=1
                    iso=stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
                    first_seen,last_seen=spans.get(group,(iso,iso))
                    spans[group]=(min(first_seen,iso),max(last_seen,iso))
                    oldest=min(oldest,iso) if oldest else iso
                    latest=max(latest,iso) if latest else iso
                except (TypeError,ValueError,AttributeError,KeyError,OverflowError):
                    invalid+=1
        except (OSError,EOFError,ValueError):
            unavailable+=1
    return {"days":sorted(days),"rows":rows,"invalid":invalid,"unavailable":unavailable,
            "oldest":oldest,"latest":latest,
            "groups":[{"event":e,"level":l,"feed":f,"status":s,"reason":r,"count":c,
                       "first":spans[(e,l,f,s,r)][0],"last":spans[(e,l,f,s,r)][1]}
                      for (e,l,f,s,r),c in sorted(counts.items(),key=lambda v:str(v[0]))]}

def audit_window(now,since=None,until=None,skew=0):
    until=now if until is None else until
    if type(until) is not int:
        raise ValueError("Invalid read-only audit window")
    floor=now-LOG_DAYS*DAY_SECONDS
    since=max(floor,until-LOG_DAYS*DAY_SECONDS) if since is None else since
    if (type(since) is not int or not floor-skew<=since<until<=now+skew
            or until-since>LOG_DAYS*DAY_SECONDS):
        raise ValueError("Invalid read-only audit window")
    return since,until

def audit(role,since=None,until=None):
    if role not in UNITS:
        raise ValueError("Unknown fixed role")
    now=int(datetime.now(timezone.utc).timestamp())
    since,until=audit_window(now,since,until,skew=CLOCK_SKEW_SECONDS)
    volume=os.statvfs("/")
    return {"role":role,"since":since,"until":until,
            "free_mib":volume.f_bavail*volume.f_frsize//(1024*1024),
            "units":[journal_review(unit,since,until) for unit in UNITS[role]],
            "gateway_listener":gateway_listener_state() if role=="arm" else None,
            "gateway_links":gateway_links() if role=="arm" else None,
            "wealth_file":wealth_file_review() if role=="edge" else None,
            "ferry_file":ferry_file_review(since,until) if role=="edge" else None}
