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
import base64, grp, hashlib, ipaddress, json, os, pathlib, pwd, shlex, subprocess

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

def permitted(role,digest,opts,expected,shell="",jump_guarded=False,check_guarded=False):
    if role=="ubuntu":
        return digest==expected["operator"]
    if role=="rad-check":
        return (expected.get("allow_check") is True and check_guarded and digest==expected["ci"]
                and set(opts.split(","))=={"restrict","command=/usr/bin/python3 -I /usr/local/libexec/rad-trader-https-relay.py"})
    if role not in ("rad-deploy","rad-jump") or digest!=expected["ci"]:
        return False
    flags=set(opts.split(","))
    if role=="rad-jump":
        if jump_guarded:
            return True  # sshd enforces forward-only and denies sessions, regardless of key options.
        opens={flag for flag in flags if flag.startswith("permitopen=")}
        no_shell=(shell.endswith(("/nologin","/false")) or
                  bool(flags&{"command=/bin/false","command=/usr/sbin/nologin"}))
        return "restrict" in flags and no_shell and opens=={"permitopen="+expected["arm"]+":22"}
    return "restrict" in flags and "command=sudo -n /usr/local/sbin/rad-trader-deploy" in flags and (
        "port-forwarding" not in flags and not any(flag.startswith("permitopen=") for flag in flags))

GUARD="oracle-rad-jump-rollback"
CONFIG=pathlib.Path("/etc/ssh/sshd_config.d/00-rad-jump-forward-only.conf")
JUMP_MATCH=["-C","user=rad-jump,host=localhost,addr=127.0.0.1"]
SSH="/usr/sbin/sshd"

def jump_settings(expected):
    dest=str(ipaddress.IPv4Address(expected["arm"]))+":22"
    return {"maxsessions":"0","allowtcpforwarding":"local","permitopen":dest,
            "permitlisten":"none","allowstreamlocalforwarding":"no",
            "allowagentforwarding":"no","x11forwarding":"no","permittty":"no"}

def parse_ssh(text):
    return dict(line.split(maxsplit=1) for line in text.splitlines() if " " in line)

def jump_guarded(expected):
    observed=parse_ssh(subprocess.check_output([SSH,"-T",*JUMP_MATCH],timeout=8,text=True))
    return all(observed.get(k)==v for k,v in jump_settings(expected).items())

def harden_jump(expected):
    if expected["phase"]=="commit":
        if not jump_guarded(expected):
            return 85
        subprocess.run(["systemctl","is-active","--quiet",GUARD+".timer"],check=True)
        subprocess.run(["systemctl","stop",GUARD+".timer"],check=True)
        return 0
    # Refuse to modify an unknown identity or add privileges to an existing account.
    account=pwd.getpwnam("rad-jump")
    groupnames={grp.getgrgid(g).gr_name for g in os.getgrouplist(account.pw_name,account.pw_gid)}
    if groupnames & {"sudo","adm","docker","lxd","disk"}:
        return 85
    folder=pathlib.Path(account.pw_dir)/".ssh"
    standard=folder/"authorized_keys"
    alt=folder/"authorized_keys2"
    if folder.resolve()!=folder or standard.is_symlink() or alt.exists() or alt.is_symlink():
        return 85
    digests=[digest for digest,_ in keys(standard.read_text())]
    if digests!=[expected["ci"]]:
        return 85
    content="Match User rad-jump\n"+"".join(f"    {k} {v}\n" for k,v in jump_settings(expected).items())+"Match all\n"
    if CONFIG.is_symlink() or CONFIG.exists():
        return 0 if not CONFIG.is_symlink() and CONFIG.read_text()==content and jump_guarded(expected) else 85
    rollback=["/bin/sh","-c",'rm -f -- "$1"; /usr/sbin/sshd -t && systemctl reload ssh.service',"rollback",str(CONFIG)]
    subprocess.run(["systemd-run","--quiet","--unit="+GUARD,"--on-active=3min",*rollback],check=True)
    try:
        with CONFIG.open("x") as out:
            out.write(content)
        subprocess.run([SSH,"-t"],check=True)
        if not jump_guarded(expected):
            raise ValueError("Expected SSH Match settings are not effective")
        subprocess.run(["systemctl","reload","ssh.service"],check=True)
    except Exception:
        subprocess.run(rollback,check=True)
        subprocess.run(["systemctl","stop",GUARD+".timer"],check=True)
        raise
    return 110

def https_check_guarded(account,target,expected):
    if expected.get("allow_check") is not True or account.pw_name!="rad-check" or account.pw_dir!="/var/lib/rad-check" or account.pw_shell!="/bin/sh":
        return False
    relay=pathlib.Path("/usr/local/libexec/rad-trader-https-relay.py")
    home=pathlib.Path(account.pw_dir)
    if target!=home/".ssh/authorized_keys":return False
    for path in (home,home/".ssh",target,relay,relay.parent):
        if not path.exists() or path.is_symlink() or path.stat().st_uid!=0 or path.stat().st_mode&0o022:
            return False
    groups={grp.getgrgid(g).gr_name for g in os.getgrouplist(account.pw_name,account.pw_gid)}
    if groups!={"rad-check"}:return False
    shadow=[line.split(":")[1] for line in pathlib.Path("/etc/shadow").read_text().splitlines() if line.startswith("rad-check:")]
    return shadow==["*"] and hashlib.sha256(relay.read_bytes()).hexdigest()==expected.get("relay_sha")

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
                if permitted(account.pw_name,digest,opts,expected,account.pw_shell,
                             account.pw_name=="rad-jump" and jump_guarded(expected),
                             account.pw_name=="rad-check" and https_check_guarded(account,target,expected)):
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
        expected=json.loads(__DATA__)
        raise SystemExit(harden_jump(expected) if "phase" in expected else audit(expected))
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
        relay=Path(__file__).resolve().parents[2]/"tools/ibkr-trader/deploy/https_check_relay.py"
        data["relay_sha"]=hashlib.sha256(relay.read_bytes()).hexdigest()
        base=["-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
              "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=12"]
        def peer(host, options, payload):
            return subprocess.run(["ssh",*options,*base,"ubuntu@"+host,"sudo -n python3 -"],
                                  input=payload.encode(),capture_output=True,timeout=40).returncode

        if os.environ.get("HARDEN_RAD_JUMP")=="true":
            # Verify the normal private route before editing anything.
            if peer(arm,opts,"raise SystemExit(0)"):
                return 86
            phase=lambda name: REMOTE.replace("__DATA__",repr(json.dumps({**data,"phase":name})))
            staged=peer(edge,[],phase("start"))
            if staged not in (0,110):
                return 87
            # A fresh SSH connection proves the CI key can still reach its exact destination.
            # If this fails, the edge restores its original key entry automatically.
            if peer(arm,opts,"raise SystemExit(0)"):
                return 88
            jump=subprocess.run(["ssh","-F",str(root/"ssh-config"),"rad-ci-ingress","true"],
                                capture_output=True,timeout=20)
            if jump.returncode==0:
                return 88
            if staged==110 and peer(edge,[],phase("commit")):
                return 89

        result=0
        for index,(host,options) in enumerate(((edge,[]),(arm,opts))):
            probe=REMOTE.replace("__DATA__",repr(json.dumps({**data,"allow_check":index==0})))
            status=peer(host,options,probe)
            if status and not result:
                result=(status if status in (*range(81,86),*range(101,108)) else 85)+index*10
        return result


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(85) from None
