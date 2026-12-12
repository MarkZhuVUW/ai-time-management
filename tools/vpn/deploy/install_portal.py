"""Root-only deployment on the already verified dedicated VPN host."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlsplit
try:
    from release_verify import stage,verify
except ModuleNotFoundError:
    from control.release import stage,verify

BASE=Path("/opt/vpn")
DATA=Path("/var/lib/vpn")
ETC=Path("/etc/vpn")

def command(args,**kwargs):
    r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=kwargs.pop("timeout",180),**kwargs)
    if r.returncode:raise RuntimeError("Installation command failed: "+str(args[0]))
    return r.stdout.decode().strip()

def put(path,text,mode=0o644):
    path=Path(path);temporary=path.with_name(path.name+".vpn-new")
    with temporary.open("w") as f:
        os.fchmod(f.fileno(),mode);f.write(text);f.flush();os.fsync(f.fileno())
    os.replace(temporary,path)

def settings(value):
    if not isinstance(value,dict) or set(value)!={"revision","archive_sha256","qr_sha256","public_ip","origin","admin_token"}:raise ValueError("Invalid deployment settings")
    for name,size in (("revision",40),("archive_sha256",64),("qr_sha256",64)):
        if not isinstance(value[name],str) or not re.fullmatch("[0-9a-f]{"+str(size)+"}",value[name]):raise ValueError("Invalid deployment digest")
    address=ipaddress.IPv4Address(value["public_ip"])
    if not address.is_global:raise ValueError("Public IPv4 required")
    if value["origin"]!="https://vpn-"+str(address).replace(".","-")+".sslip.io":raise ValueError("Unexpected portal origin")
    token=value["admin_token"]
    if not isinstance(token,str) or (token and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",token)):raise ValueError("Invalid administrator secret format")
    return value

def secure(directory):
    p=Path(directory)
    if p.is_symlink() or not p.is_dir() or p.stat().st_uid!=0 or p.stat().st_mode&0o022:raise ValueError("Unsafe deployment directory")

def gateway_header(original):
    if not original.lstrip().startswith("[Interface]") or "PrivateKey" not in original:raise ValueError("Existing gateway identity missing")
    header=original.split("[Peer]",1)[0]
    for verb in ("I","D"):
        prefix="iptables -"+verb+" INPUT "+("1 " if verb=="I" else "")+"-i %i -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT; "
        header=header.replace(prefix,"")
    return header.rstrip()+"\n"

def caddy(origin):
    return urlsplit(origin).hostname+" {\n  request_body {\n    max_size 1MB\n  }\n  header Strict-Transport-Security \"max-age=31536000\"\n  reverse_proxy 127.0.0.1:8787\n}\n"

def install(work):
    if os.geteuid()!=0:raise RuntimeError("Root installation required")
    work=Path(work).resolve();s=settings(json.loads((work/"settings.json").read_text()))
    if work!=Path("/tmp")/("vpn-incoming-"+s["revision"]):raise ValueError("Unexpected incoming path")
    archive=work/"release.zip";qr=work/"qrcode.js"
    manifest,payload=verify(archive,s["archive_sha256"])
    if manifest["revision"]!=s["revision"]:raise ValueError("Source revision mismatch")
    if qr.is_symlink() or not qr.is_file() or qr.stat().st_size>200000 or hashlib.sha256(qr.read_bytes()).hexdigest()!=s["qr_sha256"]:raise ValueError("QR runtime mismatch")
    path=Path("/etc/wireguard/wg0.conf");secure(path.parent)
    if path.is_symlink() or path.stat().st_uid!=0 or path.stat().st_mode&0o077:raise ValueError("Unsafe gateway configuration")
    header=gateway_header(path.read_text())
    pub=command(["/usr/bin/wg","show","wg0","public-key"])
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}=",pub):raise ValueError("Gateway identity missing")
    if not (DATA/"control.sqlite3").exists() and command(["/usr/bin/wg","show","wg0","peers"]):raise ValueError("Unknown existing peers; refusing adoption")
    for directory,mode in ((BASE,0o755),(BASE/"releases",0o755),(BASE/"backups",0o700),(ETC,0o700)):
        directory.mkdir(mode=mode,parents=True,exist_ok=True);secure(directory);directory.chmod(mode)
    target=BASE/"releases"/s["revision"]
    runtime={k:s[k] for k in ("revision","qr_sha256","archive_sha256")}
    if target.exists():
        if target.is_symlink() or json.loads((target/"RUNTIME.json").read_text())!=runtime:raise ValueError("Existing release differs")
        for name,raw in payload.items():
            entry=target/name
            if entry.is_symlink() or not entry.is_file() or entry.read_bytes()!=raw:raise ValueError("Existing release integrity failure")
        if hashlib.sha256((target/"node_modules/qrcode-generator/qrcode.js").read_bytes()).hexdigest()!=s["qr_sha256"]:raise ValueError("Existing QR dependency differs")
    else:
        stage(archive,s["archive_sha256"],target)
        dependency=target/"node_modules/qrcode-generator";dependency.mkdir(mode=0o755,parents=True)
        shutil.copyfile(qr,dependency/"qrcode.js");put(target/"RUNTIME.json",json.dumps(runtime)+"\n")
        for parent,dirs,files in os.walk(target):
            os.chmod(parent,0o755)
            for name in files:os.chmod(Path(parent)/name,0o644)
    if subprocess.run(["id","-u","vpn"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
        command(["useradd","--system","--home-dir",str(DATA),"--shell","/usr/sbin/nologin","vpn"])
    DATA.mkdir(mode=0o700,exist_ok=True)
    if DATA.is_symlink():raise ValueError("Unsafe application data path")
    shutil.chown(DATA,user="vpn",group="vpn");DATA.chmod(0o700)
    env=ETC/"control.env";old_env=env.read_text() if env.exists() and not env.is_symlink() else ""
    existing=next((line.partition("=")[2] for line in old_env.splitlines() if line.startswith("VPN_ADMIN_TOKEN=")),None)
    if existing and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",existing):raise ValueError("Existing credential format unsupported")
    token=s["admin_token"] or existing or secrets.token_urlsafe(48)
    new_env="VPN_ADMIN_TOKEN="+token+"\nVPN_PUBLIC_ORIGIN="+s["origin"]+"\nVPN_DEPLOYMENT_REVISION="+s["revision"]+"\nVPN_GATEWAY_ENABLED=1\nPYTHONUNBUFFERED=1\n"
    current=BASE/"current";previous=current.resolve() if current.is_symlink() else None
    if current.exists() and not current.is_symlink():raise ValueError("Unsafe current release path")
    if previous and (previous.parent!=BASE/"releases" or not re.fullmatch("[0-9a-f]{40}",previous.name)):raise ValueError("Unexpected previous release")
    backup=BASE/"backups"/(str(time.time_ns())+"-"+s["revision"]);backup.mkdir(mode=0o700)
    if old_env:put(backup/"control.env",old_env,0o600)
    put(backup/"wg0.conf",path.read_text(),0o600)
    caddy_path=Path("/etc/caddy/Caddyfile");old_caddy=caddy_path.read_text() if caddy_path.exists() else None
    if old_caddy is not None:put(backup/"Caddyfile",old_caddy,0o600)
    if previous:put(backup/"previous-release",str(previous)+"\n",0o600)
    # Official signed Caddy repository; the portal uses trusted public ACME certificates.
    command(["apt-get","update","-q"],timeout=300)
    command(["apt-get","install","-y","--no-install-recommends","curl","gpg","debian-keyring","debian-archive-keyring","apt-transport-https","sudo","iptables","wireguard-tools"],timeout=300)
    key=work/"caddy.asc"
    command(["curl","--fail","--silent","--show-error","--location","https://dl.cloudsmith.io/public/caddy/stable/gpg.key","--output",str(key)])
    command(["gpg","--batch","--yes","--dearmor","--output","/usr/share/keyrings/caddy-stable-archive-keyring.gpg",str(key)])
    command(["curl","--fail","--silent","--show-error","--location","https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt","--output","/etc/apt/sources.list.d/caddy-stable.list"])
    os.chmod("/usr/share/keyrings/caddy-stable-archive-keyring.gpg",0o644);os.chmod("/etc/apt/sources.list.d/caddy-stable.list",0o644)
    command(["apt-get","update","-q"],timeout=300);command(["apt-get","install","-y","--no-install-recommends","caddy"],timeout=300)
    subprocess.run(["systemctl","stop","vpn-control.service"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    database=DATA/"control.sqlite3"
    if database.exists():
        with sqlite3.connect(database) as source,sqlite3.connect(backup/"control.sqlite3") as destination:source.backup(destination)
        os.chmod(backup/"control.sqlite3",0o600)
    try:
        put(path,header,0o600)
        put("/usr/local/sbin/vpn-peer-agent","#!/bin/sh\n[ \"$#\" -eq 0 ] || exit 2\nexec /usr/bin/python3 -I /opt/vpn/current/deploy/peer_agent.py\n",0o755)
        put("/usr/local/sbin/vpn-peer-watchdog","#!/bin/sh\n[ \"$#\" -eq 0 ] || exit 2\nexec /usr/bin/python3 -I /opt/vpn/current/deploy/peer_agent.py --watchdog\n",0o755)
        put("/etc/sudoers.d/vpn-peer-agent",'vpn ALL=(root) NOPASSWD: /usr/local/sbin/vpn-peer-agent ""\n',0o440)
        command(["visudo","-cf","/etc/sudoers.d/vpn-peer-agent"])
        put("/usr/local/sbin/vpn-web-firewall",FIREWALL,0o755)
        for name,value in (("vpn-web-firewall.service",FIREWALL_UNIT),("vpn-peer-watchdog.service",WATCHDOG_UNIT),("vpn-peer-watchdog.timer",WATCHDOG_TIMER),("vpn-control.service",CONTROL_UNIT)):
            put("/etc/systemd/system/"+name,value)
        put("/etc/tmpfiles.d/vpn-agent.conf","d /run/vpn-agent 0700 root root -\n")
        command(["systemd-tmpfiles","--create","/etc/tmpfiles.d/vpn-agent.conf"])
        put(env,new_env,0o600)
        pointer=BASE/"current.new";pointer.unlink(missing_ok=True);pointer.symlink_to(target);os.replace(pointer,current)
        # Actual node identity only: no fake customer, receipt or traffic in production.
        command(["runuser","-u","vpn","--","/usr/bin/python3","-c",INIT_NODE,str(database),s["public_ip"]+":51820",pub],cwd=target)
        put(caddy_path,caddy(s["origin"]));command(["caddy","validate","--config",str(caddy_path),"--adapter","caddyfile"])
        command(["systemctl","daemon-reload"])
        command(["systemctl","enable","--now","vpn-web-firewall.service","vpn-peer-watchdog.timer","vpn-control.service"])
        command(["systemctl","restart","vpn-control.service"]);command(["systemctl","enable","--now","caddy.service"]);command(["systemctl","reload","caddy.service"])
        import urllib.request
        for _ in range(30):
            try:
                request=urllib.request.Request("http://127.0.0.1:8787/api/health",headers={"Authorization":"Bearer "+token})
                with urllib.request.urlopen(request,timeout=2) as response:health=json.load(response)
                if health.get("revision")==s["revision"] and health.get("gateway_status")=="available":break
            except Exception:pass
            time.sleep(1)
        else:raise RuntimeError("Installed gateway health verification failed")
    except BaseException:
        # Preserve current counters and entitlements: rollback code, never stale database data.
        if previous:
            pointer=BASE/"rollback.new";pointer.unlink(missing_ok=True);pointer.symlink_to(previous);os.replace(pointer,current)
            if old_env:put(env,old_env,0o600)
            if old_caddy is not None:put(caddy_path,old_caddy)
            subprocess.run(["systemctl","restart","vpn-control.service"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            subprocess.run(["systemctl","reload","caddy.service"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        else:subprocess.run(["systemctl","stop","vpn-control.service"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        raise
    print(json.dumps({"installed":True,"revision":s["revision"],"origin":s["origin"],"gateway":"available","credential_provisioned":True}))

INIT_NODE="""import sys
from control.store import Store
from control.operations import Operations
s=Store(sys.argv[1]);o=Operations(s);nodes=o.nodes()
if not nodes:
    o.add_node({'name':'Sydney','region':'AU','endpoint':sys.argv[2],'public_key':sys.argv[3],'capacity':253})
elif len(nodes)!=1 or nodes[0]['endpoint']!=sys.argv[2] or nodes[0]['public_key']!=sys.argv[3]:
    raise RuntimeError('Existing node registry differs from verified host')
"""
FIREWALL="""#!/bin/sh
set -eu
while iptables -C INPUT -i wg0 -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT 2>/dev/null; do
  iptables -D INPUT -i wg0 -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT
done
for port in 80 443; do
  iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport "$port" -j ACCEPT
done
"""
FIREWALL_UNIT="""[Unit]
Description=VPN authenticated web entry firewall
After=network-online.target wg-quick@wg0.service
Wants=network-online.target
Before=vpn-control.service caddy.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/vpn-web-firewall
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""
CONTROL_UNIT="""[Unit]
Description=VPN authenticated control and measured gateway
After=network-online.target wg-quick@wg0.service vpn-web-firewall.service
Requires=wg-quick@wg0.service vpn-web-firewall.service

[Service]
User=vpn
Group=vpn
WorkingDirectory=/opt/vpn/current
EnvironmentFile=/etc/vpn/control.env
ExecStart=/usr/bin/python3 -m control.server --db /var/lib/vpn/control.sqlite3 --port 8787
ExecStopPost=+/usr/bin/python3 -I /opt/vpn/current/deploy/peer_agent.py --watchdog --immediate
Restart=on-failure
RestartSec=1
TimeoutStopSec=15
UMask=0077
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/vpn /etc/wireguard /run/vpn-agent
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
LimitNOFILE=2048

[Install]
WantedBy=multi-user.target
"""
WATCHDOG_UNIT="""[Unit]
Description=Fail closed when VPN gateway accounting stops
After=wg-quick@wg0.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/vpn-peer-watchdog
UMask=0077
"""
WATCHDOG_TIMER="""[Unit]
Description=Check VPN accounting heartbeat

[Timer]
OnBootSec=10s
OnUnitActiveSec=3s
AccuracySec=1s
Unit=vpn-peer-watchdog.service

[Install]
WantedBy=timers.target
"""
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("work");a=p.parse_args();os.umask(0o077)
    try:install(a.work)
    except Exception as error:
        print(json.dumps({"installed":False,"error":type(error).__name__,"stage":str(error)[:160]}),file=sys.stderr);raise SystemExit(1)
