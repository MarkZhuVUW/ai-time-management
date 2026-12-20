"""One-time read-only diagnostic; do not emit plaintext or broker data."""
import base64
import zlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
from ssh_transport import private_target, proxy_options

REMOTE = 'import json, socket, struct, subprocess\nSTATES={"login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting","rate_limited","invalid_request","unavailable","uncertain"}\nCODES={"ok","broker_rejected","broker_login_required","broker_identity_unverified","broker_identity_changed","account_mode_mismatch","account_selection","account_not_authorized","reauth_required","handshake_timeout","account_auth_timeout","sdk_connect_failed","broker_disconnected","broker_upstream_unavailable","internal_read_error","account_download_timeout","nav_missing","cash_missing","request_timeout","owner_required","tenant_capacity","permission_denied","other"}\ndef cmd(args):\n    try: return subprocess.run(args,timeout=12,check=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True).stdout\n    except (OSError,subprocess.SubprocessError): return ""\ndef read_exact(sock,n):\n    result=b""\n    while len(result)<n:\n        b=sock.recv(n-len(result))\n        if not b: raise OSError()\n        result+=b\n    return result\ndef status():\n    try:\n        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:\n            s.settimeout(4);s.connect("/run/rad-gateway-login/control.sock")\n            s.sendall(struct.pack(">I",6)+b"STATUS");n=struct.unpack(">I",read_exact(s,4))[0]\n            if not 0<n<=64:return "unavailable"\n            x=read_exact(s,n).decode("ascii")\n            return x if x in STATES else "unavailable"\n    except (OSError,ValueError,UnicodeError):return "unavailable"\ndef summarize(raw):\n    rows=[]\n    for l in raw.splitlines():\n        if not l.startswith("RAD_EVENT "):continue\n        try:r=json.loads(l[10:])\n        except (ValueError,TypeError):continue\n        if isinstance(r,dict):rows.append(r)\n    start=max((i for i,r in enumerate(rows) if r.get("event")=="bridge_submit" and r.get("stage")=="forward_to_gateway"),default=-1)\n    if start>=0:rows=rows[start:]\n    def count(predicate):return min(999,sum(predicate(r) for r in rows))\n    def kind(event,stage=None):return lambda r:r.get("event")==event and (stage is None or r.get("stage")==stage)\n    def codes(event,route=None):\n        vals=[]\n        for r in rows:\n            if r.get("event")!=event or route is not None and r.get("route")!=route:continue\n            x=r.get("code","other")\n            x=x if isinstance(x,str) and x in CODES else "other"\n            if x not in vals:vals.append(x)\n        return vals[-6:]\n    errors=[]\n    for r in rows:\n        v=r.get("code")\n        if r.get("event")=="sdk_error" and type(v) is int and 0<=v<=99999 and v not in errors:errors.append(v)\n    states=[r.get("state") for r in rows if r.get("event")=="bridge_submit" and r.get("state") in STATES]\n    ac=[r.get("account_count") for r in rows if r.get("event")=="account_authorized" and type(r.get("account_count")) is int]\n    n=ac[-1] if ac else None\n    return {"submit":states[-1] if states else "none","found":start>=0,\n            "connect":count(kind("sdk_connect","socket_connect")),\n            "return_true":count(lambda r:kind("sdk_connect","socket_returned")(r) and r.get("connected") is True),\n            "return_false":count(lambda r:kind("sdk_connect","socket_returned")(r) and r.get("connected") is False),\n            "handshake":count(kind("sdk_connected")),"managed":min(2,max(0,n)) if n is not None else -1,\n            "closed":count(kind("sdk_closed")),"thread_failed":count(kind("sdk_thread_failed")),\n            "errors":errors[-8:],"ready":codes("http_response","broker_ready"),\n            "dashboard":codes("http_response","dashboard"),"selection":codes("account_selection_failed")}\ndef probe():\n    x=summarize(cmd(["/usr/bin/journalctl","-u","rad-trader.service","--since","20 min ago","-n","3000","--no-pager","-o","cat"]))\n    ports=set()\n    for line in cmd(["/usr/bin/ss","-H","-ltn"]).splitlines():\n        p=line.split()\n        if len(p)>=4:\n            port=p[3].rsplit(":",1)[-1]\n            if port in {"4001","4002"}:ports.add(port)\n    x.update(native=status(),live_listener="4001" in ports,paper_listener="4002" in ports)\n    return x\nprint(json.dumps(probe(),separators=(",",":")))\n'
STATES={"login_ready","awaiting_confirmation","login_rejected","unsupported_layout","window_starting","rate_limited","invalid_request","unavailable","uncertain"}
CODES={"ok","broker_rejected","broker_login_required","broker_identity_unverified","broker_identity_changed","account_mode_mismatch","account_selection","account_not_authorized","reauth_required","handshake_timeout","account_auth_timeout","sdk_connect_failed","broker_disconnected","broker_upstream_unavailable","internal_read_error","account_download_timeout","nav_missing","cash_missing","request_timeout","owner_required","tenant_capacity","permission_denied","other"}
COUNTS={"connect","return_true","return_false","handshake","closed","thread_failed"}
BOOLS={"found","live_listener","paper_listener"}
LISTS={"ready","dashboard","selection"}
def validate(raw):
    data=json.loads(raw)
    if set(data)!=COUNTS|BOOLS|LISTS|{"submit","native","managed","errors"}:raise ValueError("bad shape")
    if data["submit"] not in STATES|{"none"} or data["native"] not in STATES:raise ValueError("bad category")
    if any(type(data[k]) is not bool for k in BOOLS):raise ValueError("bad bool")
    if any(type(data[k]) is not int or not 0<=data[k]<=999 for k in COUNTS):raise ValueError("bad count")
    if type(data["managed"]) is not int or data["managed"] not in {-1,0,1,2}:raise ValueError("bad managed")
    if any(not isinstance(data[k],list) or len(data[k])>6 or any(not isinstance(v,str) or v not in CODES for v in data[k]) for k in LISTS):raise ValueError("bad code")
    if not isinstance(data["errors"],list) or len(data["errors"])>8 or any(type(v) is not int or not 0<=v<=99999 for v in data["errors"]):raise ValueError("bad numeric code")
    return zlib.compress(json.dumps(data,separators=(",",":")).encode(),9)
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
PUBLIC_KEY='-----BEGIN PUBLIC KEY-----\nMIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEAmk6XK1rZ8fZ3CqOuioj6\nNE2SjCXiY963LHENlTp0/rRTFgKVJypVvVGnU/GD+XqzbmTRONFvLKjQ2YB2DBgY\nkMhWiLxY/M/6qea8PMtmQOw08/hZG96+73uM9NUix42ebp+cici7j2bfrm0gMiBp\nlZe09NQriCykt5EsgQ5r+42fcFXqDKq9RWjjrcYYMXl7dfYqL6b0ogfPSZFQOH7A\nac/lpVSSx1Zd64lPfNUlEZOI7BYk4ss35nHY9rTT5ZXYtOm7OgJxJvy82nsGAwoI\nyY5KmlT4mpGk/FK772vEjIFWEWa/UsEUHa3Yl/swqn9V138Q+yxwiuBj9Nl+gC6H\nUqPR9NFUkCpA3F7U986uP0cIzWXzNQIgS3E2U65ejhKz/b0tTOc8N/kXETerpr2Z\nKig+JnmVL6NsC/Oc1cCoFvVXFKeijZBs6wsYVbRavKECwoBo/iErQbgmlaEs6U2g\nJh7p9ZxVycaOoEM6OVByzd+YP00C1q0YcxZ4Pu9kR09kq9iGfdzVOvkNAcyVIp33\n9V415xp5NYxoKZjOtNBlAWg6uMSjRSgT0LI0FPtgPc1UGlmIlmAFrT73pWj5FSmn\na9aLPCF/taCzJz2/FezdRxmAUbllrDwRz0sixqM17+1Kai/f5oCYSyYELhMYzsjc\nfjdaJjdo8valp/S/vqRVs50CAwEAAQ==\n-----END PUBLIC KEY-----\n'
if __name__=="__main__": main()
