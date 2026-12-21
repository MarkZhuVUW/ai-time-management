"""One-time owner-authorized release of an existing verified Paper-only resident slot.
No account identifiers, raw command output, credentials or session details leave host.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REMOTE = r'''
import json, os, pwd, re, stat, subprocess
from pathlib import Path

STATE = Path("/var/lib/rad-trader/resident-session.json")
CONFIG = Path("/var/lib/rad-trader/config.json")
SERVICE = "rad-trader.service"

def command(*args, timeout=20):
    return subprocess.check_output(args, timeout=timeout, stderr=subprocess.DEVNULL)

def ports():
    lines = command("/usr/sbin/ss", "-Hln", "-t", "( sport = :4001 or sport = :4002 )").decode().splitlines()
    return {line.split()[3].rsplit(":",1)[-1] for line in lines if len(line.split()) >= 5}

def identity():
    try:
        info = STATE.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != pwd.getpwnam("rad-trader").pw_uid:
        raise RuntimeError("Invalid resident state")
    data = json.loads(STATE.read_text())
    value = data.get("account")
    if not isinstance(value, str) or not re.fullmatch(r"(?:U|DU|DUR)[0-9]+", value):
        raise RuntimeError("Invalid resident identity")
    return value

def paper(value):
    return isinstance(value, str) and re.fullmatch(r"(?:DU|DUR)[0-9]+", value) is not None

def release_existing():
    if os.geteuid() != 0:
        raise RuntimeError("Operator privilege required")
    cfg = json.loads(CONFIG.read_text())
    slots = cfg.get("tenant_slots")
    if cfg.get("resident_gateway") is not True or not isinstance(slots,list) or len(slots)!=1 or slots[0].get("name")!="primary" or slots[0].get("port")!=4001 or slots[0].get("paper_port",4002)!=4002:
        raise RuntimeError("Unknown resident configuration")
    account, active = identity(), ports()
    # Leave Live or absent sessions untouched. Ambiguous state is not success.
    if active == {"4001"} and account and not paper(account):
        return
    if account is None and not active:
        return
    if not paper(account) or active != {"4002"}:
        raise RuntimeError("Cannot prove current session is exclusively Paper")
    command("/usr/bin/systemctl", "is-active", "--quiet", SERVICE)
    # Hold the web entry point closed so a new owner login cannot race release.
    command("/usr/bin/systemctl", "stop", SERVICE, timeout=60)
    try:
        if identity() != account or ports() != {"4002"}:
            raise RuntimeError("Paper identity or listener changed; no release")
        command("/usr/sbin/runuser", "-u", "rad-trader", "--", "/usr/bin/python3", "-c",
                "import sys; sys.path.insert(0, '/opt/rad-trader/current'); from rad.tenant import ResetClient; ResetClient().call('release','primary')",
                timeout=100)
        if ports() or identity() != account:
            raise RuntimeError("Native release could not be verified")
        STATE.unlink()
    finally:
        command("/usr/bin/systemctl", "start", SERVICE, timeout=60)
    # Verify web service and deny a lingering account after normal rewarm.
    command("/usr/bin/systemctl", "is-active", "--quiet", SERVICE)
    if identity() is not None or ports():
        raise RuntimeError("Old broker session still present")

if __name__ == "__main__":
    try:
        release_existing()
    except Exception:
        raise SystemExit(61) from None
'''

def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
    from ssh_transport import private_target, proxy_options
    target, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key, known = root / "operator", root / "known_hosts"
        key.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n")
        known.touch(mode=0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options = proxy_options(root, target, jump, key, known, os.environ.get("RAD_DEPLOY_SSH_KEY"))
        result = subprocess.run(["ssh", *options, "-i", str(key), "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "UserKnownHostsFile="+str(known), "-o", "ConnectTimeout=15",
            "ubuntu@"+target, "sudo -n /usr/bin/python3 -"], input=REMOTE.encode(),
            capture_output=True, timeout=260)
        return 0 if result.returncode==0 else 61

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(61) from None
