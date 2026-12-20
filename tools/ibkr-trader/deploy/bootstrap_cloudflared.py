"""Install the dedicated outbound connector via the existing operator SSH path.

Does not open ports, publish hostnames, add routes, or change the viewer.
The connector token travels only over pinned SSH stdin and lives in a root-only
file loaded by systemd, never as a command-line argument or in release assets.

The private workflow wrapper exposes only process exit status. Reserved
failure codes: 20 runner preparation, 24 SSH transport, 30 root check,
31 release check, 32 local service, 33 connector integrity/architecture,
35 connector installation, 36 version, 37 credentials/unit,
38 systemd activation, 39 tunnel readiness. No remote diagnostic text is
published, even on failure.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.request import urlopen

from ssh_transport import private_target, proxy_options


# Official vendor release, pinned to its published ARM64 binary SHA-256.
CONNECTOR_VERSION = "2026.12.2"
CONNECTOR_SHA256 = "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947"
CONNECTOR_URL = (
    "https://github.com/cloudflare/cloudflared/releases/download/"
    + CONNECTOR_VERSION + "/cloudflared-linux-arm64"
)
MAX_CONNECTOR_BYTES = 100 * 1024 * 1024


def download_connector():
    with urlopen(CONNECTOR_URL, timeout=120) as response:
        binary = response.read(MAX_CONNECTOR_BYTES + 1)
    if len(binary) > MAX_CONNECTOR_BYTES or hashlib.sha256(binary).hexdigest() != CONNECTOR_SHA256:
        raise ValueError("Vendor connector checksum mismatch")
    return binary


def validated_token(value):
    if not re.fullmatch(r"[A-Za-z0-9_+=/-]{20,4096}", value):
        raise ValueError("Invalid connector token format")
    try:
        decoded = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        if not isinstance(decoded, dict) or not all(isinstance(decoded.get(k), str) and decoded[k] for k in ("a", "t", "s")):
            raise ValueError
    except (ValueError, UnicodeError, TypeError):
        raise ValueError("Invalid connector token payload") from None
    return value


REMOTE = r'''
import base64, hashlib, json, os, pathlib, platform, re, subprocess, tempfile, time
from urllib.request import build_opener, ProxyHandler

UNIT = """[Unit]
Description=RadTrader private Cloudflare Tunnel connector
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
DynamicUser=yes
LoadCredential=tunnel-token:/etc/rad-cloudflared/token
ExecStart=/usr/local/bin/rad-cloudflared tunnel --no-autoupdate --metrics 127.0.0.1:49312 run --token-file %d/tunnel-token
Restart=on-failure
RestartSec=10
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
[Install]
WantedBy=multi-user.target
"""
SERVICE = "rad-cloudflared.service"
stage = 30

def run(args, timeout=120):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout).stdout

def protected_write(path, data, mode):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError("Unsafe configuration path")
    if path.exists() and path.read_bytes() == data:
        os.chown(path, 0, 0)
        path.chmod(mode)
        return False
    fd, name = tempfile.mkstemp(prefix=".rad-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
        os.replace(name, path)
    finally:
        pathlib.Path(name).unlink(missing_ok=True)
    return True

def install_vendor_connector(data):
    global stage
    stage = 33
    if platform.machine() not in ("aarch64", "arm64"):
        raise RuntimeError("Expected ARM64 server")
    payload = base64.b64decode(data["connector"], validate=True)
    if hashlib.sha256(payload).hexdigest() != data["connector_sha256"]:
        raise RuntimeError("Transferred connector checksum mismatch")
    binary = pathlib.Path("/usr/local/bin/rad-cloudflared")
    stage = 35
    changed = protected_write(binary, payload, 0o755)
    stage = 36
    version = run([str(binary), "--version"]).decode()
    match = re.search(r"\b(\d{4}\.\d+\.\d+)\b", version)
    if not match or match.group(1) != data["connector_version"]:
        raise RuntimeError("Unexpected connector version")
    return changed


def setup(data):
    global stage
    if os.geteuid() != 0:
        raise RuntimeError("Privileged operator setup required")
    stage = 31
    manifest = json.loads(pathlib.Path("/opt/rad-trader/current/release.json").read_text())
    if manifest.get("revision") != data["revision"]:
        raise RuntimeError("Expected tested deployed release")
    stage = 32
    local = build_opener(ProxyHandler({}))
    with local.open("http://127.0.0.1:8787/health", timeout=5) as response:
        health = json.load(response)
    if health.get("service") != "rad-trader" or health.get("read_only") is not True:
        raise RuntimeError("Expected read-only RadTrader host")
    changed_binary = install_vendor_connector(data)
    stage = 37
    directory = pathlib.Path("/etc/rad-cloudflared")
    if directory.is_symlink():
        raise RuntimeError("Unsafe credential directory")
    directory.mkdir(mode=0o700, exist_ok=True)
    os.chown(directory, 0, 0)
    directory.chmod(0o700)
    changed_token = protected_write(directory / "token", data["token"].encode() + b"\n", 0o600)
    changed_unit = protected_write(pathlib.Path("/etc/systemd/system") / SERVICE, UNIT.encode(), 0o644)
    stage = 38
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", SERVICE])
    if changed_token or changed_unit or changed_binary:
        run(["systemctl", "restart", SERVICE])
    stage = 39
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        try:
            with local.open("http://127.0.0.1:49312/ready", timeout=3) as response:
                if response.status == 200:
                    run(["systemctl", "is-active", "--quiet", SERVICE])
                    return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError("Connector did not establish a healthy tunnel")

try:
    setup(json.loads(__DATA__))
except Exception:
    # No tracebacks, data, argv, tokens or service logs leave the host.
    raise SystemExit(stage) from None
print("Private connector connected; no public listener or route changed.")
'''


def payload(environment):
    revision = environment["RELEASE_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected tested release SHA")
    host, jump = private_target(environment["RAD_DEPLOY_HOST"], environment.get("RAD_DEPLOY_JUMP_HOST"))
    return {"revision": revision, "host": host, "jump": jump,
            "token": validated_token(environment["RAD_CF_TUNNEL_TOKEN"])}


def main():
    data = payload(os.environ)
    binary = download_connector()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        known.chmod(0o600)
        options = proxy_options(root, data["host"], data["jump"], key, known, os.environ.get("RAD_DEPLOY_SSH_KEY"))
        command = ["ssh", *options, "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                   "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(known),
                   "-o", "ConnectTimeout=15", "ubuntu@" + data["host"], "sudo -n python3 -"]
        script = REMOTE.replace("__DATA__", repr(json.dumps({"revision": data["revision"], "token": data["token"],
            "connector": base64.b64encode(binary).decode("ascii"),
            "connector_sha256": CONNECTOR_SHA256, "connector_version": CONNECTOR_VERSION})))
        result = subprocess.run(command, input=script.encode(), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=960)
        if result.returncode:
            if result.returncode == 255:
                raise SystemExit(24)
            if 30 <= result.returncode <= 39:
                raise SystemExit(result.returncode)
            raise SystemExit("Private connector setup failed")
    print("Dedicated outbound connector verified")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Runner validation, preparation or execution failure. Do not print
        # exception values (for example an invalid or missing environment).
        raise SystemExit(20) from None
