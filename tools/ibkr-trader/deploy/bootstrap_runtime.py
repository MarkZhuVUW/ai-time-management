"""Explicit one-time root setup over the already verified private network.

Normal deployments never receive this operator key or replace root receiver code.
"""
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT_FILES = {"receiver.py", "setup-ci.sh", "rad-trader.service"}

REMOTE = r'''
import base64, fcntl, importlib.util, json, os, pathlib, pwd, secrets, shutil, subprocess, tempfile
data = json.loads(__DATA__)
assert os.geteuid() == 0
def run(args):
    return subprocess.run(args,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=90).stdout
try: identity = pwd.getpwnam("rad-trader")
except KeyError:
    run(["useradd","--system","--home","/var/lib/rad-trader","--shell","/usr/sbin/nologin","rad-trader"])
    identity = pwd.getpwnam("rad-trader")
directory = pathlib.Path("/var/lib/rad-trader")
if directory.is_symlink(): raise RuntimeError("Private runtime directory cannot be a symlink")
directory.mkdir(mode=0o700,exist_ok=True)
os.chown(directory,identity.pw_uid,identity.pw_gid)
directory.chmod(0o700)
config_path = directory / "config.json"
if config_path.is_symlink(): raise RuntimeError("Private configuration cannot be a symlink")
if config_path.exists():
    config = json.loads(config_path.read_text())
    if config.get("origin") != data["origin"] or config.get("tailnet_user") != data["owner"]:
        raise RuntimeError("Existing private identity config requires explicit review")
else:
    config = {"origin": data["origin"], "tailnet_user": data["owner"], "account": None,
              "contracts": {}, "fee_bounds": {"USD":"5","NZD":"5","AUD":"5"},
              "max_order_nzd":"1", "live_enabled":False, "state_file":str(directory / "submission-fence.json"),
              "history_file":None,"port":8787}
    descriptor = os.open(config_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(descriptor,"w") as stream: json.dump(config,stream)
    os.chown(config_path,identity.pw_uid,identity.pw_gid)
environment = pathlib.Path("/etc/rad-trader.env")
if environment.is_symlink(): raise RuntimeError("Private environment cannot be a symlink")
if not environment.exists():
    descriptor = os.open(environment,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(descriptor,"w") as stream:
        stream.write("RAD_CONFIG=" + str(config_path) + "\nRAD_PASSWORD=" + secrets.token_urlsafe(40) + "\n")
with tempfile.TemporaryDirectory(prefix="rad-runtime-bootstrap-") as folder:
    root = pathlib.Path(folder)
    if set(data["root_files"]) != {"receiver.py","setup-ci.sh","rad-trader.service"}:
        raise RuntimeError("Unexpected privileged setup files")
    for name,encoded in data["root_files"].items():
        target = root / name
        target.write_bytes(base64.b64decode(encoded,validate=True))
        target.chmod(0o755 if name.endswith((".py",".sh")) else 0o644)
    public = root / "ci.pub"
    public.write_text(data["deploy_public_key"] + "\n")
    run(["bash",str(root / "setup-ci.sh"),str(public)])
    shutil.copyfile(root / "rad-trader.service","/etc/systemd/system/rad-trader.service")
    os.chmod("/etc/systemd/system/rad-trader.service",0o644)
    run(["systemctl","daemon-reload"])
    run(["systemctl","enable","rad-trader.service"])
    spec = importlib.util.spec_from_file_location("reviewed_receiver",root / "receiver.py")
    receiver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(receiver)
    raw = base64.b64decode(data["release"],validate=True)
    revision,files,manifest = receiver.unpack(raw)
    if revision != data["revision"]: raise RuntimeError("Release SHA mismatch")
    pathlib.Path("/opt/rad-trader/releases").mkdir(parents=True,exist_ok=True)
    with open("/run/lock/rad-trader-deploy.lock","w") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        receiver.deploy(raw)
    run(["tailscale","serve","--bg","--https=443","http://127.0.0.1:8787"])
    if not shutil.which("curl"): raise RuntimeError("curl is required for private TLS verification")
    host = data["origin"].removeprefix("https://")
    base = ["curl","--silent","--show-error","--fail","--max-time","30",
            "--resolve",host + ":443:" + data["host"]]
    health = json.loads(run(base + [data["origin"] + "/health"]))
    if health.get("service") != "rad-trader": raise RuntimeError("Private TLS health failed")
    # This node is tagged, so Serve must strip a forged owner header and deny SSO.
    status = run(["curl","--silent","--show-error","--max-time","30","--output","/dev/null",
                  "--write-out","%{http_code}","--resolve",host + ":443:" + data["host"],
                  "--header","Tailscale-User-Login: " + data["owner"],data["origin"] + "/api/session"]).decode()
    if status != "401": raise RuntimeError("Proxy identity spoofing was not rejected")
    print(json.dumps({"runtime_installed":True,"revision":revision,"private_https_verified":True,
                      "spoofed_identity_rejected":True,"broker_configured":config.get("account") is not None,
                      "live_enabled":config.get("live_enabled") is True}))
'''


def payload(release):
    if os.environ.get("RAD_DEPLOY_JUMP_HOST"):
        raise ValueError("ARM runtime uses the reviewed migration setup; shared-host bootstrap is disabled")
    revision = os.environ["RELEASE_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected tested SHA")
    host = os.environ["RAD_DEPLOY_HOST"]
    if ipaddress.ip_address(host) not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("Bootstrap is restricted to the private tailnet")
    origin = os.environ["RAD_PRIVATE_ORIGIN"]
    if not re.fullmatch(r"https://rad-trader[.]tail[a-z0-9]+[.]ts[.]net", origin):
        raise ValueError("Unexpected private HTTPS origin")
    owner = os.environ["RAD_TAILNET_USER"]
    if "@" not in owner or any(c.isspace() for c in owner):
        raise ValueError("Expected one verified tailnet owner")
    source = Path(__file__).resolve().parent
    return {"revision":revision,"host":host,"origin":origin,"owner":owner,
            "release":base64.b64encode(Path(release).read_bytes()).decode(),
            "root_files":{name:base64.b64encode((source / name).read_bytes()).decode() for name in ROOT_FILES}}


def main():
    if len(sys.argv) != 2:
        raise ValueError("Pass the tested same-run release artifact")
    data = payload(sys.argv[1])
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        key = root / "operator"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip() + "\n")
        key.chmod(0o600)
        ci_key = root / "ci"
        ci_key.write_text(os.environ["RAD_DEPLOY_SSH_KEY"].rstrip() + "\n")
        ci_key.chmod(0o600)
        data["deploy_public_key"] = subprocess.check_output(["ssh-keygen","-y","-f",str(ci_key)],text=True).strip()
        hosts = root / "known_hosts"
        hosts.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        command = ["ssh","-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
                   "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile=" + str(hosts),
                   "-o","ConnectTimeout=15","ubuntu@" + data["host"],"sudo -n python3 -"]
        response = subprocess.run(command,input=REMOTE.replace("__DATA__",repr(json.dumps(data))).encode(),
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=600)
        if response.returncode:
            # Root runtime never prints credentials; omit payload/exception command arguments.
            diagnostic = response.stderr.decode(errors="replace")[-500:]
            diagnostic = diagnostic.replace(data["host"],"[host]").replace(data["owner"],"[owner]")
            print(json.dumps({"runtime_bootstrap_failed":True,"diagnostic":diagnostic}))
            return 1
        print(response.stdout.decode().strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
