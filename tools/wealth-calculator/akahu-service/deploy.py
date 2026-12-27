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
    files = {p.relative_to(root).as_posix(): base64.b64encode(p.read_bytes()).decode()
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
        "arm": host,
        "files": files, "version": version,
        "app": os.environ["WEALTH_AKAHU_APP_TOKEN"], "user": os.environ["WEALTH_AKAHU_USER_TOKEN"],
        "mortgage_refs": os.environ.get("WEALTH_AKAHU_MORTGAGE_REFS", ""),
        "rent_rules": os.environ.get("WEALTH_AKAHU_RENT_RULES", ""),
        "budget_discord": os.environ.get("WEALTH_BUDGET_DISCORD_URL", ""),
        "service": base64.b64encode((HERE / "expense_service.py").read_bytes()).decode(),
        "unit": base64.b64encode((HERE / "wealth-akahu.service").read_bytes()).decode(),
    }
    if not data["budget_discord"]:
        # The requested notification must not be silently shipped disabled.
        print("Budget notification configuration unavailable; deployment not performed.")
        raise SystemExit(20)
    template = (HERE / "remote_install.py").read_text()
    def remote_script(payload):
        return template.replace("DATA = None", "DATA = json.loads(" + repr(json.dumps(payload, separators=(",", ":"))) + ")", 1)
    probe = template + """
try:
    host=__HOST__
    version=__VERSION__
    existing_health(host,address=ALIASED)
    year=datetime.now(ZoneInfo("Pacific/Auckland")).year
    status,_,cache,body=tls_get(host,"/wealth-calculator/release.json")
    if status != 200 or "no-store" not in cache or json.loads(body).get("version")!=version:raise ValueError("Revision mismatch")
    response=tls_get(host,f"/wealth-calculator/api/expenses?year={year}")
    verify_report(*response,year,require_cash=True)
    reports=[json.loads(response[3])]
    historical=False
    try:
        previous=tls_get(host,f"/wealth-calculator/api/expenses?year={year-1}",timeout=65)
        verify_report(*previous,year-1,require_cash=True)
        reports.append(json.loads(previous[3]))
        historical=True
    except (ValueError,OSError,TimeoutError):
        pass
    verify_expense_shell(lambda path:tls_get(host,"/wealth-calculator"+path),version)
    verify_plan_response(*tls_get(host,"/wealth-calculator/api/plan"))
    print(json.dumps({"historical":historical,
        "mortgage_reference_seen":any(row.get("matchedMortgageReferences",0)>0 for row in reports),
        "drawdown_excluded":any(row.get("excludedLoanDrawdowns",0)>0 for row in reports),
        "internal_pairs_seen":any(row.get("matchedInternalPairs",0)>0 for row in reports),
        "wise_pairs_seen":any(row.get("matchedWisePairs",0)>0 for row in reports)}))
except Exception:
    raise SystemExit(36) from None
"""
    probe=probe.replace("__HOST__",repr(data["host"])).replace("__VERSION__",repr(version))
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        known.touch(mode=0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options = proxy_options(root, host, jump, key, known, os.environ["RAD_DEPLOY_SSH_KEY"])
        base = ["-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(known),
                "-o", "ConnectTimeout=15"]
        edge = ["ssh", *base, "ubuntu@" + jump, "sudo -n python3 -"]
        arm = ["ssh", *options, *base, "ubuntu@" + host, "python3 -"]
        def run(command, script, timeout):
            return subprocess.run(command,input=script.encode(),capture_output=True,timeout=timeout).returncode
        first=run(edge,remote_script(data),350)
        if first:
            raise SystemExit(first if 20 <= first <= 39 else 39)
        try:
            result=subprocess.run(arm,input=probe.encode(),capture_output=True,timeout=190)
            if result.returncode:raise ValueError("Private relay acceptance failed")
            evidence=json.loads(result.stdout)
            if set(evidence)!={"historical","mortgage_reference_seen","drawdown_excluded","internal_pairs_seen","wise_pairs_seen"} or any(type(v) is not bool for v in evidence.values()):
                raise ValueError("Invalid private acceptance evidence")
            confirmed=run(edge,remote_script({"phase":"confirm"}),60)
            if confirmed:raise ValueError("Private acceptance confirmation failed")
            # Even per-user match/exclusion booleans are private. Keep them
            # inside the protected probe, not the public workflow log.
            print("Private cash-flow API, persistent plan API and page acceptance passed.")
        except Exception:
            reverted=run(edge,remote_script({"phase":"rollback"}),60)
            raise SystemExit(37 if reverted else 36) from None



if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(20) from None
