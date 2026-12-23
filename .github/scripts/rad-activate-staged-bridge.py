"""Explicitly activate the already-tested, already-staged native bridge.

A normal auto-deploy only stages the JAR; an identical on-disk JAR does not
prove the active JVM loaded it. Owner-approved maintenance restarts exactly
the pre-existing Gateway unit, preserving rollback. No order API is invoked.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from ssh_transport import private_target, proxy_options
from gateway_bridge_host import validate_agent

REMOTE = r'''
import base64, fcntl, hashlib, importlib.util, json, os, pathlib, tempfile, zipfile
data=json.load(__import__("sys").stdin)
phase="helper"
try:
 with tempfile.TemporaryDirectory(prefix="rad-activate-staged-") as folder:
     source=pathlib.Path(folder)/"gateway_bridge_host.py"
     source.write_bytes(base64.b64decode(data["helper"],validate=True))
     spec=importlib.util.spec_from_file_location("reviewed_bridge",source)
     module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
     revision=data["revision"];digest=data["digest"]
     phase="host_lock"
     with open("/run/lock/rad-trader-deploy.lock","a") as lock:
         fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
         phase="installed_files"
         if any(p.is_symlink() or not p.is_file() for p in (module.AGENT,module.OPTIONS,module.CONFIG)):
             raise ValueError("Expected installed Gateway")
         phase="release"
         if json.loads(module.CURRENT.read_text())["revision"]!=revision:
             raise ValueError("Deployed release changed")
         phase="staged_artifact"
         raw=module.AGENT.read_bytes();module.validate_agent(raw,revision)
         if hashlib.sha256(raw).hexdigest()!=digest:
             raise ValueError("Native artifact does not match tested staged release")
         phase="java_options"
         if "-javaagent:"+str(module.AGENT)+"="+module.CONTROL not in module.OPTIONS.read_text().splitlines():
             raise ValueError("Unexpected native bridge configuration")
         phase="execution_guard"
         config=json.loads(module.CONFIG.read_text())
         if any(config.get(k,False) is not False for k in (
                 "strategy_execution_enabled","live_strategy_execution_enabled","live_enabled")):
             raise ValueError("Execution-enabled strategy Gateway cannot be interrupted")
         # The successful CI staged this reviewed JAR and its prior backup.
         # Validate the backup before accepting it as a rollback candidate.
         phase="rollback_candidate"
         previous=module.AGENT.with_suffix(".jar.previous")
         if previous.is_symlink() or not previous.is_file():
             raise ValueError("Missing previously staged rollback artifact")
         old=previous.read_bytes()
         if not old or len(old)>module.LIMIT:raise ValueError("Invalid rollback artifact")
         import io
         with zipfile.ZipFile(io.BytesIO(old)) as z:
             manifest=z.read("META-INF/MANIFEST.MF").decode("ascii").splitlines()
         revisions=[v.split(": ",1)[1] for v in manifest if v.startswith("Rad-Source-Revision: ")]
         if len(revisions)!=1:raise ValueError("Invalid previous revision")
         module.validate_agent(old,revisions[0])
         if data.get("diagnose_only") is True:
             print("NATIVE_PRECHECK=ready")
             raise SystemExit(0)
         phase="restart"
         try:
             module.restart()
         except Exception:
             module.replace_file(module.AGENT,old)
             module.restart()
             raise
 print("Exact staged bridge activated; Gateway login form verified.")
except Exception:
 print("NATIVE_PRECHECK="+phase)
 raise SystemExit(1)
'''

def main():
    revision=os.environ["RELEASE_SHA"]
    agent=Path(os.environ["RAD_GATEWAY_AGENT_JAR"]).read_bytes()
    validate_agent(agent,revision)
    payload=json.dumps({"revision":revision,"digest":hashlib.sha256(agent).hexdigest(),
                        "diagnose_only":os.environ.get("DIAGNOSE_ONLY")=="true",
                        "helper":base64.b64encode(Path("tools/ibkr-trader/deploy/gateway_bridge_host.py").read_bytes()).decode("ascii")}).encode()
    host,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder);key=root/"operator";known=root/"known_hosts"
        key.touch(mode=0o600);known.touch(mode=0o600)
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n")
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        opts=proxy_options(root,host,jump,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
        import shlex
        result=subprocess.run(["ssh",*opts,"-T","-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
                               "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),
                               "-o","ConnectTimeout=15","ubuntu@"+host,"sudo -n /usr/bin/python3 -I -c "+shlex.quote(REMOTE)],
                              input=payload,capture_output=True,check=False,timeout=420)
        receipt=result.stdout.strip()
        known={b"NATIVE_PRECHECK="+p for p in (
            b"ready", b"helper", b"host_lock", b"installed_files", b"release",
            b"staged_artifact", b"java_options", b"execution_guard", b"rollback_candidate", b"restart")}
        if receipt in known:
            print(receipt.decode("ascii"))
            if result.returncode or os.environ.get("DIAGNOSE_ONLY")!="true" or receipt!=b"NATIVE_PRECHECK=ready":
                raise SystemExit(1)
            return
        if result.returncode or receipt!=b"Exact staged bridge activated; Gateway login form verified.":
            print("NATIVE_PRECHECK=transport_or_receipt")
            raise SystemExit(1)
        print("Exact staged bridge activated; Gateway login form verified.")


if __name__=="__main__":
    try: main()
    except Exception: print("NATIVE_PRECHECK=local_or_transport");raise SystemExit(1)
