"""Dispatch only the reviewed bridge updater to the existing private host."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from gateway_bridge_host import validate_agent
from ssh_transport import private_target, proxy_options

REMOTE = """
import base64, json, pathlib, subprocess, sys, tempfile
payload=json.load(sys.stdin)
with tempfile.TemporaryDirectory(prefix="rad-bridge-") as folder:
    installer=pathlib.Path(folder)/"gateway_bridge_host.py"
    installer.write_bytes(base64.b64decode(payload.pop("installer"), validate=True))
    subprocess.run(["/usr/bin/python3","-I",str(installer)],
                   input=json.dumps(payload).encode(), check=True, timeout=510)
"""


def main():
    revision = os.environ["RELEASE_SHA"]
    raw = Path(os.environ["RAD_GATEWAY_AGENT_JAR"]).read_bytes()
    validate_agent(raw, revision)
    host, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    # Only the fixed host-side installer and this run's JAR cross the transport.
    installer = Path(__file__).with_name("gateway_bridge_host.py")
    defer=os.environ.get("RAD_GATEWAY_DEFER_RESTART","false")
    if defer not in {"true","false"}:raise ValueError("Invalid bridge maintenance mode")
    payload = json.dumps({
        **({"defer_restart":True} if defer=="true" else {}),
        "installer": base64.b64encode(installer.read_bytes()).decode("ascii"),
        "encoded": base64.b64encode(raw).decode("ascii"), "revision": revision,
        "digest": hashlib.sha256(raw).hexdigest(),
    }).encode()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options = proxy_options(root, host, jump, key, known, os.environ.get("RAD_DEPLOY_SSH_KEY"))
        subprocess.run(["ssh", *options, "-T", "-i", str(key), "-o", "BatchMode=yes",
                        "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                        "-o", "UserKnownHostsFile=" + str(known), "-o", "ConnectTimeout=15",
                        "ubuntu@" + host, "sudo -n /usr/bin/python3 -I -c " + shlex.quote(REMOTE)],
                       input=payload, timeout=540, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
