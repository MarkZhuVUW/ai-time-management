"""Explicit owner-dispatched installer; uses the reviewed private operator route once."""
import base64
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from ssh_transport import private_target

REMOTE = """
import base64, json, pathlib, subprocess, sys, tempfile
payload=json.load(sys.stdin)
with tempfile.TemporaryDirectory(prefix="rad-https-check-") as folder:
    installer=pathlib.Path(folder)/"https_check_host.py"
    installer.write_bytes(base64.b64decode(payload.pop("installer"), validate=True))
    result=subprocess.run(["/usr/bin/python3","-I",str(installer)],
                   input=json.dumps(payload).encode(), timeout=170)
    raise SystemExit(result.returncode if result.returncode in (30,31,32) else 1 if result.returncode else 0)
"""


def main():
    if (os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.environ.get("GITHUB_REF") != "refs/heads/master"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise ValueError("An explicit owner-authorized maintenance dispatch is required")
    host, jump = private_target(os.environ["RAD_DEPLOY_HOST"], os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    ingress=jump or host
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        operator, deploy, known = (root/name for name in ("operator", "deploy", "known_hosts"))
        for path, secret in ((operator, "RAD_OCI_ADMIN_SSH_KEY"), (deploy, "RAD_DEPLOY_SSH_KEY"),
                             (known, "RAD_DEPLOY_KNOWN_HOSTS")):
            path.write_text(os.environ[secret].rstrip() + "\n");path.chmod(0o600)
        public = " ".join(subprocess.check_output(["ssh-keygen", "-y", "-f", str(deploy)],
                                         timeout=10, stderr=subprocess.DEVNULL).decode().split()[:2])
        payload = json.dumps({
            "installer": base64.b64encode(Path(__file__).with_name("https_check_host.py").read_bytes()).decode(),
            "relay": base64.b64encode(Path(__file__).with_name("https_check_relay.py").read_bytes()).decode(),
            "public_host": os.environ["RAD_OCI_PUBLIC_HOST"],
            "revision": os.environ["RELEASE_SHA"], "key": public,"target":host,"edge":bool(jump),
        }).encode()
        # The existing private TLS ingress is the edge if the app was
        # migrated to a separate ARM host. Connect to it directly via tailnet.
        options=[]
        result=subprocess.run(["ssh", *options, "-T", "-i", str(operator), "-o", "BatchMode=yes",
                        "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                        "-o", "UserKnownHostsFile=" + str(known), "-o", "ConnectTimeout=15",
                        "ubuntu@" + ingress, "sudo -n /usr/bin/python3 -I -c " + shlex.quote(REMOTE)],
                       input=payload,timeout=200,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if result.returncode:
            raise SystemExit(result.returncode if result.returncode in (30,31,32) else 33)

        # Prove the newly authorized identity cannot execute a shell or
        # use a raw SSH forwarding channel. No broker credentials or
        # real orders are involved; successful TLS is checked separately.
        checkdir=root/"negative-checks";checkdir.mkdir(mode=0o700)
        check_options=[]
        base=["ssh",*check_options,"-T","-i",str(deploy),"-o","BatchMode=yes",
              "-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes",
              "-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15"]
        try:
            for check in (["rad-check@"+ingress,"id"],["-W","127.0.0.1:17443","rad-check@"+ingress]):
                denied=subprocess.run(base+check,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL,timeout=25)
                if denied.returncode==0:
                    raise ValueError("Unexpected non-HTTPS access")
        except (ValueError,subprocess.TimeoutExpired):
            # Safety rollback: revoke just the new check identity. Existing
            # owner and forced deploy keys remain untouched.
            subprocess.run(["ssh",*options,"-T","-i",str(operator),"-o","BatchMode=yes",
                            "-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes",
                            "-o","UserKnownHostsFile="+str(known),"ubuntu@"+ingress,
                            "sudo -n /bin/rm -f -- /var/lib/rad-check/.ssh/authorized_keys"],
                           check=True,timeout=30,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            raise SystemExit(34)


if __name__ == "__main__":
    main()
