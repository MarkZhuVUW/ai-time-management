"""One-time read-only diagnostic; do not emit plaintext or broker data."""
import base64
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
from ssh_transport import private_target, proxy_options

REMOTE = r"""
import json, os, shutil, socket, struct, subprocess
STATES={"login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting","rate_limited","invalid_request","unavailable","uncertain"}
def read_exact(sock,n):
    result=b""
    while len(result)<n:
        part=sock.recv(n-len(result))
        if not part: raise OSError()
        result+=part
    return result
def status():
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(4)
            sock.connect("/run/rad-gateway-login/control.sock")
            sock.sendall(struct.pack(">I",6)+b"STATUS")
            n=struct.unpack(">I",read_exact(sock,4))[0]
            if n>64 or n<1:return "unavailable"
            s=read_exact(sock,n).decode("ascii")
            return s if s in STATES else "unavailable"
    except (OSError,ValueError,UnicodeError): return "unavailable"
def cmd(args):
    try:
        return subprocess.run(args,timeout=12,check=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True).stdout
    except (OSError,subprocess.SubprocessError): return ""
def events(raw):
    last_submit="none"
    last_status="none"
    last_error="none"
    last_sdk="none"
    for line in raw.splitlines():
        if not line.startswith("RAD_EVENT "): continue
        try: e=json.loads(line[10:])
        except (ValueError,TypeError): continue
        if not isinstance(e,dict):continue
        event=e.get("event")
        state=e.get("state")
        if event=="bridge_submit":
            if e.get("stage")=="forward_to_gateway":last_submit="forwarding"
            elif state in STATES: last_submit=state
        elif event=="bridge_status" and state in STATES:last_status=state
        elif event=="bridge_error" and e.get("stage") in {"submit","status"}:last_error=e["stage"]
        elif event in {"sdk_connected","sdk_closed","sdk_timeout","sdk_wait","sdk_connect","sdk_error","account_authorized","account_selection_failed","account_read_failed"}:
            last_sdk=event
    return last_submit,last_status,last_error,last_sdk
def dialog(raw):
    # Fixed categories only. Never emit a window title or challenge value.
    for keywords,category in [
      (("paper trading account","simulated trading","paper trading warning"),"paper_notice"),
      (("two-factor","second factor","security code","authentication","login challenge","verify your identity"),"authentication"),
      (("login failed","error","invalid","rejected"),"error"),
      (("ib gateway","ibkr gateway","interactive brokers gateway"),"gateway")]:
        if any(k in raw.lower() for k in keywords): return category
    return "other" if raw else "unavailable"
def probe():
    raw=cmd(["/usr/bin/journalctl","-u","rad-trader.service","--since","30 min ago","-n","2000","--no-pager","-o","cat"])
    a,b,c,d=events(raw)
    ports=set()
    for line in cmd(["/usr/bin/ss","-H","-ltn"]).splitlines():
        p=line.split()
        if len(p)>=4:
            port=p[3].rsplit(":",1)[-1]
            if port in {"4001","4002"}:ports.add(port)
    win=shutil.which("xwininfo")
    windows=cmd(["/usr/sbin/runuser","-u","rad-gateway","--","env","DISPLAY=:1","XAUTHORITY=/var/lib/rad-ibgateway/.Xauthority",win,"-root","-tree"]) if win else ""
    return {"native":status(),"submit":a,"previous":b,"error":c,"sdk":d,"live_listener":"4001" in ports,"paper_listener":"4002" in ports,"window":dialog(windows)}
print(json.dumps(probe(),separators=(",",":")))
"""
ALLOWED={
    "native":{"login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting","rate_limited","invalid_request","unavailable","uncertain"},
    "submit":{"none","forwarding","login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting","rate_limited","invalid_request","unavailable","uncertain"},
    "previous":{"none","login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting","rate_limited","invalid_request","unavailable","uncertain"},
    "error":{"none","submit","status"},
    "sdk":{"none","sdk_connected","sdk_closed","sdk_timeout","sdk_wait","sdk_connect","sdk_error","account_authorized","account_selection_failed","account_read_failed"},
    "window":{"paper_notice","authentication","error","gateway","other","unavailable"},
}
def validate(raw):
    data=json.loads(raw)
    if set(data)!=set(ALLOWED)|{"live_listener","paper_listener"}: raise ValueError("bad shape")
    if any(not isinstance(data[k],str) or data[k] not in v for k,v in ALLOWED.items()): raise ValueError("bad category")
    if any(type(data[k]) is not bool for k in ("live_listener","paper_listener")): raise ValueError("bad bool")
    return json.dumps(data,separators=(",",":")).encode()

def main():
    host,jump=private_target(os.environ["RAD_DEPLOY_HOST"],os.environ.get("RAD_DEPLOY_JUMP_HOST"))
    with tempfile.TemporaryDirectory(prefix="rad-diagnostic-") as folder:
        root=Path(folder)
        key,known=root/"operator",root/"known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n");key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        options=proxy_options(root,host,jump,key,known,os.environ.get("RAD_DEPLOY_SSH_KEY"))
        try:
            r=subprocess.run(["ssh",*options,"-T","-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15","ubuntu@"+host,"sudo -n /usr/bin/python3 -I -c "+shlex.quote(REMOTE)],timeout=75,check=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
            raw=validate(r.stdout)
            pp=root/"public.pem"; pp.write_text(PUBLIC_KEY)
            encrypted=subprocess.run(["openssl","pkeyutl","-encrypt","-pubin","-inkey",str(pp),"-pkeyopt","rsa_padding_mode:oaep","-pkeyopt","rsa_oaep_md:sha256"],input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=10).stdout
        except (OSError,ValueError,TypeError,subprocess.SubprocessError):
            raise SystemExit("Read-only diagnostic failed") from None
        print("RAD_DIAGNOSTIC_ENCRYPTED="+base64.b64encode(encrypted).decode("ascii"))
PUBLIC_KEY='-----BEGIN PUBLIC KEY-----\nMIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAuBRkhMopxJ16t9XW+lcl\n/Jlpy+tY+S0I5kX6dDs87RiWaZAxVQ8+aUXR9pVZ/+ebWOSKom6usi/vQWGqJuV7\nIX1xFT2zH2B8rDtGMMbs/OIeA2Y997jcfZJpK0w7cSlP20/na82mHEvKLAic1HXh\ngF0A3scXW0W8sRxrsvPj8cWSsX0nB/dPvzl4JyQrq6JP5BgOh6FNW90oqzdVNlRo\nFyC6chYvdtHi+i5yjmj1FEudosHenyH7MwRokJHzE/dap0EWBG/huwKyxNJJ7WEm\ngLGBbsGTEcVk8fjF1YrG6ZvsV6hKb4O/9RJuntqNUrlkMPHJHBe65hapK2IdJ9VZ\nZM9LXCttUm1MyfcSsjDr85I4iBZt9N7bVB8H/GwqTPmMfkXv0JjP9JP24kKhk3l0\nWPAOTxa0Fh42OZPXOIeh+9l/Ids4NPgvlufru9PqosoXmSWsDc2ib6vAX/YM0T74\nXqPM7TbH3fvvRYZz/ktaEDzthJ8LLxAMdOSz2m2g6SR/AgMBAAE=\n-----END PUBLIC KEY-----\n'
if __name__=="__main__": main()
