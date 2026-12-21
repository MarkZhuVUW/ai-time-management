"""Read-only checks over the existing pinned operator SSH transport."""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
from ssh_transport import private_target, proxy_options

REMOTE = r'''
import http.client, json, socket, ssl, subprocess
from urllib.request import build_opener, ProxyHandler

ADDRESS = "10.250.251.1"

def verify(host):
    try:
        local = build_opener(ProxyHandler({}))
        with local.open("http://127.0.0.1:49312/ready", timeout=5) as response:
            if response.status != 200:
                return 39
    except Exception:
        return 39
    try:
        addresses = json.loads(subprocess.check_output(
            ["/usr/sbin/ip", "-j", "-4", "address", "show", "dev", "lo"], timeout=5))
        if not any(info.get("local") == ADDRESS and info.get("prefixlen") == 32
                   for interface in addresses for info in interface.get("addr_info", [])):
            return 42
    except Exception:
        return 42
    try:
        with socket.create_connection((ADDRESS, 22), timeout=5) as connection:
            if not connection.recv(64).startswith(b"SSH-"):
                return 43
    except Exception:
        return 43
    try:
        connection = socket.create_connection((ADDRESS, 443), timeout=5)
    except ConnectionRefusedError:
        # Report only topology categories, never interface addresses or service logs.
        def bound(family):
            output = subprocess.check_output(
                ["/usr/bin/ss", "-Hln", "-t", family, "sport = :443"], timeout=5, text=True)
            return [line.split()[3].rsplit(":", 1)[0].strip("[]")
                    for line in output.splitlines() if len(line.split()) >= 5]
        try:
            ipv4, ipv6 = bound("-4"), bound("-6")
        except (OSError, subprocess.SubprocessError):
            return 48
        if ipv4 and not any(value in (ADDRESS, "*", "0.0.0.0") for value in ipv4):
            return 47
        if ipv4:
            return 56
        if ipv6:
            return 57
        running = subprocess.run(["systemctl", "is-active", "--quiet", "caddy.service"],
                                 check=False, capture_output=True, timeout=5).returncode == 0
        return 58 if running else 55
    except TimeoutError:
        return 49
    except OSError:
        return 50
    with connection:
        try:
            tls = ssl.create_default_context().wrap_socket(connection, server_hostname=host)
        except ssl.SSLCertVerificationError:
            return 45
        except TimeoutError:
            return 51
        except ssl.SSLError:
            return 52
        except OSError:
            return 53
        with tls as active:
            try:
                active.sendall(("GET /api/dashboard HTTP/1.1\r\nHost: " + host +
                             "\r\nConnection: close\r\n\r\n").encode("ascii"))
                response = http.client.HTTPResponse(active)
                response.begin()
                if response.status not in (401, 403):
                    return 46
            except (OSError, http.client.HTTPException):
                return 54
    return 0

def verify_ferry(host):
    try:
        with socket.create_connection((ADDRESS, 443), timeout=5) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as conn:
                conn.sendall(("GET / HTTP/1.1\r\nHost: " + host +
                              "\r\nConnection: close\r\n\r\n").encode("ascii"))
                response = http.client.HTTPResponse(conn)
                response.begin()
                return 0 if response.status == 200 and b"Ferry Express" in response.read(65536) else 59
    except (OSError, http.client.HTTPException):
        return 59


def gateway_listener_mode():
    # Read kernel listener metadata only; never read account/session files,
    # connect to the Gateway, or disclose addresses or account identifiers.
    try:
        output = subprocess.check_output(
            ["/usr/sbin/ss", "-Hln", "-t", "( sport = :4001 or sport = :4002 )"],
            timeout=5, text=True)
        ports = {line.split()[3].rsplit(":", 1)[-1]
                 for line in output.splitlines() if len(line.split()) >= 5}
        return {frozenset(): "no_listener", frozenset({"4001"}): "live_listener_only",
                frozenset({"4002"}): "paper_listener_only",
                frozenset({"4001", "4002"}): "both_listeners"}.get(frozenset(ports), "unknown")
    except (OSError, subprocess.SubprocessError):
        return "unknown"

if __name__ == "__main__":
    result = verify(__HOST__) or verify_ferry(__FERRY__)
    if result == 0:
        print(json.dumps({"gateway_listener_mode": gateway_listener_mode()}))
    raise SystemExit(result)

'''


def main():
    target, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    public = ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    if not public.is_global:
        raise ValueError("Unexpected existing public host")
    suffix = str(public).replace(".", "-") + ".sslip.io"
    script = REMOTE.replace("__HOST__", repr("rad-trader." + suffix)).replace("__FERRY__", repr("ferry-" + suffix))
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        known.touch(mode=0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options = proxy_options(root, target, jump, key, known, os.environ.get("RAD_DEPLOY_SSH_KEY"))
        command = ["ssh", *options, "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                   "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(known),
                   "-o", "ConnectTimeout=15", "ubuntu@" + target, "python3 -"]
        result = subprocess.run(command, input=script.encode(),
                                capture_output=True, timeout=50)
        if result.returncode == 0:
            try:
                data = json.loads(result.stdout)
                mode = data.get("gateway_listener_mode")
                if mode in {"no_listener", "paper_listener_only", "live_listener_only", "both_listeners", "unknown"}:
                    print(json.dumps({"gateway_listener_mode": mode}))
            except (ValueError, TypeError, AttributeError):
                pass
        return result.returncode if result.returncode in (0, 39, *range(42, 60)) else 24


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(20) from None
