"""Read-only AT GTFS-RT cache. Run behind an HTTPS reverse proxy."""
import gzip, json, os, re, threading, time, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "https://api.at.govt.nz/realtime/legacy/"
KEY = os.environ.get("AT_API_KEY")
ORIGIN = os.environ.get("FERRY_ORIGIN", "https://markzhuvuw.github.io")
LOCK = threading.Lock()
CACHE = {}
# No raw URL, payload, credentials, peer address, arbitrary exception message
# or user input enters these private operational records. The existing service
# can supply systemd StateDirectory; stdout is the fallback until configured.
class Diagnostics:
    DAY_CAP = 128 * 1024
    RETENTION = 15

    def __init__(self, state=None, now=lambda: datetime.now(timezone.utc)):
        self.state = Path(state) if state else None
        self.now = now
        self.lock = threading.Lock()
        self.last_day = None
        self.noted = set()
        self.dropped = 0
        self.dropped_hour = None

    def _fallback(self, record):
        try:
            print(json.dumps(record, separators=(",", ":")), flush=True)
        except OSError:
            # Diagnostics must never interrupt the feed or request handler.
            pass

    def _maintain(self, day):
        if self.last_day == day:
            return
        current = datetime.fromisoformat(day).date()
        oldest = current - timedelta(days=self.RETENTION - 1)
        for file in self.state.iterdir():
            match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.jsonl(?:\.gz)?", file.name)
            if not match or not file.is_file() or file.is_symlink():
                continue
            try:
                previous = datetime.fromisoformat(match[1]).date()
            except ValueError:
                continue
            if previous < oldest:
                file.unlink()
            elif previous < current and file.suffix == ".jsonl":
                temp = file.with_suffix(".jsonl.gz.tmp")
                with file.open("rb") as source, gzip.open(temp, "wb") as target:
                    target.write(source.read(self.DAY_CAP))
                temp.replace(file.with_suffix(".jsonl.gz"))
                file.unlink()
        if self.dropped and self.last_day is not None:
            self._fallback({"at": self.now().isoformat(), "component":"ferry_proxy",
                            "event":"log_cap_reached", "level":"WARN", "dropped":self.dropped})
        self.last_day = day
        self.noted.clear()
        self.dropped = 0
        self.dropped_hour = None

    def record(self, event, *, feed=None, status=None, reason=None):
        # The caller's fixed event names are checked again at the boundary.
        if event not in {"startup", "startup_failed", "heartbeat", "feed_failed", "feed_recovered", "request_rejected", "client_disconnected", "handler_failed"}:
            return
        stamp = self.now()
        day = stamp.date().isoformat()
        record = {"at": stamp.isoformat(), "component": "ferry_proxy", "event": event,
                  "level": "INFO" if event in {"startup","heartbeat","feed_recovered"} else "ERROR" if event in {"startup_failed","handler_failed"} else "WARN"}
        if feed in {"tripupdates", "servicealerts"}:
            record["feed"] = feed
        if isinstance(status, int) and 400 <= status <= 599:
            record["status"] = status
        if reason in {"http_error","network_error","timeout","oversized","invalid_json","invalid_shape","unexpected","origin","route","client_closed","configuration"}:
            record["reason"] = reason
        raw = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        with self.lock:
            try:
                if self.state is None:
                    self._fallback(record)
                    return
                self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._maintain(day)
                file = self.state / (day + ".jsonl")
                size = file.stat().st_size if file.exists() else 0
                if size + len(raw) <= self.DAY_CAP:
                    with file.open("ab") as out:
                        out.write(raw)
                else:
                    self.dropped += 1
                    hour=stamp.strftime("%Y-%m-%dT%H")
                    if self.dropped_hour!=hour:
                        self.dropped_hour=hour
                        self._fallback({"at": stamp.isoformat(), "component":"ferry_proxy",
                                        "event":"log_cap_reached", "level":"WARN", "dropped":self.dropped})
            except OSError:
                if (day, "io") not in self.noted:
                    self.noted.add((day, "io"))
                    self._fallback({"at": stamp.isoformat(), "component": "ferry_proxy", "event": "log_sink_failed", "level": "ERROR"})

DIAG = Diagnostics(os.environ.get("STATE_DIRECTORY"))
FAILED = set()

# At most 20,160 trip requests + 10,080 alert requests per week.
def get_feed(name, ttl):
    with LOCK:
        now = time.monotonic()
        last, value = CACHE.get(name, (float("-inf"), None))
        if now-last < ttl:
            return value
        reason = None
        status = None
        try:
            req = urllib.request.Request(BASE+name, headers={"Ocp-Apim-Subscription-Key": KEY, "Accept":"application/json"})
            with urllib.request.urlopen(req, timeout=8) as response:
                raw = response.read(20_000_001)
            if len(raw)>20_000_000:
                reason = "oversized"
                raise ValueError("feed too large")
            value=json.loads(raw)
            if isinstance(value,dict) and isinstance(value.get('response'),dict):
                value=value['response']
            if not isinstance(value,dict) or not isinstance(value.get("entity"),list) or not isinstance(value.get("header"),dict):
                reason = "invalid_shape"
                raise ValueError("invalid feed")
        except HTTPError as error:
            reason, status, value = "http_error", error.code, None
        except TimeoutError:
            reason, value = "timeout", None
        except URLError as error:
            reason, value = ("timeout" if isinstance(error.reason, TimeoutError) else "network_error"), None
        except (json.JSONDecodeError, UnicodeDecodeError):
            reason, value = "invalid_json", None
        except Exception:
            reason, value = reason or "unexpected", None
        if reason:
            FAILED.add(name)
            DIAG.record("feed_failed", feed=name, status=status, reason=reason)
        elif name in FAILED:
            FAILED.remove(name)
            DIAG.record("feed_recovered", feed=name)
        CACHE[name]=(now,value)
        return value

class Handler(BaseHTTPRequestHandler):
    # The default HTTP logger includes peer addresses and request paths.
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path!="/ferry-realtime":
            DIAG.record("request_rejected", status=404, reason="route")
            self.send_error(404)
            return
        if self.headers.get("Origin") not in (None, ORIGIN):
            DIAG.record("request_rejected", status=403, reason="origin")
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

class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        import sys
        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError)):
            DIAG.record("client_disconnected", reason="client_closed")
        else:
            DIAG.record("handler_failed", reason="unexpected")

    def service_actions(self):
        now = time.monotonic()
        if now - getattr(self, "_heartbeat", float("-inf")) >= 3600:
            self._heartbeat = now
            DIAG.record("heartbeat")

if __name__=="__main__":
    try:
        if not KEY:
            DIAG.record("startup_failed",reason="configuration")
            raise SystemExit(1)
        server=Server(("127.0.0.1", int(os.environ.get("PORT","8095"))),Handler)
        DIAG.record("startup")
        server.serve_forever()
    except (OSError,ValueError):
        DIAG.record("startup_failed",reason="unexpected")
        raise SystemExit(1) from None
