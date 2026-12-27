"""Owner-approved, fail-closed private deployment. This file never logs records."""
import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, Request
from zoneinfo import ZoneInfo

DATA = None
ALIASED = "10.250.251.1"
SERVICE = "wealth-akahu.service"
BASE = Path("/opt/wealth-akahu")
CADDY = Path("/etc/caddy/Caddyfile")
CRED = Path("/etc/wealth-akahu/credentials.env")
UNIT = Path("/etc/systemd/system") / SERVICE
START = "  # BEGIN WEALTH AKAHU OWNER ONLY"
END = "  # END WEALTH AKAHU OWNER ONLY"
ROUTE = """  # BEGIN WEALTH AKAHU OWNER ONLY
  handle_path /wealth-calculator/* {
    @wealth_outside not remote_ip __ARM_SOURCE__/32
    respond @wealth_outside 403
    reverse_proxy 127.0.0.1:8098 {
      header_up -Cookie
      header_up -Authorization
    }
  }
  # END WEALTH AKAHU OWNER ONLY
"""
stage = 21


def run(*args, timeout=20):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout)


def atomic(path, data, mode):
    if path.is_symlink():
        raise ValueError("Unsafe destination")
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".wealth-")
    try:
        with os.fdopen(descriptor, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), mode)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def private_source(value):
    source=ipaddress.IPv4Address(value)
    if not any(source in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Expected private ARM source")
    return str(source)


def config_with_route(original, host, arm=ALIASED):
    route=ROUTE.replace("__ARM_SOURCE__",private_source(arm))

    if START in original or END in original:
        if original.count(START) != 1 or original.count(END) != 1 or original.count(route) != 1:
            raise ValueError("Unexpected Wealth route")
        original = original.replace(route, "", 1)
    if "/wealth-calculator" in original:
        raise ValueError("Conflicting private route")
    header = re.compile(r"(?m)^\s*(?:https://)?" + re.escape(host) + r"\s*\{[^\S\n]*\n")
    matches = list(header.finditer(original))
    if len(matches) != 1:
        raise ValueError("Expected existing one HTTPS site")
    end = matches[0].end()
    return original[:end] + route + original[end:]


def tls_get(host, path, port=443, address=ALIASED, limit=3_000_000, timeout=30):
    with socket.create_connection((address, port), timeout=timeout) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
            tls.sendall(("GET " + path + " HTTP/1.1\r\nHost: " + host +
                         "\r\nSec-Fetch-Site: same-origin\r\nConnection: close\r\n\r\n").encode())
            response = http.client.HTTPResponse(tls)
            response.begin()
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("Response too large")
            return response.status, response.getheader("Content-Type",""), response.getheader("Cache-Control",""), data


def verify_expense_shell(get, version):
    """Accept the current HTML and its live immutable module/style entrypoints."""
    status, mime, cache, body = get("/expenses.html")
    if (status != 200 or "html" not in mime or "no-store" not in cache
            or b'expenseFilter' not in body or b'cashFlowPie' not in body
            or f'name="release" content="{version}"'.encode() not in body):
        raise ValueError("Expense shell is stale or unavailable")
    links = set(re.findall(rb'(?:src|href)="(\./assets/[0-9a-f]{12}/[^"]+\.(?:mjs|js|css))"', body))
    required = {f"./assets/{version}/{name}".encode() for name in ("expenses.mjs", "expenses.css", "styles.css")}
    if not required <= links or any(not name.startswith(f"./assets/{version}/".encode()) for name in links):
        raise ValueError("Expense shell release graph mismatch")
    # Check the entrypoints and every transitive module used by cashflow;
    # an HTML response alone cannot prove that the iOS page can initialize.
    for name in links | {f"./assets/{version}/{name}".encode() for name in
                        ("expense-model.mjs", "fx.mjs", "parameters.mjs", "plan.mjs", "d3-charts.mjs",
                         "chart-interaction.mjs", "model.mjs", "tax.mjs", "tax-data.mjs", "investment.mjs")}:
        status,mime,cache,data = get(name.decode()[1:])
        kind = "css" if name.endswith(b".css") else "javascript"
        if status != 200 or kind not in mime or "immutable" not in cache or not data:
            raise ValueError("Expense release dependency unavailable")


def verify_plan_response(status, mime, cache, body):
    """Read-only production gate. Never return or print personal plan values."""
    if status != 200 or "json" not in mime or "no-store" not in cache or len(body)>64*1024:
        raise ValueError("Private plan API unavailable")
    value=json.loads(body)
    if (set(value)!={"revision","settings","actuals"} or type(value["revision"]) is not int
            or value["revision"]<0 or not isinstance(value["actuals"],dict)
            or (value["revision"]==0)!=(value["settings"] is None)
            or (value["settings"] is not None and not isinstance(value["settings"],dict))):
        raise ValueError("Invalid private plan response")
    return value["revision"]


def verify_plan_version_response(status, mime, cache, body, revision):
    if status != 200 or "json" not in mime or "no-store" not in cache or len(body)>64*1024:
        raise ValueError("Private plan revision API unavailable")
    value=json.loads(body)
    if value == {"revision": revision, "unchanged": True} and type(value["revision"]) is int and value["unchanged"] is True:
        return None
    newer=verify_plan_response(status,mime,cache,body)
    if newer == revision:
        raise ValueError("Private plan API did not return a lightweight revision")
    return newer


def existing_health(host, address="127.0.0.1"):
    suffix = host.removeprefix("rad-trader.")
    status, _, _, _ = tls_get(host, "/api/dashboard", address=address)
    if status not in (401, 403):
        raise ValueError("Existing broker auth changed")
    status, _, _, body = tls_get("ferry-" + suffix, "/", address=address, limit=100_000)
    if status != 200 or b"Ferry Express" not in body:
        raise ValueError("Existing Ferry unavailable")


def verify_report(status, mime, cache, body, year, require_cash=False):
    if status != 200 or "json" not in mime or "no-store" not in cache:
        raise ValueError("Expected uncached private report")
    report = json.loads(body)
    if report.get("year") != year or not isinstance(report.get("accounts"), int) or report["accounts"] < 1:
        raise ValueError("Akahu not connected")
    if not isinstance(report.get("transactionAccounts"), int) or report["transactionAccounts"] < 1:
        raise ValueError("No transaction-capable connections")
    if "cacheMode" in report or "historicalThrough" in report:
        mode, through = report.get("cacheMode"), report.get("historicalThrough")
        if mode not in ("full","incremental","archive"):
            raise ValueError("Unexpected history cache mode")
        if through is not None and (not isinstance(through,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",through) or not through.startswith(str(year)+"-")):
            raise ValueError("Unexpected history coverage")
        if mode=="archive" and through!=f"{year}-12-31":
            raise ValueError("Incomplete archive")
    if "cardAccounts" in report:
        cards=report["cardAccounts"]
        if (not isinstance(cards,dict) or set(cards)!={"amex","platinum","unclassifiedWestpac"}
            or any(type(v) is not int or v < 0 or v > report["transactionAccounts"] for v in cards.values())
            or sum(cards.values()) > report["transactionAccounts"]):
            raise ValueError("Unexpected private card account summary")
    if not report.get("items") or not isinstance(report["items"], list):
        raise ValueError("No actual transactions to validate")
    item_fields = {"date", "category", "group", "merchant", "amount", "currency", "refund"}
    for row in report["items"]:
        optional_fields = {"card", "sourceBank", "loanEvidence"}
        if not isinstance(row, dict) or not item_fields <= set(row) <= item_fields | optional_fields:
            raise ValueError("Unexpected private report schema")
        # Ordinary purchases may include a bounded card category. Excluded
        # transfers and financing rows retain the original schema.
        if "card" in row and row["card"] not in ("", "amex", "platinum"):
            raise ValueError("Unexpected private card category")
        if "sourceBank" in row and row["sourceBank"] not in (
            "westpac","anz","wise","amex","asb","bnz","kiwibank","tsb","hsbc"):
            raise ValueError("Unexpected private source institution")
        if "loanEvidence" in row and row["loanEvidence"] not in (
            "loan_reference","linked_loan","explicit_loan","own_transfer","unverified"):
            raise ValueError("Unexpected private loan evidence")
    if "incomeItems" in report:
        incoming=report["incomeItems"]
        if not isinstance(incoming,list):
            raise ValueError("Unexpected income details")
        for row in incoming:
            required={"date","category","merchant","amount","currency"}
            if not isinstance(row,dict) or not required<=set(row)<=required|{"sourceBank"} or row["category"] not in {"salary","rent","other_in","broker_out","bond_in","recurring_in"} or not isinstance(row["amount"],(float,int)) or row["amount"]<=0:
                raise ValueError("Unexpected income detail schema")
            if "sourceBank" in row and row["sourceBank"] not in ("westpac","anz","wise","amex","asb","bnz","kiwibank","tsb","hsbc"):
                raise ValueError("Unexpected income source institution")
    if require_cash:
        cash = report.get("cashFlows")
        kinds = {"salary","rent","other_in","broker_out","bond_in","recurring_in","transfer_in","spend","invest",
                 "loan","tax","unknown_out","transfer_out"}
        if not isinstance(cash,list) or not cash:
            raise ValueError("No actual cash flow")
        for row in cash:
            if set(row) != {"date","category","amount","currency"} or row["category"] not in kinds or not isinstance(row["amount"],(int,float)):
                raise ValueError("Unexpected cash flow schema")


def preflight(host, arm):
    if os.geteuid() != 0:
        raise ValueError("Privileged operator required")
    # The selected host is the existing Caddy edge, not the ARM WARP alias.
    # Require the previously installed edge firewall and confirm its exact
    # ingress exception for ARM. No firewall rules or listener ports change.
    run("systemctl","is-active","--quiet","caddy.service")
    run("systemctl","is-active","--quiet","oracle-private-ingress.service")
    run("/usr/sbin/iptables","-w","5","-C","ORACLE_PRIVATE_EDGE","-s",private_source(arm)+"/32",
        "-p","tcp","-m","multiport","--dports","22,443","-j","RETURN")
    run("/usr/sbin/iptables","-w","5","-C","ORACLE_PRIVATE_EDGE","-j","DROP")
    if b"-j ORACLE_PRIVATE_EDGE" not in run("/usr/sbin/iptables","-S","INPUT"):
        raise ValueError("Private edge fence not attached")
    mem=Path("/proc/meminfo").read_text()
    available=re.search(r"(?m)^MemAvailable:\s+(\d+) kB",mem)
    if not available or int(available.group(1))<100_000:
        raise ValueError("Insufficient available edge memory")
    existing_health(host)
    original = CADDY.read_bytes()
    candidate = config_with_route(original.decode(), host, arm).encode()
    return original, candidate


PENDING=BASE / ".pending.json"

def write_pending(original,candidate,saved,old_link,was_active):
    state={"original":base64.b64encode(original).decode(),"candidate":base64.b64encode(candidate).decode(),
           "saved":{str(p):None if old is None else [base64.b64encode(old[0]).decode(),old[1]] for p,old in saved.items()},
           "site":old_link,"active":was_active}
    atomic(PENDING,json.dumps(state).encode(),0o600)


def rollback_pending():
    if not PENDING.is_file() or PENDING.is_symlink():
        raise ValueError("No safe rollback state")
    state=json.loads(PENDING.read_text())
    original,candidate=(base64.b64decode(state[key]) for key in ("original","candidate"))
    current=CADDY.read_bytes()
    if current not in (original,candidate):
        raise ValueError("Concurrent proxy change; refuse overwrite")
    if current!=original:
        atomic(CADDY,original,0o644)
        run("systemctl","reload","caddy")
    subprocess.run(["systemctl","stop",SERVICE],capture_output=True,check=False)
    allowed={str(CRED),str(BASE/"expense_service.py"),str(UNIT)}
    if set(state["saved"])!=allowed:
        raise ValueError("Invalid rollback paths")
    for name,old in state["saved"].items():
        p=Path(name)
        if old is None:p.unlink(missing_ok=True)
        else:atomic(p,base64.b64decode(old[0]),old[1])
    site=BASE/"site"
    if site.exists() and not site.is_symlink():
        raise ValueError("Unsafe rollback site")
    site.unlink(missing_ok=True)
    if state["site"]:site.symlink_to(state["site"])
    run("systemctl","daemon-reload")
    if state["active"]:run("systemctl","restart",SERVICE)
    PENDING.unlink()


def confirm_pending():
    if not PENDING.is_file() or PENDING.is_symlink():
        raise ValueError("No pending release")
    run("systemctl","enable",SERVICE)
    PENDING.unlink()


def deploy(data):
    global stage
    stage = 22
    host, version = data["host"], data["version"]
    arm=private_source(data["arm"])
    if not re.fullmatch(r"rad-trader\.[0-9-]+\.sslip\.io", host) or not re.fullmatch(r"[0-9a-f]{12}",version):
        raise ValueError("Unexpected release or host")
    if not re.fullmatch(r"app_token_[a-zA-Z0-9]+", data["app"]) or not re.fullmatch(r"user_token_[a-zA-Z0-9]+", data["user"]):
        raise ValueError("Missing Akahu secrets")
    original, candidate = preflight(host,arm)
    stage = 23
    BASE.mkdir(mode=0o755,exist_ok=True)
    if BASE.is_symlink() or BASE.stat().st_uid != 0:
        raise ValueError("Unsafe installation root")
    releases = BASE / "releases"
    releases.mkdir(mode=0o755,exist_ok=True)
    if releases.is_symlink():
        raise ValueError("Unsafe releases")
    release = releases / version
    if release.exists():
        if release.is_symlink() or not release.is_dir():
            raise ValueError("Unsafe release")
        for name, content in data["files"].items():
            path = release / name
            if path.is_symlink() or path.read_bytes() != base64.b64decode(content):
                raise ValueError("Existing version differs")
    else:
        with tempfile.TemporaryDirectory(dir=releases,prefix=".candidate-") as folder:
            pending = Path(folder) / "site"
            pending.mkdir(mode=0o755)
            for name, content in data["files"].items():
                path = Path(name)
                if path.is_absolute() or ".." in path.parts or any(p.startswith(".") for p in path.parts):
                    raise ValueError("Unsafe release path")
                target = pending / path
                target.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
                target.write_bytes(base64.b64decode(content))
                target.chmod(0o644)
            pending.rename(release)
    site = BASE / "site"
    if site.exists() and not site.is_symlink():
        raise ValueError("Unexpected prior site")
    old_link = os.readlink(site) if site.is_symlink() else None
    source = BASE / "expense_service.py"
    raw_rents=data.get("rent_rules","")
    if not isinstance(raw_rents,str) or not re.fullmatch(r"[A-Za-z0-9+/=]{0,12000}",raw_rents):
        raise ValueError("Invalid private rental configuration format")
    raw_refs = data.get("mortgage_refs","")
    if not isinstance(raw_refs,str) or not re.fullmatch(r"[0-9, -]{0,600}",raw_refs):
        raise ValueError("Invalid private mortgage reference format")
    budget_discord = data.get("budget_discord","")
    if not isinstance(budget_discord,str) or (budget_discord and not re.fullmatch(r"https://(?:discord\.com|discordapp\.com)/api/webhooks/[0-9]{1,32}/[A-Za-z0-9._-]{20,256}",budget_discord)):
        raise ValueError("Invalid private budget notification configuration")
    # Limit this optional configuration to numeric bank references; it is
    # only written in the root-only environment file, never release assets.
    CRED.parent.mkdir(mode=0o700,exist_ok=True)
    if CRED.parent.is_symlink():
        raise ValueError("Unsafe credentials")
    for p in (CRED, source, UNIT, CADDY):
        if p.is_symlink():
            raise ValueError("Unexpected symlink")
    saved = {p: (p.read_bytes(), p.stat().st_mode & 0o777) if p.exists() else None for p in (CRED,source,UNIT)}
    was_active = subprocess.run(["systemctl","is-active","--quiet",SERVICE],check=False).returncode == 0
    if PENDING.exists() or PENDING.is_symlink():raise ValueError("Resolve pending private deployment first")
    write_pending(original,candidate,saved,old_link,was_active)
    year=datetime.now(ZoneInfo("Pacific/Auckland")).year
    try:
        stage=24
        atomic(source,base64.b64decode(data["service"]),0o644)
        atomic(UNIT,base64.b64decode(data["unit"]),0o644)
        atomic(CRED,("AKAHU_APP_TOKEN="+data["app"]+"\nAKAHU_USER_TOKEN="+data["user"]+
                     "\nAKAHU_MORTGAGE_REFS="+raw_refs+"\nAKAHU_RENT_RULES="+raw_rents+"\nWEALTH_PRIVATE_ORIGIN=https://"+host+"\nWEALTH_BUDGET_DISCORD_URL="+budget_discord+"\n").encode(),0o600)
        temporary=BASE / ".new-site"
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(release)
        os.replace(temporary,site)
        run("systemctl","daemon-reload")
        run("systemctl","restart",SERVICE)
        stage=25
        local=build_opener(ProxyHandler({}))
        for _ in range(20):
            try:
                with local.open("http://127.0.0.1:8098/index.html",timeout=2) as r:
                    if r.status==200:break
            except OSError: time.sleep(1)
        else:raise ValueError("Wealth process did not become ready")
        def local_get(path, headers=None):
            request=Request("http://127.0.0.1:8098"+path,headers=headers or {})
            with local.open(request,timeout=10) as response:
                return response.status,response.headers.get("Content-Type",""),response.headers.get("Cache-Control",""),response.read(3_000_001)
        verify_expense_shell(local_get,version)
        revision=verify_plan_response(*local_get("/api/plan"))
        # An owner may legitimately edit during rollout. Retry a changed
        # revision without writing or logging any private financial values.
        for _ in range(3):
            newer=verify_plan_version_response(*local_get("/api/plan",{"X-Wealth-Plan-Known-Revision":str(revision)}),revision)
            if newer is None:break
            revision=newer
        else:raise ValueError("Private plan revision changed during acceptance")
        # The private diagnostics cap is 1.875 MiB raw over 15 days, plus
        # the capped plan database and rollback journal. No paid storage.
        volume=os.statvfs("/var/lib/wealth-akahu")
        if volume.f_bavail*volume.f_frsize < 32*1024*1024:
            raise ValueError("Insufficient existing disk headroom for plan and diagnostics")
        logs=Path("/var/lib/wealth-akahu/diagnostics")
        if logs.is_symlink() or not logs.is_dir() or logs.stat().st_mode & 0o077:
            raise ValueError("Unsafe private diagnostic directory")
        # Verify a recent startup log even if UTC midnight fell during the
        # deploy. Never read real requests or transaction data for acceptance.
        current=[p for p in logs.glob("events-*.jsonl") if re.fullmatch(r"events-\d{4}-\d{2}-\d{2}\.jsonl",p.name)
                 and not p.is_symlink() and p.is_file() and time.time()-p.stat().st_mtime<180]
        if not current or any(p.stat().st_mode & 0o077 for p in current):
            raise ValueError("Private diagnostic file missing or unsafe")
        if any(not 0<p.stat().st_size<=128*1024 for p in current):
            raise ValueError("Private diagnostic storage outside daily budget")
        cutoff=(datetime.now(timezone.utc).date()-timedelta(days=14)).isoformat()
        for p in logs.iterdir():
            match=re.fullmatch(r"events-(\d{4}-\d{2}-\d{2})\.jsonl(?:\.gz)?",p.name)
            if match and (p.is_symlink() or not p.is_file() or match.group(1)<cutoff):
                raise ValueError("Private diagnostic retention or file safety check failed")
        memory=run("systemctl","show",SERVICE,"--property=MemoryCurrent","--value").strip()
        if not memory.isdigit() or int(memory)>152*1024*1024:
            raise ValueError("Insufficient existing service memory headroom")
        if old_link:
            previous=(BASE / old_link).resolve()
            if previous.parent != releases or not re.fullmatch(r"[0-9a-f]{12}",previous.name):
                raise ValueError("Unexpected previous static release")
            if previous != release:
                # Old installed PWA/HTML still references these immutable URLs.
                for asset in (previous/"assets"/previous.name).iterdir():
                    if not re.fullmatch(r"[a-zA-Z0-9_.-]+\.(?:mjs|js|css)",asset.name) or not asset.is_file():
                        continue
                    status,mime,cache,body=local_get(f"/assets/{previous.name}/{asset.name}")
                    if status!=200 or "immutable" not in cache or body!=asset.read_bytes():
                        raise ValueError("Previous release asset no longer served")
        bind=run("/usr/bin/ss","-Hln","-t","sport = :8098").decode().splitlines()
        if not bind or any(line.split()[3]!="127.0.0.1:8098" for line in bind):
            raise ValueError("Unexpected service listener")
        stage=26
        with local.open(f"http://127.0.0.1:8098/api/expenses?year={year}",timeout=100) as r:
            verify_report(r.status,r.headers["Content-Type"],r.headers["Cache-Control"],r.read(3_000_001),year,require_cash=True)
        stage=27
        if CADDY.read_bytes()!=original:
            raise ValueError("Concurrent proxy change")
        if candidate!=original:
            with tempfile.NamedTemporaryFile(dir=CADDY.parent,prefix=".wealth-caddy-",delete=False) as f:
                config_path=Path(f.name);f.write(candidate)
            try:
                run("caddy","validate","--adapter","caddyfile","--config",str(config_path))
                atomic(CADDY,candidate,0o644)
                stage=29
                run("systemctl","reload","caddy")
            finally:
                config_path.unlink(missing_ok=True)
        stage=28
        existing_health(host)
        # The edge itself and the ordinary CI HTTPS relay must not be able to
        # retrieve private reports through the Caddy route. Only ARM is allowed.
        status,mime,_,body=tls_get(host,f"/wealth-calculator/api/expenses?year={year}",address="127.0.0.1")
        if status!=403:
            raise ValueError("Expected denial outside ARM tunnel")
        if tls_get(host,"/wealth-calculator/api/plan",address="127.0.0.1")[0]!=403:
            raise ValueError("Private plan exposed outside ARM tunnel")
        try:
            status,mime,_,body=tls_get(host,f"/wealth-calculator/api/expenses?year={year}",17443,"127.0.0.1")
        except (ConnectionRefusedError,TimeoutError):
            pass
        else:
            if status==200 and ("json" in mime or b'"transactionAccounts"' in body):
                raise ValueError("Private expenses accessible through CI-only relay")
        try:
            status,mime,_,_=tls_get(host,"/wealth-calculator/api/plan",17443,"127.0.0.1")
        except (ConnectionRefusedError,TimeoutError):
            pass
        else:
            if status==200 and "json" in mime:
                raise ValueError("Private plan accessible through CI-only relay")
        # Runner must next verify the actual private ARM TLS relay, and either
        # confirm or roll back the root-only pending state.
    except Exception:
        rollback_pending()
        raise


if __name__=="__main__" and DATA is not None:
    try:
        phase=DATA.get("phase","install")
        if phase=="rollback":rollback_pending()
        elif phase=="confirm":confirm_pending()
        elif phase=="install":deploy(DATA)
        else:raise ValueError("Unknown phase")
    except Exception:
        raise SystemExit(stage) from None
