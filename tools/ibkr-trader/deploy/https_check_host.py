"""One-time owner-authorized HTTPS-only CI route. No public listener or SSH policy change."""
import base64
import fcntl
import http.client
import ipaddress
import json
import os
from pathlib import Path
import pwd
import grp
import re
import socket
import ssl
import stat
import subprocess
import tempfile

CADDY = Path("/etc/caddy/Caddyfile")
CURRENT = Path("/opt/rad-trader/current/release.json")
DEPLOY_KEYS = Path("/var/lib/rad-deploy/.ssh/authorized_keys")
HOME = Path("/var/lib/rad-check")
RELAY = Path("/usr/local/libexec/rad-trader-https-relay.py")
PORT = 17443
START = "# BEGIN RAD TRADER CI HTTPS ONLY"
END = "# END RAD TRADER CI HTTPS ONLY"
ACCOUNT = "rad-check"
SHELL = "/bin/sh"

class SetupFailure(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__("Private HTTPS setup failed")
CADDY_BIN = "/usr/bin/caddy"


def hostname(address):
    ip = ipaddress.IPv4Address(address)
    if not ip.is_global:
        raise ValueError("Expected production TLS name")
    return "rad-trader." + str(ip).replace(".", "-") + ".sslip.io"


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


def site_block(original, host):
    # Copy the actual host's broker-only routes, including the existing
    # private backend destination. The TLS ingress may be a separate host.
    # Privacy: never copy the personal expenses route onto the CI relay.
    if "WEALTH AKAHU OWNER ONLY" in original:
        original=original.replace(exact_wealth_route(original),"",1)
    lines=original.splitlines()
    header=re.compile(r"^\s*(?:https://)?"+re.escape(host)+r"\s*\{\s*$")
    starts=[i for i,line in enumerate(lines) if header.fullmatch(line)]
    if len(starts)!=1:
        raise ValueError("Expected one existing Rad Trader vhost")
    depth=1;body=[]
    for line in lines[starts[0]+1:]:
        next_depth=depth+line.count("{")-line.count("}")
        if next_depth==0:
            if line.strip()!="}":raise ValueError("Unexpected vhost boundary")
            return (START+"\nhttps://"+host+":"+str(PORT)+" {\n"
                    +"  bind 127.0.0.1\n"+"\n".join(body)+"\n}\n"+END+"\n")
        if next_depth<1:raise ValueError("Invalid vhost nesting")
        if not (depth==1 and re.match(r"^\s*bind(?:\s|$)",line)):
            body.append(line)
        depth=next_depth
    raise ValueError("Unclosed Rad Trader vhost")


def candidate_config(original, host):
    block = site_block(original,host)
    if START in original or END in original:
        if original.count(START) != 1 or original.count(END) != 1 or block.strip() not in original:
            raise ValueError("Existing CI listener differs; refuse overwrite")
        return original
    return original.rstrip() + "\n\n" + block


def servers(config):
    return list(config["apps"]["http"]["servers"].values())


def for_host(server, host):
    return [route for route in server.get("routes", [])
            if any(m.get("host") == [host] for m in route.get("match", []))]


def canonical_route(value, candidate_path=None, original_path=None):
    # Adapt assigns fresh group IDs as site blocks are ordered; preserve their
    # equality relationships rather than their generated labels. Caddy also
    # adds the input config filename to file_server.hide automatically.
    groups={}
    def normalize(item):
        if isinstance(item,list):
            return [normalize(v) for v in item]
        if not isinstance(item,dict):
            return item
        result={}
        for key,val in sorted(item.items()):
            if key=="group" and isinstance(val,str) and re.fullmatch(r"group[0-9]+",val):
                result[key]=groups.setdefault(val,"group"+str(len(groups)))
            elif key=="hide" and isinstance(val,list) and candidate_path is not None:
                result[key]=[str(original_path) if v==str(candidate_path) else v for v in val]
            else:result[key]=normalize(val)
        return result
    return normalize(value)


def broker_only_route(route):
    # The source config has already been checked against the exact private
    # Wealth block. Remove only that path from the expected CI route; the
    # new relay must have no corresponding route. Preserve other matches.
    import copy
    result=copy.deepcopy(route)
    found=0
    for handler in result.get("handle",[]):
        rules=handler.get("routes",[])
        for rule in list(rules):
            if rule.get("match")==[{"path":["/wealth-calculator/*"]}]:
                if "127.0.0.1:8098" not in json.dumps(rule) or found:
                    raise ValueError("Unexpected private expense route")
                found+=1
                rules.remove(rule)
    return result

def verify_adaptation(before, after, host, candidate_path=None, original_path=None):
    """Prove no other site or route changed and the new listener is loopback-only."""
    old = servers(before)
    incoming = servers(after)
    checks = [s for s in incoming if s.get("listen") == [f"127.0.0.1:{PORT}"]]
    if len(checks) != 1:
        raise ValueError("Expected one loopback-only CI listener")
    check = checks[0]
    rest = [s for s in incoming if s is not check]
    original = [s for s in old if s.get("listen") != [f"127.0.0.1:{PORT}"]]
    previous = sorted(json.dumps(canonical_route(v),sort_keys=True) for v in original)
    current = sorted(json.dumps(canonical_route(v,candidate_path,original_path),sort_keys=True) for v in rest)
    if previous != current:
        raise ValueError("Existing HTTPS servers would change")
    routes = check.get("routes", [])
    reviewed = [r for s in original for r in for_host(s, host)]
    if len(routes) != 1 or len(reviewed) != 1 or canonical_route(routes[0]) != canonical_route(broker_only_route(reviewed[0])):
        raise ValueError("CI vhost differs from the actual broker-only route")


def run(*args, input=None, timeout=30):
    return subprocess.check_output(args, input=input, timeout=timeout, stderr=subprocess.DEVNULL)


def adapted(path):
    return json.loads(run(CADDY_BIN, "adapt", "--adapter", "caddyfile", "--config", str(path)))


def atomic(path, content, mode, owner=None):
    if path.is_symlink():
        raise ValueError("Unexpected symbolic link")
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".rad-check-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content);stream.flush();os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
            if owner is not None:os.fchown(stream.fileno(), *owner)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def request(host, port, path, *, address="127.0.0.1", http_host=None):
    with socket.create_connection((address, port), timeout=8) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as channel:
            channel.sendall(f"GET {path} HTTP/1.1\r\nHost: {http_host or host}\r\nConnection: close\r\n\r\n".encode("ascii"))
            response = http.client.HTTPResponse(channel)
            response.begin()
            return response.status, response.read(4096), response.getheader("X-Rad-Release")


def verify_live(host, original_address, revision):
    for address,port in ((original_address,443),("127.0.0.1",PORT)):
        status,body,release=request(host,port,"/health",address=address)
        data=json.loads(body)
        if status!=200 or data.get("service")!="rad-trader" or data.get("login_mode")!="broker" or release!=revision:
            raise ValueError("Expected tested Rad Trader HTTPS release")
        for path in ("/api/dashboard","/api/history","/api/session"):
            if request(host,port,path,address=address)[0]!=401:
                raise ValueError("Anonymous brokerage endpoint not denied")
        if request(host,port,"/gateway/vnc.html",address=address)[0]!=403:
            raise ValueError("Protected native Gateway route not denied")
    ferry="ferry-"+host.removeprefix("rad-trader.")
    wrong_status,wrong_body,_=request(host,PORT,"/",http_host=ferry)
    if wrong_status not in (400,404,421) and (wrong_status!=200 or wrong_body):
        raise ValueError("CI listener reaches another vhost")


def configure_caddy(host,address,revision):
    if not CADDY.is_file() or CADDY.is_symlink():
        raise ValueError("Expected existing Caddy configuration")
    raw = CADDY.read_bytes()
    updated = candidate_config(raw.decode(), host).encode()
    info = CADDY.stat()
    fd,name=tempfile.mkstemp(dir=CADDY.parent,prefix=".rad-check-caddy-")
    trial=Path(name)
    try:
        with os.fdopen(fd,"wb") as stream:stream.write(updated)
        verify_adaptation(adapted(CADDY), adapted(trial), host, trial, CADDY)
        run(CADDY_BIN, "validate", "--adapter", "caddyfile", "--config", str(trial))
    finally:trial.unlink(missing_ok=True)
    if updated == raw:
        verify_live(host,address,revision)
        return None
    atomic(CADDY, updated, stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid))
    try:
        run("/usr/bin/systemctl", "reload", "caddy", timeout=60)
        verify_live(host,address,revision)
    except Exception:
        atomic(CADDY, raw, stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid))
        run("/usr/bin/systemctl", "reload", "caddy", timeout=60)
        raise
    return raw, stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid)


def existing_key(public, authorized):
    fields = public.strip().split()
    if len(fields) != 2 or fields[0] not in ("ssh-ed25519", "ssh-rsa") or not re.fullmatch(r"[A-Za-z0-9+/=]+", fields[1]):
        raise ValueError("Invalid CI public key")
    if not any(any(parts[i:i+2]==fields for i in range(len(parts)-1))
               for parts in map(str.split,authorized.splitlines())):
        raise ValueError("Not the existing deploy identity")
    return " ".join(fields)


def key_line(key):
    # restrict disables ALL forwarding, PTY, agent, X11 and user rc.
    return f'restrict,command="/usr/bin/python3 -I {RELAY}" {key}\n'


def install_account(key, relay_bytes):
    try:
        user = pwd.getpwnam(ACCOUNT)
    except KeyError:
        run("/usr/sbin/useradd", "--system", "--no-create-home", "--user-group",
            "--home-dir", str(HOME), "--shell", SHELL, "--password", "*", ACCOUNT)
        user = pwd.getpwnam(ACCOUNT)
    if user.pw_uid < 1 or user.pw_dir != str(HOME) or user.pw_shell != SHELL or grp.getgrgid(user.pw_gid).gr_name != ACCOUNT:
        raise ValueError("Unexpected existing check account")
    # A locked crypt password and one dedicated group only. The SSH key
    # cannot request a shell or port forwarding, even if it is copied.
    shadow=[line.split(":")[1] for line in Path("/etc/shadow").read_text().splitlines() if line.startswith(ACCOUNT+":")]
    if shadow != ["*"] or set(run("/usr/bin/id", "-nG", ACCOUNT).decode().split()) != {ACCOUNT}:
        raise ValueError("Check account has additional groups")
    for path in (HOME, HOME/".ssh"):
        if path.is_symlink():
            raise ValueError("Unexpected home path")
        path.mkdir(mode=0o755, exist_ok=True)
        if path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
            raise ValueError("Expected root-owned check account home")
    destination = HOME/".ssh/authorized_keys"
    if destination.exists() and (destination.is_symlink() or destination.read_text() != key_line(key)):
        raise ValueError("Unexpected existing authorization")
    RELAY.parent.mkdir(mode=0o755, exist_ok=True)
    if RELAY.parent.is_symlink() or RELAY.parent.stat().st_uid != 0 or RELAY.parent.stat().st_mode & 0o022:
        raise ValueError("Unexpected relay directory")
    compile(relay_bytes, "reviewed_https_check_relay", "exec")
    atomic(RELAY, relay_bytes, 0o644, (0, 0))
    # Authorize only after the loopback TLS fence and relay are verified.
    atomic(destination, key_line(key).encode(), 0o644, (0, 0))


def install(revision, public_host, key, relay, target, edge):
    if os.geteuid()!=0 or not re.fullmatch(r"[0-9a-f]{40}",revision) or type(edge) is not bool:
        raise ValueError("Requires tested deployed release and approved maintenance")
    if edge:
        peer=ipaddress.IPv4Address(target)
        if not any(peer in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
            raise ValueError("Expected the existing private backend")
        route=json.loads(run("/usr/sbin/ip","-j","-4","route","get",str(peer)))
        address=str(ipaddress.IPv4Address(route[0]["prefsrc"]))
        if address==str(peer):raise ValueError("Unexpected ingress source")
        keys_path=Path(pwd.getpwnam("rad-jump").pw_dir)/".ssh/authorized_keys"
    else:
        if json.loads(CURRENT.read_text())["revision"]!=revision:raise ValueError("Deployed revision changed")
        address="10.250.251.1";keys_path=DEPLOY_KEYS
    normalized=existing_key(key,keys_path.read_text())
    raw = base64.b64decode(relay, validate=True)
    if len(raw) > 16000:
        raise ValueError("Unexpected relay payload")
    with open("/run/lock/rad-trader-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            rollback = configure_caddy(hostname(public_host),address,revision)
        except Exception:
            raise SetupFailure(31) from None
        try:
            install_account(normalized, raw)
        except Exception:
            if rollback is not None:
                atomic(CADDY, *rollback)
                run("/usr/bin/systemctl", "reload", "caddy", timeout=60)
            raise SetupFailure(32) from None


if __name__ == "__main__":
    import sys
    try:
        install(**json.load(sys.stdin))
    except SetupFailure as error:
        raise SystemExit(error.code) from None
    except Exception:
        raise SystemExit(30) from None
