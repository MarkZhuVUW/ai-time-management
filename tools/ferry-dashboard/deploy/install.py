"""Install a separate HTTPS Ferry virtual host via pinned private SSH.
No Rad application, authentication, firewall, or broker configuration changes.
"""
import base64, ipaddress, json, os, re, subprocess, tempfile, time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

REQUIRED_SITE_FILES = frozenset({
    "index.html", "style.css", "model.mjs", "holidays.mjs", "app.mjs", "pwa.mjs",
    "gtfs.mjs", "gtfs-worker.mjs", "realtime.mjs", "realtime-config.mjs",
    "manifest.webmanifest", "icon.svg", "sw.js",
})
OPTIONAL_SITE_FILES = frozenset({"schedule.json"})


def verify_site_assets(names):
    if not REQUIRED_SITE_FILES <= set(names) <= REQUIRED_SITE_FILES | OPTIONAL_SITE_FILES:
        raise ValueError("Unexpected Ferry staged assets")


REMOTE = r'''
import base64,json,os,pathlib,re,subprocess,sys,time
from urllib.request import urlopen
data=json.loads(__DATA__)
P=pathlib.Path
def run(args):
    subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def write(path,raw,mode):
    target=P(path)
    if target.is_symlink():raise RuntimeError("Unexpected symlink")
    tmp=target.with_name(target.name+".next")
    if tmp.exists() or tmp.is_symlink():tmp.unlink()
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    with os.fdopen(fd,"wb") as stream:stream.write(raw)
    os.replace(tmp,target)
    os.chmod(target,mode)
host=data["host"]
if not re.fullmatch(r"ferry-\d+-\d+-\d+-\d+\.sslip\.io",host):raise RuntimeError("Invalid ferry host")
if os.geteuid()!=0:raise RuntimeError("Root installer required")
key=data["key"]
if not re.fullmatch(r"[a-fA-F0-9]{32}",key):raise RuntimeError("Invalid AT key format")
root=P("/opt/ferry-express")
if root.is_symlink():raise RuntimeError("Unexpected service directory link")
root.mkdir(exist_ok=True,mode=0o755)
site=root/"site"
site.mkdir(exist_ok=True,mode=0o755)
if site.is_symlink():raise RuntimeError("Unexpected site link")
required=set(__REQUIRED_SITE_FILES__)
optional=set(__OPTIONAL_SITE_FILES__)
if not required <= set(data["files"]) <= required | optional:raise RuntimeError("Unexpected assets")
for name,encoded in data["files"].items():
    raw=base64.b64decode(encoded,validate=True)
    if len(raw)>4_000_000:raise RuntimeError("Oversized asset")
    write(site/name,raw,0o644)
if "schedule.json" not in data["files"]:(site/"schedule.json").unlink(missing_ok=True)
write(site/"realtime-config.mjs",b"export const endpoint='/ferry-realtime';\n",0o644)
proxy=base64.b64decode(data["proxy"],validate=True)
compile(proxy,"ferry_proxy","exec")
write(root/"proxy.py",proxy,0o644)
write("/etc/ferry-express.env",("AT_API_KEY="+key+"\nFERRY_ORIGIN=https://"+host+"\n").encode(),0o600)
unit=b"""[Unit]
Description=Isolated Ferry Express AT realtime proxy
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
DynamicUser=yes
EnvironmentFile=/etc/ferry-express.env
ExecStart=/usr/bin/python3 /opt/ferry-express/proxy.py
Restart=on-failure
RestartSec=5
MemoryMax=160M
CPUQuota=20%
TasksMax=32
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
[Install]
WantedBy=multi-user.target
"""
write("/etc/systemd/system/ferry-express.service",unit,0o644)
run(["systemctl","daemon-reload"])
run(["systemctl","enable","ferry-express.service"])
run(["systemctl","restart","ferry-express.service"])
for _ in range(12):
    try:
        with urlopen("http://127.0.0.1:8095/ferry-realtime",timeout=25) as r:feed=json.load(r)
        if isinstance(feed.get("trips",{}).get("entity"),list) and isinstance((feed.get("alerts") or {}).get("entity"),list):break
    except Exception:time.sleep(2)
else:raise RuntimeError("Local AT realtime feed verification failed")
caddy=P("/etc/caddy/Caddyfile")
original=caddy.read_bytes()
start=b"# BEGIN FERRY EXPRESS ISOLATED VHOST"
end=b"# END FERRY EXPRESS ISOLATED VHOST"
if original.count(start)!=original.count(end) or original.count(start)>1:raise RuntimeError("Unexpected existing ferry config")
if start in original:
    lo=original.index(start);hi=original.index(end,lo)+len(end)
    existing=original[:lo]+original[hi:]
else:existing=original
block=("\n# BEGIN FERRY EXPRESS ISOLATED VHOST\n"+host+""" {
  encode gzip
  handle /ferry-realtime {
    reverse_proxy 127.0.0.1:8095
  }
  handle {
    root * /opt/ferry-express/site
    file_server
  }
}
# END FERRY EXPRESS ISOLATED VHOST
""").encode()
candidate=P("/etc/caddy/ferry-express-preflight.conf")
write(candidate,existing.rstrip()+b"\n"+block,0o644)
run(["caddy","validate","--adapter","caddyfile","--config",str(candidate)])
try:
    os.replace(candidate,caddy)
    run(["systemctl","reload","caddy"])
except Exception:
    write(caddy,original,0o644)
    run(["systemctl","reload","caddy"])
    raise
print("Ferry isolated service and local AT feed verified",flush=True)
'''
def main():
    key=os.environ.get("AT_API_KEY","")
    if not re.fullmatch(r"[a-fA-F0-9]{32}",key):raise RuntimeError("AT_API_KEY missing or invalid")
    public=ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"])
    private=ipaddress.IPv4Address(os.environ["RAD_DEPLOY_HOST"])
    if not public.is_global or private not in ipaddress.ip_network("100.64.0.0/10"):raise RuntimeError("Invalid pinned host")
    host="ferry-"+str(public).replace(".","-")+".sslip.io"
    rad="https://rad-trader."+str(public).replace(".","-")+".sslip.io"
    # Existing private admin transport; no public SSH or new infrastructure.
    root=Path(__file__).resolve().parents[1]
    stage=Path(os.environ["FERRY_STAGE"])
    data={"host":host,"key":key,"proxy":base64.b64encode((root/"deploy/proxy.py").read_bytes()).decode(),"files":{p.name:base64.b64encode(p.read_bytes()).decode() for p in stage.iterdir() if p.is_file()}}
    verify_site_assets(data["files"])
    script = (REMOTE.replace("__REQUIRED_SITE_FILES__", repr(sorted(REQUIRED_SITE_FILES)))
              .replace("__OPTIONAL_SITE_FILES__", repr(sorted(OPTIONAL_SITE_FILES)))
              .replace("__DATA__", repr(json.dumps(data))))
    with tempfile.TemporaryDirectory() as folder:
        identity=Path(folder)/"operator";known=Path(folder)/"known_hosts"
        identity.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n");identity.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        result=subprocess.run(["ssh","-i",str(identity),"-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15","ubuntu@"+str(private),"sudo -n python3 -"],input=script.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=420)
        if result.returncode:raise RuntimeError("Ferry remote installation failed (private diagnostic withheld)")
        print("Isolated remote installation successful",flush=True)
    for _ in range(18):
        try:
            with urlopen("https://"+host+"/",timeout=10) as r:
                if b"Ferry Express" not in r.read(200000):raise RuntimeError("Unexpected ferry page")
            for name in ("pwa.mjs", "sw.js"):
                with urlopen("https://"+host+"/"+name,timeout=10) as r:
                    if r.read(200000) != (stage/name).read_bytes():
                        raise RuntimeError("Unexpected deployed Ferry asset: "+name)
            with urlopen("https://"+host+"/ferry-realtime",timeout=25) as r:feeds=json.load(r)
            for name in ("trips","alerts"):
                feed=feeds[name];stamp=float(feed["header"]["timestamp"])
                if not isinstance(feed["entity"],list) or not -30<=time.time()-stamp<=300:raise RuntimeError("Invalid or stale "+name+" feed")
            # Verify public broker data and gateway remain protected.
            for path in ("/api/dashboard","/gateway/vnc.html"):
                try:
                    with urlopen(rad+path,timeout=10):pass
                except HTTPError as e:
                    if e.code in (401,403):continue
                    raise
                raise RuntimeError("Rad Trader protection verification failed")
            print("Production HTTPS, fresh AT trip/alert feeds and Rad guest denial verified")
            return
        except (URLError,TimeoutError,OSError):time.sleep(10)
    raise RuntimeError("Production HTTPS verification failed")
if __name__=="__main__":main()
