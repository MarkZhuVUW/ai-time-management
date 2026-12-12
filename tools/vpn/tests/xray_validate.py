"""Validate candidate JSON against a real, checksum-verified Xray release; no connection."""
import base64,json,subprocess,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.transports import reality_config

def main():
    binary=Path(sys.argv[1]).resolve()
    # Non-secret synthetic keys. Validation only; no handshake or external destination traffic.
    private=base64.urlsafe_b64encode(bytes(range(1,33))).decode().rstrip("=")
    public=base64.urlsafe_b64encode(bytes(range(2,34))).decode().rstrip("=")
    config=reality_config(endpoint="192.0.2.1",port=443,server_name="example.org",target="example.org",
        private_key=private,public_key=public,short_id="0123456789abcdef",clients=["12345678-1234-4234-9234-123456789abc"])
    with tempfile.TemporaryDirectory() as tmp:
        for name,value in [("server",config["server"]),("client",next(iter(config["clients"].values())))]:
            path=Path(tmp)/(name+".json");path.write_text(json.dumps(value))
            result=subprocess.run([str(binary),"run","-test","-config",str(path)],capture_output=True,text=True,timeout=20)
            if result.returncode:
                print(name+" config rejected: "+result.stdout+result.stderr)
                raise SystemExit(1)
            print(name+" config accepted by actual Xray runtime")
if __name__=="__main__":main()
