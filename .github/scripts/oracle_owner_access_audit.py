"""Read-only audit of interactive SSH principals, without exporting keys or account names."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
from ssh_transport import private_target, proxy_options

REMOTE = r'''
import base64, grp, hashlib, json, pathlib, pwd, shlex, subprocess

def keys(text):
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        fields=shlex.split(stripped)
        for i, kind in enumerate(fields[:-1]):
            if kind.startswith(("ssh-","ecdsa-","sk-")):
                blob=base64.b64decode(fields[i+1],validate=True)
                yield hashlib.sha256(blob).hexdigest(), " ".join(fields[:i])
                break
        else:
            raise ValueError("Unrecognized authorized key")

def permitted(role,digest,opts,expected,shell=""):
    if role=="ubuntu":
        return digest==expected["operator"]
    if role not in ("rad-deploy","rad-jump") or digest!=expected["ci"]:
        return False
    flags=set(opts.split(","))
    if role=="rad-jump":
        opens={flag for flag in flags if flag.startswith("permitopen=")}
        no_shell=(shell.endswith(("/nologin","/false")) or
                  bool(flags&{"command=/bin/false","command=/usr/sbin/nologin"}))
        return "restrict" in flags and no_shell and opens=={"permitopen="+expected["arm"]+":22"}
    return "restrict" in flags and "command=sudo -n /usr/local/sbin/rad-trader-deploy" in flags and (
        "port-forwarding" not in flags and not any(flag.startswith("permitopen=") for flag in flags))

def audit(expected):
    results=subprocess.check_output(["/usr/sbin/sshd","-T"],timeout=8,text=True)
    ssh=dict(line.split(maxsplit=1) for line in results.splitlines() if " " in line)
    if any(ssh.get(key)!="no" for key in ("passwordauthentication","kbdinteractiveauthentication","hostbasedauthentication")):
        return 81
    if any(ssh.get(key,"none")!="none" for key in ("authorizedkeyscommand","trustedusercakeys","authorizedprincipalscommand")):
        return 82
    files=ssh.get("authorizedkeysfile","").split()
    if not files or not set(files)<={".ssh/authorized_keys",".ssh/authorized_keys2"}:
        return 82
    seen_operator=False
    issues=set()
    for account in pwd.getpwall():
        # With direct root login disabled, its cloud-init recovery entry cannot authenticate.
        if account.pw_name=="root" and ssh.get("permitrootlogin")=="no":
            continue
        for file in files:
            target=pathlib.Path(account.pw_dir)/file
            if target.is_symlink():
                return 106
            if not target.is_file():
                continue
            for digest,opts in keys(target.read_text()):
                if permitted(account.pw_name,digest,opts,expected,account.pw_shell):
                    seen_operator |= account.pw_name=="ubuntu"
                else:
                    issues.add({"ubuntu":101,"root":102,"rad-deploy":103,
                                "rad-jump":104}.get(account.pw_name,105))
    if not seen_operator:
        return 107
    if issues:
        return min(issues)
    for group in ("sudo","adm","docker","lxd","disk"):
        try:
            members=grp.getgrnam(group).gr_mem
        except KeyError:
            continue
        if not set(members)<={"root","ubuntu"}:
            return 84
    return 0

if __name__=="__main__":
    try:
        raise SystemExit(audit(json.loads(__DATA__)))
    except Exception:
        raise SystemExit(85) from None
'''


def fingerprint(path):
    public=subprocess.check_output(["ssh-keygen","-y","-f",str(path)],timeout=8,text=True)
    return hashlib.sha256(base64.b64decode(public.split()[1],validate=True)).hexdigest()


def main():
    arm, edge=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    if not edge:
        return 85
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        key,ci,known=(root / name for name in ("operator","ci","known_hosts"))
        for path,env in ((key,"RAD_OCI_ADMIN_SSH_KEY"),(ci,"RAD_DEPLOY_SSH_KEY"),(known,"RAD_DEPLOY_KNOWN_HOSTS")):
            path.touch(mode=0o600)
            path.write_text(os.environ[env].rstrip()+"\n")
        opts=proxy_options(root,arm,edge,key,known,os.environ["RAD_DEPLOY_SSH_KEY"])
        data={"arm":arm,"operator":fingerprint(key),"ci":fingerprint(ci)}
        probe=REMOTE.replace("__DATA__",repr(json.dumps(data)))
        base=["-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
              "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=12"]
        result=0
        for index,(host,options) in enumerate(((edge,[]),(arm,opts))):
            status=subprocess.run(["ssh",*options,*base,"ubuntu@"+host,"sudo -n python3 -"],
                                  input=probe.encode(),capture_output=True,timeout=40).returncode
            if status and not result:
                result=(status if status in (*range(81,86),*range(101,108)) else 85)+index*10
        return result


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(85) from None
