"""Temporary protected Paper-only browser acceptance transport."""
import ipaddress, json, os, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"tools/ibkr-trader/deploy"))
from ssh_transport import private_target,proxy_options
from private_acceptance import wait_ready
def main():
    try:
        assert os.environ.get("GITHUB_REF")=="refs/heads/master"
        assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
        public=ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
        assert public.is_global
        name="rad-trader."+str(public).replace(".","-")+".sslip.io"
        target,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
        user_env={k:v for k,v in os.environ.items() if not k.startswith(("RAD_","GITHUB_","ACTIONS_"))}
        for k in ("RAD_VIEW_PASSWORD","RAD_PAPER_ACCEPTANCE_CREDENTIALS","RAD_EXPECTED_RELEASE"):
            assert os.environ.get(k)
            user_env[k]=os.environ[k]
        user_env["RAD_ACCEPTANCE_ORIGIN"]="https://"+name
        user_env["NO_PROXY"]=user_env["no_proxy"]=name
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);key=root/"operator";known=root/"known_hosts"
            key.touch(mode=0o600);key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n")
            known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
            options=proxy_options(root,target,jump,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
            command=["sudo","-n","/usr/bin/ssh",*options,"-N","-T","-i",str(key),
                     "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),
                     "-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","ConnectTimeout=15",
                     "-o","ExitOnForwardFailure=yes","-o","ServerAliveInterval=15",
                     "-L","127.0.0.1:443:10.250.251.1:443","ubuntu@"+target]
            transport_env={k:v for k,v in os.environ.items() if k not in {"RAD_VIEW_PASSWORD","RAD_PAPER_ACCEPTANCE_CREDENTIALS"}}
            with subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=transport_env) as link:
                try:
                    wait_ready(link,name)
                    for path in root.iterdir():path.unlink()
                    child=Path(__file__).with_name("rad_fresh_paper_browser.py")
                    result=subprocess.run([sys.executable,str(child)],env=user_env,timeout=570)
                    return result.returncode
                finally:link.terminate()
    except Exception as exc:
        print("RAD_FRESH_PAPER_TRANSPORT="+type(exc).__name__,flush=True)
        return 1
if __name__=="__main__":raise SystemExit(main())
