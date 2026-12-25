"""Invoke the pre-existing private Ferry operator SSH path; no bootstrap or keys."""
import base64
import ipaddress
import json
import os
import subprocess
import tempfile
from pathlib import Path


def main():
    public=ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    private=ipaddress.IPv4Address(os.environ["RAD_DEPLOY_HOST"])
    if not public.is_global or private not in ipaddress.ip_network("100.64.0.0/10"):
        raise RuntimeError("Invalid pinned Ferry host")
    root=Path(__file__).resolve().parent
    payload={"host":"ferry-"+str(public).replace(".","-")+".sslip.io",
             "proxy":base64.b64encode((root/"proxy.py").read_bytes()).decode()}
    script=(root/"proxy_runtime_release.py").read_text()+"\nmain(json.loads("+repr(json.dumps(payload))+"))\n"
    with tempfile.TemporaryDirectory() as folder:
        identity=Path(folder)/"operator"; known=Path(folder)/"known_hosts"
        identity.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n"); identity.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        result=subprocess.run(["ssh","-i",str(identity),"-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15","ubuntu@"+str(private),"sudo -n python3 -"],input=script.encode(),capture_output=True,timeout=300)
        if result.returncode:
            # Do not forward arbitrary SSH output, paths or upstream responses.
            if b"Ferry rollback verification failed" in result.stderr:
                raise RuntimeError("Ferry rollback verification failed")
            if b"previous runtime restored" in result.stderr:
                raise RuntimeError("Ferry proxy release reverted; previous runtime restored")
            raise RuntimeError("Ferry-only maintenance preflight or protected operation failed")
        print("Ferry-only private proxy release verified",flush=True)


if __name__=="__main__":
    main()
