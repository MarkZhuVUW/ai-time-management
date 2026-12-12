"""Small root-owned WireGuard helper. JSON in/out; no keys, shell or paths from callers."""
import base64
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

WG="/usr/bin/wg"
QUICK="/usr/bin/wg-quick"
STATE=Path("/run/vpn-agent")


def private_state():
    STATE.mkdir(mode=0o700,exist_ok=True)
    if STATE.is_symlink() or STATE.stat().st_uid!=0 or STATE.stat().st_mode&0o077:raise ValueError("Unsafe agent state directory")


def save(path,value):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as stream:
        temporary=Path(stream.name);os.fchmod(stream.fileno(),0o600);stream.write(value);stream.flush();os.fsync(stream.fileno())
    temporary.replace(path)


def run(args):
    result=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=8)
    if result.returncode:raise ValueError("WireGuard operation failed")
    return result.stdout.decode()


def public_key(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9+/]{43}=",value):raise ValueError("Invalid peer key")
    raw=base64.b64decode(value,validate=True)
    if len(raw)!=32 or not any(raw) or base64.b64encode(raw).decode()!=value:raise ValueError("Invalid peer key")
    return value


def peers(value):
    if not isinstance(value,list) or len(value)>253:raise ValueError("Invalid peer list")
    result=[];keys=set();addresses=set()
    for row in value:
        if not isinstance(row,dict) or set(row)!={"public_key","address"}:raise ValueError("Invalid peer")
        key=public_key(row["public_key"])
        address=ipaddress.IPv4Interface(row["address"])
        if address.network.prefixlen!=32 or address.ip not in ipaddress.IPv4Network("10.66.0.0/24") or int(address.ip)%256 not in range(2,255):raise ValueError("Invalid peer address")
        if key in keys or str(address) in addresses:raise ValueError("Duplicate peer")
        keys.add(key);addresses.add(str(address));result.append({"public_key":key,"address":str(address)})
    return sorted(result,key=lambda row:row["public_key"])


def snapshot(interface):
    pub=public_key(run([WG,"show",interface,"public-key"]).strip())
    epoch=Path("/proc/sys/kernel/random/boot_id").read_text().strip()+":"+str(socket.if_nametoindex(interface))
    stamp=time.time_ns()
    result={"ok":True,"server_public_key":pub,"epoch":epoch,"observed":stamp//1000000000,"observed_ns":stamp,
        "allowed_ips":run([WG,"show",interface,"allowed-ips"]),"transfer":run([WG,"show",interface,"transfer"]),
        "handshakes":run([WG,"show",interface,"latest-handshakes"])}
    checkpoint=STATE/(interface+".checkpoint")
    if checkpoint.is_file() and checkpoint.stat().st_size<=262144:result["watchdog_snapshot"]=json.loads(checkpoint.read_text())
    return result


def apply(interface,request):
    if set(request)!={"action","server_public_key","peers"}:raise ValueError("Invalid apply request")
    expected=public_key(request["server_public_key"])
    if run([WG,"show",interface,"public-key"]).strip()!=expected:raise ValueError("Gateway identity mismatch")
    desired=peers(request["peers"])
    path=Path("/etc/wireguard",interface+".conf")
    if path.is_symlink() or not path.is_file() or path.stat().st_uid!=0 or path.stat().st_mode&0o077:raise ValueError("Unsafe gateway configuration")
    original=path.read_text()
    header=original.split("[Peer]",1)[0]
    if not header.lstrip().startswith("[Interface]") or "PrivateKey" not in header:raise ValueError("Gateway interface configuration missing")
    updated=header.rstrip()+"\n\n"+"".join("[Peer]\nPublicKey = "+p["public_key"]+"\nAllowedIPs = "+p["address"]+"\n\n" for p in desired)
    with tempfile.TemporaryDirectory(prefix=".vpn-apply-",dir=path.parent) as temporary:
        staged=Path(temporary)/(interface+".conf");staged.write_text(updated);staged.chmod(0o600)
        candidate=Path(temporary)/"candidate";candidate.write_text(run([QUICK,"strip",str(staged)]));candidate.chmod(0o600)
        previous=Path(temporary)/"previous";previous.write_text(run([QUICK,"strip",str(path)]));previous.chmod(0o600)
        try:
            before=snapshot(interface)
            activated=time.time_ns()
            run([WG,"syncconf",interface,str(candidate)])
            # Entitled peers are runtime state. Boot must not resurrect old peers.
            staged.write_text(header.rstrip()+"\n");staged.chmod(0o600)
            with staged.open("rb") as stream:os.fsync(stream.fileno())
            staged.replace(path)
        except BaseException:
            run([WG,"syncconf",interface,str(previous)])
            raise
    result=snapshot(interface);result["activation_ns"]=activated;result["previous_snapshot"]=before
    return result


def confirm(interface,request):
    if set(request)!={"action","server_public_key","peers"}:raise ValueError("Invalid confirmation")
    expected=peers(request["peers"]);actual=snapshot(interface)
    if public_key(request["server_public_key"])!=actual["server_public_key"]:raise ValueError("Gateway identity mismatch")
    wanted={p["public_key"]:p["address"] for p in expected};observed={}
    for line in actual["allowed_ips"].splitlines():
        parts=line.split()
        if len(parts)!=2:raise ValueError("Gateway readback mismatch")
        observed[parts[0]]=parts[1]
    if wanted!=observed:raise ValueError("Gateway readback mismatch")
    save(STATE/(interface+".heartbeat"),str(time.time_ns()))
    (STATE/(interface+".checkpoint")).unlink(missing_ok=True)
    return {"ok":True,"confirmed":True}


def watchdog(interface,immediate=False):
    heartbeat=STATE/(interface+".heartbeat")
    try:age=(time.time_ns()-int(heartbeat.read_text()))/1000000000
    except (ValueError,OSError):age=100
    if not immediate and 0<=age<=10:return {"ok":True,"removed":False}
    if interface not in run([WG,"show","interfaces"]).split():return {"ok":True,"removed":False}
    before=snapshot(interface);before.pop("watchdog_snapshot",None)
    keys=[public_key(line.split()[0]) for line in before["allowed_ips"].splitlines()]
    if keys:
        save(STATE/(interface+".checkpoint"),json.dumps(before))
        args=[]
        for pub in keys:args.extend(["peer",pub,"remove"])
        run([WG,"set",interface,*args])
    return {"ok":True,"removed":bool(keys),"reason":"application heartbeat unavailable"}


def main():
    os.umask(0o077)
    # The optional acceptance instance is selected only by a root-owned wrapper.
    args=sys.argv[1:]
    if len(args)!=len(set(args)) or any(a not in ("--acceptance","--watchdog","--immediate") for a in args) or ("--immediate" in args and "--watchdog" not in args):raise ValueError("Unexpected argument")
    interface="wg-accept" if "--acceptance" in args else "wg0"
    private_state()
    if "--watchdog" in args:
        with open(STATE/(interface+".lock"),"a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX);print(json.dumps(watchdog(interface,"--immediate" in args)))
        return
    raw=sys.stdin.buffer.read(131073)
    if len(raw)>131072:raise ValueError("Request too large")
    request=json.loads(raw)
    if not isinstance(request,dict):raise ValueError("Invalid request")
    with open(STATE/(interface+".lock"),"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if request=={"action":"snapshot"}:result=snapshot(interface)
        elif request.get("action")=="apply":result=apply(interface,request)
        elif request.get("action")=="confirm":result=confirm(interface,request)
        else:raise ValueError("Unsupported operation")
    print(json.dumps(result))


if __name__=="__main__":
    try:main()
    except Exception:print(json.dumps({"ok":False,"error":"Gateway operation rejected"}));sys.exit(1)
