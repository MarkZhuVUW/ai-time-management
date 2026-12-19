"""Install the reviewed broker-only migration using existing pinned private SSH."""
import base64
import ipaddress
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.request import urlopen
from ssh_transport import private_target, proxy_options

FILES=("tenant_supervisor.py","activate_broker_only.py","configure_captcha.py")
REMOTE="""import base64,json,pathlib,subprocess,tempfile
data=json.loads(__DATA__)
if set(data['files'])!={'tenant_supervisor.py','activate_broker_only.py','configure_captcha.py'}:raise SystemExit(1)
with tempfile.TemporaryDirectory(prefix='rad-tenant-setup-') as folder:
    root=pathlib.Path(folder)
    for name,value in data['files'].items():
        raw=base64.b64decode(value,validate=True)
        if len(raw)>50000:raise SystemExit(1)
        compile(raw,name,'exec')
        (root/name).write_bytes(raw)
    result=subprocess.run(['/usr/bin/python3',str(root/'activate_broker_only.py'),data['revision']],timeout=540)
    if result.returncode:raise SystemExit(result.returncode)
    result=subprocess.run(['/usr/bin/python3',str(root/'configure_captcha.py')],input=json.dumps(data['captcha']).encode(),timeout=140)
    raise SystemExit(result.returncode)
"""
def main():
    revision=os.environ["RELEASE_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}",revision):raise ValueError("Invalid release")
    host,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    captcha={name:os.environ.get(name,"") for name in ("RAD_TURNSTILE_SITEKEY","RAD_TURNSTILE_SECRET")}
    if not all(captcha.values()):raise ValueError("Required Turnstile repository secrets are missing")
    payload={"revision":revision,"captcha":captcha,"files":{name:base64.b64encode(Path(__file__).with_name(name).read_bytes()).decode() for name in FILES}}
    with tempfile.TemporaryDirectory() as folder:
        key,known=Path(folder)/"operator",Path(folder)/"known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n");key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        proxy=proxy_options(Path(folder),host,jump,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
        command=["ssh",*proxy,"-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
                 "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15",
                 "ubuntu@"+host,"sudo -n python3 -"]
        result=subprocess.run(command,input=REMOTE.replace("__DATA__",repr(json.dumps(payload))).encode(),stderr=subprocess.DEVNULL,timeout=600)
    return result.returncode
if __name__=="__main__":raise SystemExit(main())
