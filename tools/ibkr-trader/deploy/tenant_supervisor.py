#!/usr/bin/python3
"""Privileged, fixed-operation controller for the existing single Gateway slot.

No broker credentials, arbitrary paths, command arguments or shell input cross
this socket. Only the Rad Trader service UID may request preparation/release.
The original owner home is preserved under a root-only archive; later lease
homes and their bound /tmp are disposable. A failed cleanup is fail-closed.
"""
import errno
import os
import pwd
import shutil
import socket
import stat
import struct
import subprocess
import secrets
import time
from pathlib import Path

HOME=Path("/var/lib/rad-ibgateway")
ARCHIVE=Path("/var/lib/rad-tenant-archive")
CONTROL=Path("/run/rad-tenant-reset/control.sock")
UNITS=tuple("rad-gateway-"+name+".service" for name in ("web","app","window","desktop"))
MARKER=".rad-tenant-runtime"

def run(*args,timeout=45,input=None):
    # Report only fixed executable/verb and numeric exit status, never argv,
    # stdin, stderr or environment (which may contain private material).
    program=Path(args[0]).name
    operation=args[1] if program=="systemctl" and len(args)>1 and args[1] in {"start","stop","restart","reload","enable","disable","is-active","daemon-reload"} else "run"
    try:result=subprocess.run(list(args),input=input,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout)
    except (OSError,subprocess.TimeoutExpired) as exc:
        print(f"tenant_host_operation_failed program={program} operation={operation} error_type={type(exc).__name__}",flush=True);raise
    if result.returncode:
        print(f"tenant_host_operation_failed program={program} operation={operation} exit_code={result.returncode}",flush=True)
        raise RuntimeError("Host operation failed")

def assert_closed():
    for port in (4001,4002,5901,6080):
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1",port))!=errno.ECONNREFUSED:
                raise RuntimeError("Gateway listener not closed")
    if Path("/run/rad-gateway-login/control.sock").exists():
        raise RuntimeError("Gateway login socket still present")
    result=subprocess.run(["/usr/bin/pgrep","-u","rad-gateway"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
    if result.returncode!=1:raise RuntimeError("Gateway processes remain")

def stop():
    run("/usr/bin/systemctl","stop",*UNITS,timeout=55)
    assert_closed()

def archive_owner():
    stop()
    ARCHIVE.mkdir(mode=0o700,exist_ok=True)
    info=ARCHIVE.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077:
        raise RuntimeError("Invalid root-only archive")
    backup=ARCHIVE/"legacy-home"
    if backup.exists() or backup.is_symlink() or HOME.is_symlink() or not HOME.is_dir():
        raise RuntimeError("Legacy home must be archived exactly once")
    os.replace(HOME,backup)

def clear_home():
    backup=ARCHIVE/"legacy-home"
    if backup.is_symlink() or not backup.is_dir():raise RuntimeError("Missing legacy archive")
    if not HOME.exists() and not HOME.is_symlink():return
    marker=HOME/MARKER
    if HOME.is_symlink() or not HOME.is_dir() or marker.is_symlink() or not marker.is_file() or marker.stat().st_uid!=0:
        raise RuntimeError("Refusing to delete an unmarked Gateway home")
    shutil.rmtree(HOME)

def fresh_home():
    clear_home()
    owner=pwd.getpwnam("rad-gateway")
    HOME.mkdir(mode=0o700)
    marker=HOME/MARKER
    marker.touch(mode=0o400)
    os.chown(HOME,owner.pw_uid,owner.pw_gid)
    tmp=HOME/"tmp"
    tmp.mkdir(mode=0o1777);tmp.chmod(0o1777)
    x11=tmp/".X11-unix"
    x11.mkdir(mode=0o1777);x11.chmod(0o1777)
    authority=HOME/".Xauthority"
    authority.touch(mode=0o600)
    run("/usr/bin/xauth","-f",str(authority),"source","-",input=("add :1 . "+secrets.token_hex(16)+"\n").encode())
    os.chown(authority,owner.pw_uid,owner.pw_gid)
    authority.chmod(0o600)

def release():
    stop()
    clear_home()

def prepare():
    stop()
    fresh_home()
    try:
        for name in ("desktop","window","app"):
            run("/usr/bin/systemctl","start","rad-gateway-"+name+".service",timeout=35)
    except Exception:
        release()
        raise

def ensure():
    # The only existing runtime is either the previously verified owner's
    # marked home or a clean login screen. Never wipe it on supervisor restart.
    marker=HOME/MARKER
    if not HOME.exists():
        stop();fresh_home()
    elif HOME.is_symlink() or marker.is_symlink() or not marker.is_file() or marker.stat().st_uid!=0:
        raise RuntimeError("Unverified resident runtime")
    for name in ("desktop","window","app"):
        run("/usr/bin/systemctl","start","rad-gateway-"+name+".service",timeout=35)

def request(channel,allowed_uid):
    channel.settimeout(5)
    _,uid,_=struct.unpack("3i",channel.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i")))
    if uid!=allowed_uid:return False
    data=b""
    while len(data)<64 and not data.endswith(b"\n"):
        chunk=channel.recv(64-len(data))
        if not chunk:break
        data+=chunk
    if data==b"prepare primary\n":
        # Require EOF so trailing commands cannot be smuggled after a newline.
        if channel.recv(1):return False
        prepare()
    elif data==b"release primary\n":
        if channel.recv(1):return False
        release()
    elif data==b"ensure primary\n":
        if channel.recv(1):return False
        ensure()
    else:return False
    return True

def serve():
    if os.geteuid()!=0:raise RuntimeError("Root controller required")
    owner=pwd.getpwnam("rad-trader")
    # Preserve existing resident home; web app checks the saved owner before exposure.
    ensure()
    if CONTROL.is_symlink():raise RuntimeError("Invalid control socket")
    CONTROL.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener:
        listener.bind(str(CONTROL))
        os.chown(CONTROL,0,owner.pw_gid);CONTROL.chmod(0o660)
        listener.listen(4)
        print("tenant reset controller ready",flush=True)
        while True:
            channel,_=listener.accept()
            with channel:
                try:ok=request(channel,owner.pw_uid)
                except Exception as exc:
                    ok=False
                    print("tenant reset failed; slot unavailable; error_type="+type(exc).__name__,flush=True)
                try:channel.sendall(b"ok\n" if ok else b"error\n")
                except OSError:pass

if __name__=="__main__":serve()
