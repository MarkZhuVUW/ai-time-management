"""Owner-dispatched update of the installed login bridge. Never reconfigure ingress."""
import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

AGENT = Path("/opt/rad-ibgateway/login-agent.jar")
OPTIONS = Path("/opt/rad-ibgateway/gateway/ibgateway.vmoptions")
CURRENT = Path("/opt/rad-trader/current/release.json")
CONFIG = Path("/var/lib/rad-trader/config.json")
CONTROL = "/run/rad-gateway-login/control.sock"
UNIT = "rad-gateway-app.service"
LIMIT = 200000


def validate_agent(raw, revision):
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not 0 < len(raw) <= LIMIT:
        raise ValueError("Invalid bridge release")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if (sum(entry.file_size for entry in entries) > 1_000_000
                or len({entry.filename for entry in entries}) != len(entries)):
            raise ValueError("Unexpected bridge archive")
        manifest = archive.read("META-INF/MANIFEST.MF").decode("ascii").splitlines()
        if ("Rad-Source-Revision: " + revision not in manifest
                or "Premain-Class: rad.gateway.LoginAgent" not in manifest
                or b"LOGIN_PAPER" not in archive.read("rad/gateway/LoginAgent.class")
                or archive.testzip() is not None):
            raise ValueError("Expected a tested Paper-capable agent for this release")


def ready():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(5)
        channel.connect(CONTROL)
        channel.sendall(struct.pack(">I", 6) + b"STATUS")
        with channel.makefile("rb") as stream:
            header = stream.read(4)
            return (header == struct.pack(">I", len(b"login_ready"))
                    and stream.read(len(b"login_ready")) == b"login_ready")


def restart():
    subprocess.run(["/usr/bin/systemctl", "restart", UNIT], timeout=90, check=True)
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        try:
            if ready():
                return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError("Gateway login form not ready")


def replace_file(path, content):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".bridge-")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(content)
            output.flush()
            os.fchmod(fd, 0o644)
            os.fsync(fd)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def refresh(raw, revision, digest, defer_restart=False):
    validate_agent(raw, revision)
    if hashlib.sha256(raw).hexdigest() != digest or json.loads(CURRENT.read_text())["revision"] != revision:
        raise ValueError("Deployed release or artifact changed")
    if any(path.is_symlink() or not path.is_file() for path in (AGENT, OPTIONS, CONFIG)):
        raise ValueError("Expected installed Gateway")
    if "-javaagent:" + str(AGENT) + "=" + CONTROL not in OPTIONS.read_text().splitlines():
        raise ValueError("Unexpected Gateway agent configuration")
    config = json.loads(CONFIG.read_text())
    if type(defer_restart) is not bool:
        raise ValueError("Invalid maintenance mode")
    if defer_restart:
        # Staging never touches any running process, login state, ports or
        # private config. Only the next normal Gateway startup loads the JAR.
        if any(config.get(flag, False) is not False for flag in ("live_strategy_execution_enabled", "live_enabled")):
            raise ValueError("Paper bridge staging is forbidden with Live execution")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if b"PAPER_API_SETTINGS" not in archive.read("rad/gateway/LoginAgent.class"):
                raise ValueError("Missing tested Paper settings capability")
    elif any(config.get(flag, False) is not False for flag in (
            "strategy_execution_enabled", "live_strategy_execution_enabled", "live_enabled")):
        raise ValueError("Do not interrupt an execution-enabled Gateway")
    old = AGENT.read_bytes()
    if not 0 < len(old) <= LIMIT:
        raise ValueError("No rollback agent")
    if old == raw:
        return
    if defer_restart:
        replace_file(AGENT.with_suffix(".jar.previous"),old)
        replace_file(AGENT,raw)
        return
    replace_file(AGENT, raw)
    try:
        restart()
    except Exception:
        replace_file(AGENT, old)
        restart()
        raise


def install(encoded, revision, digest, defer_restart=False):
    if os.geteuid() != 0:
        raise PermissionError("Requires reviewed host maintenance")
    with open("/run/lock/rad-trader-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refresh(base64.b64decode(encoded, validate=True), revision, digest, defer_restart)


if __name__ == "__main__":
    install(**json.load(sys.stdin))
