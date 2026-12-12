"""Apply only explicit Turnstile secrets to the private service environment.

Values arrive on stdin over pinned SSH, never argv, source control or logs.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener,ProxyHandler

ENV=Path("/etc/rad-trader.env")
NAMES=("RAD_TURNSTILE_SITEKEY","RAD_TURNSTILE_SECRET")

def env_bytes(original,keys):
    if set(keys)!=set(NAMES) or any(not isinstance(v,str) or not re.fullmatch(r"0x[A-Za-z0-9_-]{15,254}",v) for v in keys.values()):
        raise ValueError("Missing or invalid production Turnstile configuration")
    existing=original.decode("utf-8").splitlines()
    preserved=[line for line in existing if not any(line.startswith(name+"=") for name in NAMES)]
    return ("\n".join(preserved+[name+"="+keys[name] for name in NAMES])+"\n").encode()

def write_private(path,data):
    fd,temp=tempfile.mkstemp(dir=path.parent,prefix=".rad-turnstile-")
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.chmod(temp,0o600)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)

def restart():
    subprocess.run(["/usr/bin/systemctl","restart","rad-trader.service"],check=True,timeout=45,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

def health_matches(sitekey):
    opener=build_opener(ProxyHandler({}))
    deadline=time.monotonic()+30
    while time.monotonic()<deadline:
        try:
            with opener.open("http://127.0.0.1:8787/health",timeout=2) as reply:
                info=json.loads(reply.read(4096))
                if info.get("owner_gate") and info.get("captcha_sitekey")==sitekey:return True
        except (OSError,ValueError):pass
        time.sleep(.5)
    return False

def apply(keys,path=ENV):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode&0o077:
        raise ValueError("Private environment missing or unsafe")
    old=path.read_bytes();new=env_bytes(old,keys)
    if old==new and health_matches(keys[NAMES[0]]):return
    write_private(path,new)
    try:
        restart()
        if not health_matches(keys[NAMES[0]]):raise RuntimeError("Turnstile activation health check failed")
    except Exception:
        write_private(path,old);restart();raise

if __name__=="__main__":
    try:
        if os.geteuid()!=0:raise PermissionError()
        apply(json.load(sys.stdin))
        print("turnstile_enabled=true",flush=True)
    except Exception as exc:
        print("turnstile_activation_failed:"+type(exc).__name__,flush=True)
        raise SystemExit(1)
