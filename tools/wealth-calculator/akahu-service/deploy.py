"""Deploy only the tested Wealth artifact to the existing pinned private host."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/ibkr-trader/deploy"))

HERE = Path(__file__).resolve().parent


def package(site):
    root = Path(site).resolve(strict=True)
    manifest = json.loads((root / "release.json").read_text())
    version = manifest["version"]
    if len(version) != 12 or any(c not in "0123456789abcdef" for c in version):
        raise ValueError("Invalid tested release")
    paths = list(root.rglob("*"))
    if any(path.is_symlink() for path in paths):
        raise ValueError("Unsafe staged path")
    files = {str(p.relative_to(root)): base64.b64encode(p.read_bytes()).decode()
             for p in paths if p.is_file()}
    expected = {"index.html", "retirement.html", "expenses.html", "overview.html", "release.json", "sw.js",
                manifest["worker"], "app.mjs", f"assets/{version}/expenses.mjs",
                f"assets/{version}/expense-model.mjs", f"assets/{version}/expenses.css"}
    if not expected <= set(files) or any(
            name.startswith(".") or ".." in Path(name).parts or
            any(part.startswith(".") for part in Path(name).parts)
            for name in files):
        raise ValueError("Staged release incomplete")
    if any(not (name in expected or name.startswith("assets/" + version + "/"))
           for name in files):
        raise ValueError("Unexpected staged content")
    return files, version


def main():
    from ssh_transport import private_target, proxy_options
    if os.environ.get("GITHUB_REF") != "refs/heads/master" or os.environ.get("GITHUB_EVENT_NAME") not in {"workflow_dispatch", "push"}:
        raise ValueError("Only guarded master release")
    host, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    public = ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    if not public.is_global or not jump:
        raise ValueError("Require existing private topology")
    # No changes if any public ingress has reappeared.
    for port in (22, 80, 443):
        try:
            sock = socket.create_connection((str(public), port), timeout=4)
        except OSError:
            continue
        else:
            sock.close()
            raise ValueError("Public ingress reachable")
    files, version = package(os.environ["WEALTH_STAGE"])
    data = {
        "host": "rad-trader." + str(public).replace(".", "-") + ".sslip.io",
        "files": files, "version": version,
        "app": os.environ["WEALTH_AKAHU_APP_TOKEN"], "user": os.environ["WEALTH_AKAHU_USER_TOKEN"],
        "service": base64.b64encode((HERE / "expense_service.py").read_bytes()).decode(),
        "unit": base64.b64encode((HERE / "wealth-akahu.service").read_bytes()).decode(),
    }
    template = (HERE / "remote_install.py").read_text()
    script = template.replace("DATA = None", "DATA = json.loads(" + repr(json.dumps(data, separators=(",", ":"))) + ")", 1)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        known.touch(mode=0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options = proxy_options(root, host, jump, key, known, os.environ["RAD_DEPLOY_SSH_KEY"])
        command = ["ssh", *options, "-i", str(key), "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                   "-o", "UserKnownHostsFile=" + str(known), "-o", "ConnectTimeout=15",
                   "ubuntu@" + host, "sudo -n python3 -"]
        result = subprocess.run(command, input=script.encode(), capture_output=True, timeout=350)
        if result.returncode:
            # Only the stage code is non-sensitive; no raw output is emitted.
            code = result.returncode if 20 <= result.returncode <= 39 else 39
            raise SystemExit(code)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(20) from None
