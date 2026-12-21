"""One-time migration of existing Oracle host to broker-only single-slot access.

Root-owned backup and proxy fence come before public activation. Never restore
owner access while a guest runtime could still be alive. No cloud resources
are created and no IBKR credential is submitted by the migration probe.
"""
import json
import os
import pwd
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import tenant_supervisor as reset

CONFIG=Path("/var/lib/rad-trader/config.json")
CADDY=Path("/etc/caddy/Caddyfile")
SERVICE=Path("/etc/systemd/system/rad-tenant-reset.service")
CONTROLLER=Path("/usr/local/sbin/rad-tenant-reset")
LOCAL="http://127.0.0.1:8787"
SLOT={"name":"primary","port":4001,"bridge":"/run/rad-gateway-login/control.sock"}
UNIT="""[Unit]
Description=Rad Trader dedicated broker session reset controller
After=network-online.target
[Service]
Type=simple
User=root
Group=rad-trader
RuntimeDirectory=rad-tenant-reset
RuntimeDirectoryMode=0750
UMask=0077
ExecStart=/usr/bin/python3 /usr/local/sbin/rad-tenant-reset
Restart=on-failure
RestartSec=10
[Install]
WantedBy=multi-user.target
"""
DROPIN="[Service]\nBindPaths=/var/lib/rad-ibgateway/tmp:/tmp\n"
def stage(name):print("tenant_activation: "+name,flush=True)
class ActivationError(RuntimeError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)
def atomic(path,data,mode=0o644,owner=None):
    if path.is_symlink():raise RuntimeError("Unexpected configuration symlink")
    fd,name=tempfile.mkstemp(dir=path.parent,prefix=".tenant-")
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.chmod(name,mode)
        if owner:os.chown(name,*owner)
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)
def proxy(host):
    if not re.fullmatch(r"rad-trader[.][0-9-]+[.]sslip[.]io",host):
        raise ValueError("Unexpected existing public host")
    return host+""" {
  handle /api/login {
    respond 405
  }
  handle /gateway/* {
    respond 403
  }
  handle {
    reverse_proxy 127.0.0.1:8787 {
      header_up -Tailscale-User-Login
      header_up -Tailscale-User-Name
    }
  }
}
"""
WEALTH_ROUTE_TEMPLATE = """  # BEGIN WEALTH AKAHU OWNER ONLY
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
WEALTH_ROUTE = WEALTH_ROUTE_TEMPLATE.replace("__ARM_SOURCE__", "10.250.251.1")

def exact_wealth_route(text):
    import ipaddress
    pattern=re.escape(WEALTH_ROUTE_TEMPLATE).replace(re.escape("__ARM_SOURCE__"),r"(?P<arm>[0-9.]+)")
    matches=list(re.finditer(pattern,text))
    if len(matches)!=1 or text.count("WEALTH AKAHU OWNER ONLY")!=2:
        raise ValueError("Unexpected Wealth route")
    arm=ipaddress.IPv4Address(matches[0].group("arm"))
    if not any(arm in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Unexpected Wealth source")
    return matches[0].group()


def proxy_fence_matches(actual,host):
    """Allow the exact Rad fence, optionally with the reviewed Ferry vhost.

    Never ignore arbitrary appended Caddy directives: global options, imports,
    duplicate hosts or altered proxy/authentication rules must fail closed.
    This is a read-only check; it never rewrites the shared Caddyfile.
    """
    # The exact owner-only Wealth subpath is separate from the broker. Only
    # that reviewed block may be removed when checking the existing fence.
    if b"WEALTH AKAHU OWNER ONLY" in actual:
        try:wealth=exact_wealth_route(actual.decode()).encode()
        except (ValueError,UnicodeError):return False
        expected=proxy(host).split("\n",1)[0].encode()+b"\n"+wealth
        if actual.count(wealth)!=1 or expected not in actual:return False
        actual=actual.replace(wealth,b"",1)
    desired=proxy(host).encode().strip()
    if actual.strip()==desired:return True
    # Ferry's installer derives its hostname from the same public IPv4 address
    # and appends a single isolated, explicitly delimited virtual host.
    ferry_host="ferry-"+host.removeprefix("rad-trader.")
    ferry=("# BEGIN FERRY EXPRESS ISOLATED VHOST\n"+ferry_host+""" {
  encode gzip
  handle /ferry-realtime {
    reverse_proxy 127.0.0.1:8095
  }
  handle {
    root * /opt/ferry-express/site
    file_server
  }
}
# END FERRY EXPRESS ISOLATED VHOST""").encode()
    # Match exact blocks, allowing only whitespace between/around them.
    if not actual.lstrip().startswith(desired):return False
    return actual.lstrip()[len(desired):].strip()==ferry

def api(path,origin,body=None,cookie=None,csrf=None,timeout=20):
    headers={"Origin":origin}
    if body is not None:headers["Content-Type"]="application/json"
    if cookie:headers["Cookie"]=cookie
    if csrf:headers["X-CSRF-Token"]=csrf
    req=Request(LOCAL+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
    try:
        with urlopen(req,timeout=timeout) as response:
            return response.status,response.headers,json.load(response)
    except HTTPError as exc:
        return exc.code,exc.headers,{}
def verify(origin):
    deadline=time.monotonic()+30
    while True:
        try:
            status,_,health=api("/health",origin)
            if status==200 and health.get("login_mode")=="broker":break
        except OSError:pass
        if time.monotonic()>=deadline:raise ActivationError("application_not_ready")
        time.sleep(1)
    for path in ("/api/session","/api/dashboard","/api/history","/api/events"):
        if api(path,origin)[0]!=401:raise ActivationError("anonymous_data_not_denied")
    if api("/api/login",origin,{"password":"synthetic-only"})[0]!=405:
        raise ActivationError("legacy_route_not_disabled")
    stage("fresh_slot_probe")
    status,headers,body=api("/api/start",origin,{},timeout=240)
    if status!=200:
        stage("fresh_slot_allocation_failed_"+str(status))
        raise ActivationError("fresh_slot_allocation_failed")
    cookie=headers["Set-Cookie"].split(";",1)[0];csrf=body["csrf"]
    try:
        status,_,body=api("/api/gateway-login/status",origin,cookie=cookie)
        if status!=200 or body.get("state")!="login_ready":raise ActivationError("native_login_unavailable")
        if api("/api/dashboard",origin,cookie=cookie)[0]!=409:raise ActivationError("asset_gate_failed")
        status,_,body=api("/api/history",origin,cookie=cookie)
        if status!=200 or body.get("portfolio"):raise ActivationError("history_gate_failed")
        if api("/api/proxy-auth",origin,cookie=cookie)[0]!=403:raise ActivationError("desktop_gate_failed")
        if api("/api/dashboard",origin)[0]!=401:raise ActivationError("visitor_gate_failed")
    finally:
        if api("/api/logout",origin,{},cookie,csrf,timeout=120)[0]!=200:
            raise ActivationError("probe_cleanup_failed")
    if api("/api/dashboard",origin,cookie=cookie)[0]!=401:raise ActivationError("probe_lease_not_revoked")
    reset.assert_closed()
def activate(revision):
    if os.geteuid()!=0 or not re.fullmatch(r"[0-9a-f]{40}",revision):raise ActivationError("invalid_activation")
    manifest=json.loads(Path("/opt/rad-trader/current/release.json").read_text())
    if manifest["revision"]!=revision:raise ActivationError("release_mismatch")
    if CONFIG.is_symlink() or CADDY.is_symlink():raise ActivationError("invalid_host_configuration")
    original=CONFIG.read_bytes();cfg=json.loads(original)
    origin=cfg["origin"]
    if not origin.startswith("https://"):raise ActivationError("https_required")
    desired=proxy(origin.removeprefix("https://")).encode()
    if cfg.get("tenant_slots")==[SLOT]:
        if not proxy_fence_matches(CADDY.read_bytes(),origin.removeprefix("https://")):raise ActivationError("proxy_fence_mismatch")
        stage("proxy_fence_verified")
        reset.run("/usr/bin/systemctl","is-active","--quiet","rad-tenant-reset.service")
        controller_source=Path(reset.__file__).read_bytes()
        resident_override=Path("/etc/systemd/system/rad-gateway-app.service.d/resident.conf")
        resident_unit=b"[Service]\nRestart=always\nRestartSec=15\n"
        if not resident_override.exists() or resident_override.read_bytes()!=resident_unit:
            atomic(resident_override,resident_unit)
            reset.run("/usr/bin/systemctl","daemon-reload")
        if cfg.get("resident_gateway") is not True:
            stage("activate_resident_gateway")
            # One-time migration invalidates old volatile leases. No guest is
            # allowed to inherit an already-authenticated runtime.
            reset.run("/usr/bin/systemctl","stop","rad-trader.service")
            atomic(CONTROLLER,controller_source,0o755)
            reset.run("/usr/bin/systemctl","restart","rad-tenant-reset.service")
            deadline=time.monotonic()+150
            while not reset.CONTROL.is_socket():
                if time.monotonic()>=deadline:raise ActivationError("resident_controller_unavailable")
                time.sleep(.5)
            cfg["resident_gateway"]=True
            owner=pwd.getpwnam("rad-trader")
            atomic(CONFIG,json.dumps(cfg).encode(),0o600,(owner.pw_uid,owner.pw_gid))
            reset.run("/usr/bin/systemctl","start","rad-trader.service")
        elif CONTROLLER.read_bytes()!=controller_source:
            # Controller's ensure() preserves the marked runtime and ownership.
            atomic(CONTROLLER,controller_source,0o755)
            reset.run("/usr/bin/systemctl","restart","rad-tenant-reset.service")
        stage("already_activated")
        return
    if "tenant_slots" in cfg or cfg.get("broker_kind")!="tws" or cfg.get("gateway_port")!=4001 or cfg.get("tailnet_user") is not None or cfg.get("live_enabled") is True:
        raise ActivationError("single_slot_mismatch")
    settings=Path("/opt/rad-ibgateway/gateway/.install4j/response.varfile")
    if "jtsConfigDir=/var/lib/rad-ibgateway/Jts" not in settings.read_text().splitlines():
        raise ActivationError("gateway_home_mismatch")
    old_caddy=CADDY.read_bytes()
    owner=pwd.getpwnam("rad-trader")
    overrides=[Path("/etc/systemd/system")/(unit+".d")/"tenant-isolation.conf" for unit in reset.UNITS]
    if any(path.exists() or path.is_symlink() for path in [SERVICE,CONTROLLER,*overrides]):
        raise ActivationError("previous_installation")
    archived=False
    try:
        stage("fence_and_stop")
        # Public owner-password and shared desktop paths are disabled first.
        atomic(CADDY,desired)
        reset.run("/usr/bin/caddy","validate","--adapter","caddyfile","--config",str(CADDY))
        reset.run("/usr/bin/systemctl","reload","caddy.service")
        reset.run("/usr/bin/systemctl","stop","rad-trader.service")
        reset.archive_owner();archived=True
        reset.run("/usr/bin/systemctl","disable",*reset.UNITS)
        stage("install_reset_controller")
        source=Path(reset.__file__).read_bytes()
        compile(source,"reviewed_tenant_supervisor","exec")
        atomic(CONTROLLER,source,0o755)
        atomic(SERVICE,UNIT.encode())
        for path in overrides:
            path.parent.mkdir(exist_ok=True)
            atomic(path,DROPIN.encode())
        reset.run("/usr/bin/systemctl","daemon-reload")
        reset.run("/usr/bin/systemctl","enable","--now","rad-tenant-reset.service")
        deadline=time.monotonic()+65
        while not reset.CONTROL.is_socket():
            if time.monotonic()>=deadline:raise ActivationError("controller_start_timeout")
            time.sleep(.5)
        cfg["tenant_slots"]=[SLOT]
        atomic(CONFIG,json.dumps(cfg).encode(),0o600,(owner.pw_uid,owner.pw_gid))
        reset.run("/usr/bin/systemctl","start","rad-trader.service")
        verify(origin)
        stage("broker_only_verified")
    except Exception as exc:
        stage("activation_failed_rollback_"+(exc.code if isinstance(exc,ActivationError) else type(exc).__name__))
        # Do not expose legacy routes unless every guest process is stopped and
        # the exact original home restored. A rollback failure stays fenced.
        reset.run("/usr/bin/systemctl","stop","rad-trader.service")
        if SERVICE.exists():
            reset.run("/usr/bin/systemctl","stop","rad-tenant-reset.service")
            reset.run("/usr/bin/systemctl","disable","rad-tenant-reset.service")
        if archived:
            reset.stop()
            reset.clear_home()
            os.replace(reset.ARCHIVE/"legacy-home",reset.HOME)
        for path in overrides:path.unlink(missing_ok=True)
        SERVICE.unlink(missing_ok=True);CONTROLLER.unlink(missing_ok=True)
        reset.run("/usr/bin/systemctl","daemon-reload")
        atomic(CONFIG,original,0o600,(owner.pw_uid,owner.pw_gid))
        for unit in reversed(reset.UNITS):
            reset.run("/usr/bin/systemctl","enable","--now",unit)
        reset.run("/usr/bin/systemctl","start","rad-trader.service")
        atomic(CADDY,old_caddy)
        reset.run("/usr/bin/systemctl","reload","caddy.service")
        stage("private_mode_restored")
        raise RuntimeError("Broker-only migration failed; original private mode restored") from None
if __name__=="__main__":
    import sys
    try:activate(sys.argv[1])
    except Exception as exc:
        print("tenant_activation_failed: "+(exc.code if isinstance(exc,ActivationError) else type(exc).__name__),flush=True)
        raise SystemExit(1)
