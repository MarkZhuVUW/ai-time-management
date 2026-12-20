"""Close unsolicited public ingress on the existing E2 edge; retain ARM relay and private CI."""
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
from ssh_transport import private_target, proxy_options

PROBE = r'''
import http.client, json, socket, ssl, time

def probe(hosts):
    for host, path, expected in hosts:
        with socket.create_connection(("10.250.251.1",443),timeout=6) as raw:
            with ssl.create_default_context().wrap_socket(raw,server_hostname=host) as tls:
                expiry = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
                if expiry - time.time() < 14*86400:
                    return 72
                tls.sendall(("GET "+path+" HTTP/1.1\r\nHost: "+host+"\r\nConnection: close\r\n\r\n").encode())
                response = http.client.HTTPResponse(tls)
                response.begin()
                if response.status not in expected:
                    return 71
                if path=="/" and b"Ferry Express" not in response.read(65536):
                    return 71
    return 0
try:
    raise SystemExit(probe(json.loads(__HOSTS__)))
except Exception:
    raise SystemExit(71) from None
'''

EDGE = r'''
import ipaddress,json,pathlib,re,subprocess

HELPER=pathlib.Path("/usr/local/sbin/oracle-private-ingress")
UNIT=pathlib.Path("/etc/systemd/system/oracle-private-ingress.service")
GUARD="oracle-private-ingress-rollback"

def sysrun(*args, check=True):
    return subprocess.run(args,capture_output=True,timeout=16,check=check)

def rules_script(interface, arm, gateway):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}",interface):
        raise ValueError("Invalid interface")
    if not any(arm in ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("Expected private relay host")
    if gateway.is_global:
        raise ValueError("Expected private VCN gateway")
    return """#!/bin/sh
set -eu
ipt=/usr/sbin/iptables
chain=ORACLE_PRIVATE_EDGE
iface='""" + interface + """'
arm='""" + str(arm) + """'
gateway='""" + str(gateway) + """'
clean() {
  if "$ipt" -w 5 -C INPUT -i "$iface" -j "$chain" >/dev/null 2>&1; then
    "$ipt" -w 5 -D INPUT -i "$iface" -j "$chain"
  fi
  if "$ipt" -w 5 -nL "$chain" >/dev/null 2>&1; then
    "$ipt" -w 5 -F "$chain"
    "$ipt" -w 5 -X "$chain"
  fi
}
case "${1-}" in
 remove) clean ;;
 apply)
   if "$ipt" -w 5 -C INPUT -i "$iface" -j "$chain" >/dev/null 2>&1; then exit 0; fi
   # Build the chain before attaching it, keeping the current rules intact until ready.
   "$ipt" -w 5 -N "$chain"
   trap clean EXIT
   "$ipt" -w 5 -A "$chain" -m conntrack --ctdir REPLY --ctstate ESTABLISHED,RELATED -j RETURN
   "$ipt" -w 5 -A "$chain" -s 169.254.0.0/16 -p udp --sport 67 --dport 68 -j RETURN
   "$ipt" -w 5 -A "$chain" -s "$gateway/32" -p udp --sport 67 --dport 68 -j RETURN
   "$ipt" -w 5 -A "$chain" -s "$arm/32" -p tcp -m multiport --dports 22,443 -j RETURN
   "$ipt" -w 5 -A "$chain" -j DROP
   "$ipt" -w 5 -I INPUT 1 -i "$iface" -j "$chain"
   trap - EXIT
   ;;
 *) exit 2 ;;
esac
"""

SERVICE="""[Unit]
Description=Oracle edge private ingress fence
After=network-online.target netfilter-persistent.service ufw.service rad-web-firewall.service
Wants=network-online.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/oracle-private-ingress apply
ExecStop=/usr/local/sbin/oracle-private-ingress remove
[Install]
WantedBy=multi-user.target
"""

def rollback():
    sysrun("systemctl","stop",GUARD+".timer",check=False)
    if UNIT.is_file() and UNIT.read_text()==SERVICE:
        sysrun("systemctl","disable","--now",UNIT.name,check=False)
        UNIT.unlink()
        sysrun("systemctl","daemon-reload",check=False)
    if HELPER.is_file() and 'chain=ORACLE_PRIVATE_EDGE' in HELPER.read_text():
        sysrun(str(HELPER),"remove")
        HELPER.unlink()

def start(data):
    if HELPER.exists() or HELPER.is_symlink() or UNIT.exists() or UNIT.is_symlink():
        return 73
    arm=ipaddress.IPv4Address(data["arm"])
    target=json.loads(sysrun("/usr/sbin/ip","-j","-4","route","get",str(arm)).stdout)[0]
    uplinks=json.loads(sysrun("/usr/sbin/ip","-j","-4","route","show","default").stdout)
    if len(uplinks)!=1 or target["dev"]!=uplinks[0]["dev"]:
        return 73
    interface=target["dev"]
    v6=json.loads(sysrun("/usr/sbin/ip","-j","-6","address","show","dev",interface,"scope","global").stdout)
    if any(row.get("addr_info") for row in v6):
        return 74
    if sysrun("systemctl","is-active","--quiet","caddy.service",check=False).returncode:
        return 73
    with HELPER.open("x") as out:
        out.write(rules_script(interface,arm,ipaddress.IPv4Address(uplinks[0]["gateway"])))
    HELPER.chmod(0o700)
    try:
        sysrun("systemd-run","--quiet","--unit="+GUARD,"--on-active=3min",str(HELPER),"remove")
        sysrun(str(HELPER),"apply")
        return 0
    except Exception:
        rollback()
        return 75

def keep():
    if not HELPER.is_file() or sysrun("systemctl","is-active","--quiet",GUARD+".timer",check=False).returncode:
        return 75
    try:
        with UNIT.open("x") as out:
            out.write(SERVICE)
        sysrun("systemctl","daemon-reload")
        sysrun("systemctl","enable","--now",UNIT.name)
        sysrun("systemctl","stop",GUARD+".timer")
        return 0
    except Exception:
        rollback()
        return 75

if __name__=="__main__":
    data=json.loads(__DATA__)
    if data["phase"]=="start": raise SystemExit(start(data))
    if data["phase"]=="keep": raise SystemExit(keep())
    if data["phase"]=="rollback": rollback(); raise SystemExit(0)
    raise SystemExit(73)
'''


def peer(args, script, sudo=False):
    return subprocess.run([*args, "sudo -n python3 -" if sudo else "python3 -"],
                          input=script.encode(), capture_output=True, timeout=55).returncode


def external_https(host, public):
    try:
        with socket.create_connection((str(public), 443), timeout=4) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host):
                return True
    except OSError:
        return False


def cutover(phase, private_ok, public_port_open):
    started=phase("start")
    if started:
        return started if started in (73,74,75) else 75
    kept=False
    try:
        if not private_ok():
            return 77
        if any(public_port_open(port) for port in (22,80,443)):
            return 78
        # This fresh private SSH action is also a post-fence CI transport check.
        kept=phase("keep")==0
        return 0 if kept else 75
    finally:
        if not kept:
            phase("rollback")


def main():
    arm, edge = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    if not edge:
        return 73
    public=ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    if not public.is_global:
        return 73
    suffix=str(public).replace(".","-")+".sslip.io"
    rad="rad-trader."+suffix
    hosts=[[rad,"/api/dashboard",[401,403]],["ferry-"+suffix,"/",[200]]]
    probe=PROBE.replace("__HOSTS__",repr(json.dumps(hosts)))
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        key, known=root/"operator",root/"known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n")
        known.touch(mode=0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        base=["-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
              "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=12"]
        options=proxy_options(root,arm,edge,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
        arm_ssh=["ssh",*options,*base,"ubuntu@"+arm]
        edge_ssh=["ssh",*base,"ubuntu@"+edge]
        before=peer(arm_ssh,probe)
        if before:
            return before if before in (71,72) else 73
        if not external_https(rad,public):
            return 76
        def phase(name):
            return peer(edge_ssh,EDGE.replace("__DATA__",repr(json.dumps({"arm":arm,"phase":name}))),sudo=True)
        def public_port_open(port):
            try:
                with socket.create_connection((str(public),port),timeout=4):
                    return True
            except OSError:
                return False
        return cutover(phase, lambda: peer(arm_ssh,probe)==0, public_port_open)


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(75) from None
