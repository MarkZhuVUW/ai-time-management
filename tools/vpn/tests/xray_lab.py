"""Actual REALITY/VLESS handshake in a disposable network namespace, no internet."""
import base64
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.transports import reality_config

def run(*args):
    return subprocess.check_output(args,stderr=subprocess.DEVNULL,timeout=10)
def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]
def wait_for(p,process):
    for _ in range(80):
        if process.poll() is not None:raise RuntimeError("Lab service exited")
        try:
            with socket.create_connection(("127.0.0.1",p),timeout=.1):return
        except OSError:time.sleep(.1)
    raise RuntimeError("Lab service did not start")
def b64(raw):return base64.urlsafe_b64encode(raw).decode().rstrip("=")
class Backend(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        self.send_response(200);self.end_headers();self.wfile.write(b"vpn-local-lab-ok")
def main():
    # The namespace must contain only loopback, and no default route.
    if run("ip","route","show","default").strip() or {r["ifname"] for r in json.loads(run("ip","-j","link","show"))}!={"lo"}:
        raise RuntimeError("Refusing to run outside isolated lab")
    binary=str(Path(sys.argv[1]).resolve())
    os.umask(0o077)
    processes=[]
    backend=http.server.ThreadingHTTPServer(("127.0.0.1",0),Backend)
    thread=threading.Thread(target=backend.serve_forever,daemon=True);thread.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            run("openssl","genpkey","-algorithm","X25519","-out",str(p/"key.pem"))
            priv=run("openssl","pkey","-in",str(p/"key.pem"),"-outform","DER")[-32:]
            pub=run("openssl","pkey","-in",str(p/"key.pem"),"-pubout","-outform","DER")[-32:]
            run("openssl","req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256","-nodes","-days","1","-subj","/CN=lab.example.org","-addext","subjectAltName=DNS:lab.example.org","-keyout",str(p/"tls.key"),"-out",str(p/"tls.crt"))
            target,server,socks=port(),port(),port()
            while len({target,server,socks})<3:target,server,socks=port(),port(),port()
            uid=str(uuid.uuid4())
            data=reality_config(endpoint="127.0.0.1",port=server,server_name="lab.example.org",target="lab.example.org",private_key=b64(priv),public_key=b64(pub),short_id=os.urandom(8).hex(),clients=[uid])
            s=data["server"];c=data["clients"][uid]
            s["inbounds"][0]["listen"]="127.0.0.1"
            s["inbounds"][0]["streamSettings"]["realitySettings"]["target"]=f"127.0.0.1:{target}"
            # Test-only routing: allow just the lab HTTP endpoint, deny all other destinations.
            s["outbounds"].reverse()
            for outbound in s["outbounds"]:
                if outbound["tag"]=="direct":outbound["settings"]={"finalRules":[{"action":"allow","ip":["127.0.0.1/32"]}]}
            s["routing"]["rules"]=[{"type":"field","ip":["127.0.0.1/32"],"port":str(backend.server_port),"outboundTag":"direct"}]
            c["inbounds"][0]["port"]=socks
            logs=[]
            def start(args,listen):
                log=p/("lab-"+str(listen)+".log");logs.append(log)
                with log.open("wb") as output:
                    proc=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT)
                processes.append(proc)
                # A TCP readiness probe can disrupt a single-threaded TLS fixture.
                for _ in range(80):
                    if proc.poll() is not None:raise RuntimeError("Lab service exited")
                    if f"127.0.0.1:{listen}" in run("ss","-H","-ltn").decode():break
                    time.sleep(.1)
                else:raise RuntimeError("Lab service did not start")
                return proc
            start(["openssl","s_server","-accept",f"127.0.0.1:{target}","-key",str(p/"tls.key"),"-cert",str(p/"tls.crt"),"-tls1_3","-groups","X25519","-alpn","h2,http/1.1","-servername","lab.example.org","-cert2",str(p/"tls.crt"),"-key2",str(p/"tls.key"),"-www","-quiet"],target)
            for config in (s,c):config["log"]["loglevel"]="info"
            for name,config in (("server",s),("client",c)):
                config_path=p/(name+".json");config_path.write_text(json.dumps(config))
                start([binary,"run","-config",str(config_path)],server if name=="server" else socks)
            url=f"http://127.0.0.1:{backend.server_port}/"
            response=subprocess.run(["curl","--fail","--silent","--show-error","--max-time","20","--noproxy","","--socks5-hostname",f"127.0.0.1:{socks}",url],capture_output=True,timeout=25)
            if response.returncode or response.stdout!=b"vpn-local-lab-ok":
                print("Lab transport exit",response.returncode)
                for log in logs:
                    raw=log.read_text(errors="replace")[-6000:]
                    for secret in (b64(priv),b64(pub),uid,s["inbounds"][0]["streamSettings"]["realitySettings"]["shortIds"][0]):raw=raw.replace(secret,"[fixture-redacted]")
                    print(log.name,raw)
                raise RuntimeError("Local tunnel response not verified")
            # Independent wrong-UUID client must fail without disclosing credentials.
            bad_port=port()
            c["inbounds"][0]["port"]=bad_port
            c["outbounds"][0]["settings"]["vnext"][0]["users"][0]["id"]=str(uuid.uuid4())
            bad=p/"bad.json";bad.write_text(json.dumps(c))
            start([binary,"run","-config",str(bad)],bad_port)
            result=subprocess.run(["curl","--fail","--silent","--max-time","5","--noproxy","","--socks5-hostname",f"127.0.0.1:{bad_port}",url],capture_output=True,timeout=8)
            if result.returncode==0:raise RuntimeError("Unauthorized UUID succeeded")
            print("Xray lab: actual REALITY/VLESS tunnel and unauthorized UUID rejection passed")
    finally:
        for proc in reversed(processes):
            proc.terminate()
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        backend.shutdown();backend.server_close()
if __name__=="__main__":main()
