"""Initial empty-host transport acceptance only; never adopt or interrupt customer peers."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import sqlite3
import subprocess
import time
import urllib.request
from install_portal import CONTROL_UNIT,put
STAGE=Path("/var/lib/vpn-external-acceptance")
ENV=Path("/etc/vpn/external-acceptance.env")
UNIT=Path("/etc/systemd/system/vpn-external-acceptance.service")
LEASE=Path("/etc/vpn/external-acceptance.lock")
MAIN_DB=Path("/var/lib/vpn/control.sqlite3")

def run(args,check=True):
    r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
    if check and r.returncode:raise RuntimeError("External acceptance service operation failed")
    return r.stdout.decode().strip()

def token():
    return next(line.partition("=")[2] for line in Path("/etc/vpn/control.env").read_text().splitlines() if line.startswith("VPN_ADMIN_TOKEN="))

def unused():
    with sqlite3.connect("file:"+str(MAIN_DB)+"?mode=ro",uri=True) as db:
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0]:raise RuntimeError("Initial acceptance requires a completely unused customer database")

def prepare(revision,lease):
    if not re.fullmatch("[a-f0-9]{40}",revision) or Path("/opt/vpn/current").resolve().name!=revision:raise RuntimeError("Acceptance source mismatch")
    unused()
    if run(["wg","show","wg0","peers"]):raise RuntimeError("Initial acceptance refuses to interrupt existing peers")
    if STAGE.exists() or STAGE.is_symlink() or ENV.exists() or UNIT.exists() or LEASE.exists():raise RuntimeError("Acceptance staging path already exists")
    put(LEASE,json.dumps({"revision":revision,"lease":lease}),0o600)
    STAGE.mkdir(mode=0o700);shutil.chown(STAGE,user="vpn",group="vpn")
    # Root-only environment file; secrets never enter command arguments or logs.
    env=Path("/etc/vpn/control.env").read_text()
    env="\n".join(line for line in env.splitlines() if not line.startswith("VPN_PUBLIC_ORIGIN="))+"\nVPN_PUBLIC_ORIGIN=\n"
    put(ENV,env,0o600)
    unit=CONTROL_UNIT.replace("EnvironmentFile=/etc/vpn/control.env","EnvironmentFile="+str(ENV)).replace(
        "--db /var/lib/vpn/control.sqlite3 --port 8787","--db "+str(STAGE/"control.sqlite3")+" --port 8788").replace(
        "ReadWritePaths=/var/lib/vpn ","ReadWritePaths="+str(STAGE)+" ")
    put(UNIT,unit)
    run(["systemctl","stop","vpn-control.service"])
    run(["systemctl","daemon-reload"]);run(["systemctl","start","vpn-external-acceptance.service"])
    print(json.dumps({"prepared":True,"scope":"initial empty existing gateway; separate disposable customer database"}))

def cleanup(revision,lease):
    if not LEASE.exists():
        print(json.dumps({"cleaned":False,"production_unchanged":True}));return
    if LEASE.is_symlink() or json.loads(LEASE.read_text())!={"revision":revision,"lease":lease}:raise RuntimeError("Acceptance cleanup lease mismatch")
    unused()
    run(["systemctl","stop","vpn-external-acceptance.service"],False)
    # Explicit root watchdog checkpoints and removes only this gateway's temporary runtime peers.
    run(["/usr/bin/python3","-I","/opt/vpn/current/deploy/peer_agent.py","--watchdog","--immediate"])
    if STAGE.is_symlink():raise RuntimeError("Unsafe acceptance staging path")
    if STAGE.exists():shutil.rmtree(STAGE)
    ENV.unlink(missing_ok=True);UNIT.unlink(missing_ok=True)
    run(["systemctl","daemon-reload"]);run(["systemctl","start","vpn-control.service"])
    for _ in range(30):
        try:
            request=urllib.request.Request("http://127.0.0.1:8787/api/health",headers={"Authorization":"Bearer "+token()})
            with urllib.request.urlopen(request,timeout=2) as r:health=json.load(r)
            if health.get("gateway_status")=="available":break
        except Exception:pass
        time.sleep(1)
    else:raise RuntimeError("Production gateway did not resume")
    if run(["wg","show","wg0","peers"]):raise RuntimeError("Temporary acceptance peers remain")
    LEASE.unlink()
    print(json.dumps({"cleaned":True,"production_resumed":True,"temporary_peers_remaining":False}))

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("action",choices=("prepare","cleanup"));p.add_argument("--revision",required=True);p.add_argument("--lease",required=True);a=p.parse_args()
    if os.geteuid()!=0:raise SystemExit("Root required")
    os.umask(0o077)
    if not re.fullmatch("[a-f0-9]{40}",a.revision) or not re.fullmatch("[a-f0-9]{32}",a.lease):raise SystemExit("Invalid acceptance identity")
    try:prepare(a.revision,a.lease) if a.action=="prepare" else cleanup(a.revision,a.lease)
    except Exception as e:
        # All raised messages are constant, never returned commands or configuration data.
        print(json.dumps({"error":str(e)[:150]}),file=sys.stderr);raise SystemExit(1)
