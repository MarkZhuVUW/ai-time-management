"""Restricted remote Ferry-only proxy maintenance. No site, credentials or routing writes."""
import base64
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

UNIT = "ferry-express.service"
STATE_NAME = "ferry-express-diagnostics"
DROP_IN = b"[Service]\nStateDirectory=ferry-express-diagnostics\nStateDirectoryMode=0700\nUMask=0077\n"
DAY_CAP = 128 * 1024


def atomic_write(path, raw, mode):
    if path.is_symlink():
        raise RuntimeError("Unexpected link")
    fd, name = tempfile.mkstemp(prefix=path.name+".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class FerryService:
    def property(self, key):
        return subprocess.run(
            ["systemctl", "show", "--property="+key, "--value", UNIT],
            check=True, capture_output=True, text=True, timeout=15).stdout.strip()

    def preflight(self):
        if self.property("FragmentPath") != "/etc/systemd/system/"+UNIT:
            raise RuntimeError("Existing Ferry service required")
        if self.property("ActiveState") != "active" or self.property("DynamicUser") != "yes" or self.property("ProtectSystem") != "strict":
            raise RuntimeError("Unexpected existing Ferry service isolation")
        if not re.search(r"argv\[\]=/usr/bin/python3 /opt/ferry-express/proxy\.py\s*;", self.property("ExecStart")):
            raise RuntimeError("Unexpected existing Ferry process")
        if self.property("StateDirectory") not in ("", STATE_NAME):
            raise RuntimeError("Other state directory configured")

    def restart(self):
        for args in (["systemctl","daemon-reload"], ["systemctl","restart",UNIT]):
            subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


def fetch_private_feed(host):
    # Use the same private, certificate-validated loopback virtual host as the
    # existing frontend acceptance, never external/public ingress.
    with socket.create_connection(("127.0.0.1",443),timeout=25) as origin:
        with ssl.create_default_context().wrap_socket(origin,server_hostname=host) as tls:
            tls.sendall(("GET /ferry-realtime HTTP/1.1\r\nHost: "+host+"\r\nConnection: close\r\n\r\n").encode("ascii"))
            response=http.client.HTTPResponse(tls)
            response.begin()
            if response.status != 200:
                raise RuntimeError("Ferry feed unavailable")
            raw=response.read(42_000_001)
            if len(raw)>42_000_000:
                raise RuntimeError("Ferry feed too large")
            feeds=json.loads(raw)
    for name in ("trips","alerts"):
        feed=feeds.get(name)
        if not isinstance(feed,dict) or not isinstance(feed.get("entity"),list):
            raise RuntimeError("Ferry feed invalid")
        stamp=float(feed["header"]["timestamp"])
        if not -30 <= time.time()-stamp <= 300:
            raise RuntimeError("Ferry feed not fresh")


def verify_private_log(state, started=None):
    if not state.is_dir() or state.is_symlink() or (state.stat().st_mode & 0o077):
        raise RuntimeError("Private diagnostic directory unavailable")
    path=state/(datetime.now(timezone.utc).date().isoformat()+".jsonl")
    if path.is_symlink() or not path.is_file() or path.stat().st_size>DAY_CAP:
        raise RuntimeError("Private diagnostic file unavailable")
    records=[json.loads(line) for line in path.read_text().splitlines()]
    if not records or any(row.get("component")!="ferry_proxy" for row in records):
        raise RuntimeError("Diagnostic record invalid")
    if started is not None and not any(
        row.get("event")=="startup" and datetime.fromisoformat(row["at"]).timestamp()>=started-2
        for row in records):
        raise RuntimeError("Fresh diagnostic startup not recorded")


def apply_release(proxy, source, drop, service, health, diagnostics, clock=time.time):
    """Preflight and rollback; dependencies injected only for offline tests."""
    if len(proxy)>256_000:
        raise RuntimeError("Oversized proxy")
    compile(proxy,"ferry_proxy","exec")
    if not source.is_file() or source.is_symlink() or source.parent.is_symlink() or drop.is_symlink() or drop.parent.is_symlink():
        raise RuntimeError("Unexpected existing Ferry installation")
    old_source=source.read_bytes()
    old_drop=drop.read_bytes() if drop.exists() else None
    if old_drop is not None and old_drop!=DROP_IN:
        raise RuntimeError("Existing diagnostic override differs")
    service.preflight()
    health()
    if old_source==proxy and old_drop==DROP_IN:
        diagnostics(None)
        return "unchanged"
    started=clock()
    try:
        drop.parent.mkdir(mode=0o755,exist_ok=True)
        atomic_write(source,proxy,0o644)
        atomic_write(drop,DROP_IN,0o644)
        service.restart()
        # systemctl Type=simple can return before the Python listener binds.
        for attempt in range(5):
            try:
                health()
                diagnostics(started)
                return "verified"
            except (OSError,ValueError,KeyError,RuntimeError):
                if attempt==4:
                    raise
                time.sleep(2)
    except Exception:
        try:
            atomic_write(source,old_source,0o644)
            if old_drop is None:
                drop.unlink(missing_ok=True)
            else:
                atomic_write(drop,old_drop,0o644)
            service.restart()
            health()
        except Exception:
            raise RuntimeError("Ferry rollback verification failed") from None
        raise RuntimeError("Ferry proxy release reverted; previous runtime restored") from None


def main(data):
    if os.geteuid()!=0 or set(data)!={"host","proxy"}:
        raise RuntimeError("Restricted Ferry maintenance only")
    host=data["host"]
    if not re.fullmatch(r"ferry-\d+-\d+-\d+-\d+\.sslip\.io",host):
        raise RuntimeError("Invalid Ferry host")
    proxy=base64.b64decode(data["proxy"],validate=True)
    service=FerryService()
    source=Path("/opt/ferry-express/proxy.py")
    drop=Path("/etc/systemd/system/ferry-express.service.d/10-private-diagnostics.conf")
    state=Path("/var/lib/private")/STATE_NAME
    def diagnostics(started):
        if service.property("StateDirectory")!=STATE_NAME:
            raise RuntimeError("Ferry state directory not configured")
        verify_private_log(state,started)
    result=apply_release(proxy,source,drop,service,lambda:fetch_private_feed(host),diagnostics)
    print("Ferry-only proxy maintenance "+result+"; HTTPS feed and private diagnostics verified",flush=True)
