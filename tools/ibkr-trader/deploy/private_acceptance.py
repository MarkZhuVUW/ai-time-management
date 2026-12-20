"""Run the unchanged TLS/browser checks on a disposable maintenance runner.

Only the owner-dispatched operator job can use this route. No remote command,
remote listeners, ingress edits, broker credentials or TLS exceptions.
"""
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from ssh_transport import private_target, proxy_options

LOCAL = "127.0.0.1"
PRIVATE = "10.250.251.1"


def run():
    if (os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.environ.get("GITHUB_REF") != "refs/heads/master"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise ValueError("Expected an attended release on a disposable runner")
    public = ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    if not public.is_global:
        raise ValueError("Unexpected TLS name")
    name = "rad-trader." + str(public).replace(".", "-") + ".sslip.io"
    target, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    # Only the browser process receives the viewer settings. Keep SSH secrets
    # out of its environment and remove key files before launching Chromium.
    browser_env = {k: v for k, v in os.environ.items() if not k.startswith(("RAD_", "GITHUB_", "ACTIONS_"))}
    for key in ("RAD_OCI_PUBLIC_HOST", "RAD_VIEW_PASSWORD", "RAD_TURNSTILE_SITEKEY", "RAD_EXPECTED_RELEASE"):
        browser_env[key] = os.environ.get(key, "")
    browser_env["RAD_CHECK_PRIVATE_ROUTE"] = "maintenance"
    browser_env["NO_PROXY"] = browser_env["no_proxy"] = name
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options = proxy_options(root, target, jump, key, known, os.environ.get("RAD_DEPLOY_SSH_KEY"))
        # Port 443 preserves the exact HTTPS Origin required by the CSRF checks.
        # The fixed loopback mapping exists only on the ephemeral hosted VM.
        command = ["sudo", "-n", "/usr/bin/ssh", *options, "-N", "-T",
                   "-i", str(key), "-o", "StrictHostKeyChecking=yes",
                   "-o", "UserKnownHostsFile=" + str(known), "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=15",
                   "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
                   "-L", LOCAL + ":443:" + PRIVATE + ":443", "ubuntu@" + target]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as link:
            try:
                wait_ready(link, name)
                for path in root.iterdir():
                    path.unlink()
                script = Path(__file__).resolve().parents[1] / "tests" / "live_overview.py"
                subprocess.run([sys.executable, str(script)], env=browser_env, check=True, timeout=355)
            finally:
                link.terminate()


def run_ci():
    """Ordinary CI uses only the previously installed HTTPS-only identity."""
    if (os.environ.get("GITHUB_EVENT_NAME") not in {"push","schedule","workflow_dispatch"}
            or os.environ.get("GITHUB_REF") != "refs/heads/master"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise ValueError("Expected a disposable master CI runner")
    public = ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    if not public.is_global:
        raise ValueError("Unexpected TLS name")
    name = "rad-trader." + str(public).replace(".", "-") + ".sslip.io"
    host,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    payload=json.dumps({"host":host,"jump":jump,"key":os.environ["RAD_DEPLOY_SSH_KEY"],
                        "known":os.environ["RAD_DEPLOY_KNOWN_HOSTS"]}).encode()
    browser_env={k:v for k,v in os.environ.items() if not k.startswith(("RAD_","GITHUB_","ACTIONS_"))}
    for key in ("RAD_OCI_PUBLIC_HOST","RAD_TURNSTILE_SITEKEY","RAD_EXPECTED_RELEASE"):
        browser_env[key]=os.environ.get(key,"")
    browser_env["RAD_CHECK_PRIVATE_ROUTE"]="relay"  # exact TLS name at loopback
    browser_env["NO_PROXY"]=browser_env["no_proxy"]=name
    # One root-owned endpoint, no admin key and no SSH forwarding to target.
    command=["sudo","-n","/usr/bin/python3","-I",str(Path(__file__).with_name("https_check_proxy.py"))]
    with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as link:
        try:
            link.stdin.write(payload);link.stdin.close()
            wait_ready(link,name)
            script=Path(__file__).resolve().parents[1]/"tests"/"live_overview.py"
            subprocess.run([sys.executable,str(script)],env=browser_env,check=True,timeout=355)
        finally:
            link.terminate()


def wait_ready(link, name):
    import ssl
    deadline = time.monotonic() + 40
    context = ssl.create_default_context()
    while time.monotonic() < deadline:
        if link.poll() is not None:
            raise RuntimeError("Private transport closed")
        try:
            with socket.create_connection((LOCAL, 443), timeout=5) as connection:
                with context.wrap_socket(connection, server_hostname=name):
                    pass
            break
        except ssl.SSLCertVerificationError:
            raise
        except OSError:
            time.sleep(1)
    else:
        raise TimeoutError("Private HTTPS unavailable")
    subprocess.run(["sudo", "-n", "tee", "-a", "/etc/hosts"],
                   input=("\n" + LOCAL + " " + name + "\n").encode(),
                   stdout=subprocess.DEVNULL, check=True, timeout=5)


if __name__ == "__main__":
    if sys.argv[1:]==["--ci"]:run_ci()
    elif not sys.argv[1:]:run()
    else:raise SystemExit(2)
