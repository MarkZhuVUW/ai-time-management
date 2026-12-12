"""Read-only AT GTFS-RT cache. Run behind an HTTPS reverse proxy."""
import json, os, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "https://api.at.govt.nz/realtime/legacy/"
KEY = os.environ["AT_API_KEY"]
ORIGIN = os.environ.get("FERRY_ORIGIN", "https://markzhuvuw.github.io")
LOCK = threading.Lock()
CACHE = {}
# At most 20,160 trip requests + 10,080 alert requests per week.
def get_feed(name, ttl):
    with LOCK:
        now = time.monotonic()
        last, value = CACHE.get(name, (float("-inf"), None))
        if now-last < ttl:
            return value
        try:
            req = urllib.request.Request(BASE+name, headers={"Ocp-Apim-Subscription-Key": KEY, "Accept":"application/json"})
            with urllib.request.urlopen(req, timeout=8) as response:
                raw = response.read(20_000_001)
            if len(raw)>20_000_000:
                raise ValueError("feed too large")
            value=json.loads(raw)
            if isinstance(value,dict) and isinstance(value.get('response'),dict):
                value=value['response']
            if not isinstance(value.get("entity"),list) or not isinstance(value.get("header"),dict):
                raise ValueError("invalid feed")
        except Exception:
            value=None
        CACHE[name]=(now,value)
        return value

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path!="/ferry-realtime":
            self.send_error(404)
            return
        if self.headers.get("Origin") not in (None, ORIGIN):
            self.send_error(403)
            return
        trips=get_feed("tripupdates",30)
        alerts=get_feed("servicealerts",60)
        payload=json.dumps({"trips":trips,"alerts":alerts},separators=(",",":")).encode()
        self.send_response(200 if trips is not None else 503)
        self.send_header("Content-Type","application/json")
        self.send_header("Access-Control-Allow-Origin",ORIGIN)
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT","8095"))),Handler).serve_forever()
