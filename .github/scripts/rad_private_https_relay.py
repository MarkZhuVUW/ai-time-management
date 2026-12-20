"""Install a loopback-only TLS pass-through to the existing private Caddy ingress."""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
from ssh_transport import PRIVATE_V4, private_target, proxy_options

DISCOVER = r'''
import json, subprocess
route = json.loads(subprocess.check_output(
    ["/usr/sbin/ip", "-j", "-4", "route", "get", __TARGET__], timeout=5))
print(route[0]["prefsrc"])
'''

REMOTE = r'''
import http.client, ipaddress, json, pathlib, socket, ssl, subprocess

ALIAS = "10.250.251.1"
UNIT = "rad-private-https"
ROOT = pathlib.Path("/etc/systemd/system")
PREFERRED_EXEC = ("/usr/lib/systemd/systemd-socket-proxyd", "/lib/systemd/systemd-socket-proxyd")

def guest_is_protected(address, name):
    with socket.create_connection((address, 443), timeout=6) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=name) as tls:
            tls.sendall(("GET /api/dashboard HTTP/1.1\r\nHost: " + name +
                         "\r\nConnection: close\r\n\r\n").encode("ascii"))
            response = http.client.HTTPResponse(tls)
            response.begin()
            return response.status in (401, 403)

def units(upstream, executable):
    socket_text = """[Unit]
Description=Private-only RadTrader HTTPS listener
DefaultDependencies=no
After=network-online.target rad-private-address.service
Requires=rad-private-address.service
Conflicts=shutdown.target
Before=shutdown.target
[Socket]
ListenStream=10.250.251.1:443
[Install]
WantedBy=multi-user.target
"""
    service_text = """[Unit]
Description=RadTrader private TLS pass-through
After=network-online.target
[Service]
DynamicUser=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
RestrictAddressFamilies=AF_INET AF_UNIX
ExecStart=""" + executable + " " + upstream + ":443\n"
    return {ROOT / (UNIT + ".socket"): socket_text, ROOT / (UNIT + ".service"): service_text}

def run(*args):
    subprocess.run(args, check=True, timeout=12, capture_output=True)

def main(data):
    upstream = ipaddress.IPv4Address(data["upstream"])
    if str(upstream) == ALIAS or not any(upstream in ipaddress.IPv4Network(n)
                                       for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        return 62
    host = data["tls_name"]
    try:
        if not guest_is_protected(str(upstream), host):
            return 63
    except (OSError, http.client.HTTPException):
        return 63

    executable = next((name for name in PREFERRED_EXEC if pathlib.Path(name).is_file()), None)
    if not executable:
        return 64
    files = units(str(upstream), executable)
    if any(path.is_symlink() or (path.exists() and not path.is_file()) for path in files):
        return 64
    socket_unit = UNIT + ".socket"
    if any(path.exists() for path in files):
        if not all(path.is_file() and path.read_text() == contents for path, contents in files.items()):
            return 64
        try:
            run("systemctl", "is-enabled", "--quiet", socket_unit)
            return 0 if guest_is_protected(ALIAS, host) else 66
        except (OSError, subprocess.SubprocessError, http.client.HTTPException):
            return 66
    try:
        with socket.create_connection((ALIAS, 443), timeout=3):
            return 64
    except ConnectionRefusedError:
        pass
    except OSError:
        return 64

    created = []
    try:
        for path, contents in files.items():
            with path.open("x") as handle:
                created.append(path)
                handle.write(contents)
            path.chmod(0o644)
        run("systemctl", "daemon-reload")
        run("systemctl", "start", socket_unit)
        if not guest_is_protected(ALIAS, host):
            raise RuntimeError("Guest protection did not verify")
        run("systemctl", "enable", socket_unit)
        return 0
    except Exception:
        for args in (("stop", socket_unit, UNIT + ".service"), ("disable", socket_unit)):
            try:
                run("systemctl", *args)
            except (OSError, subprocess.SubprocessError):
                pass
        for path in created:
            path.unlink(missing_ok=True)
        try:
            run("systemctl", "daemon-reload")
        except (OSError, subprocess.SubprocessError):
            pass
        return 65

if __name__ == "__main__":
    raise SystemExit(main(json.loads(__DATA__)))
'''


def ssh_command(target, key, known, extra=()):
    return ["ssh", *extra, "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(known),
            "-o", "ConnectTimeout=15", "ubuntu@" + target]


def main():
    target, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    if not jump:
        return 62
    public = ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    if not public.is_global:
        return 62
    host = "rad-trader." + str(public).replace(".", "-") + ".sslip.io"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        known.touch(mode=0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        source = subprocess.run([*ssh_command(jump, key, known), "python3 -"],
                                input=DISCOVER.replace("__TARGET__", repr(target)).encode(),
                                capture_output=True, timeout=35)
        if source.returncode:
            return 61
        try:
            upstream = ipaddress.IPv4Address(source.stdout.decode("ascii").strip())
        except ValueError:
            return 62
        if str(upstream) == target or not any(upstream in network for network in PRIVATE_V4):
            return 62
        opts = proxy_options(root, target, jump, key, known, os.environ.get("RAD_DEPLOY_SSH_KEY"))
        script = REMOTE.replace("__DATA__", repr(json.dumps({"tls_name": host, "upstream": str(upstream)})))
        result = subprocess.run([*ssh_command(target, key, known, opts), "sudo -n python3 -"],
                                input=script.encode(), capture_output=True, timeout=100)
        return result.returncode if result.returncode in (0, 62, 63, 64, 65, 66) else 61


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(61) from None
