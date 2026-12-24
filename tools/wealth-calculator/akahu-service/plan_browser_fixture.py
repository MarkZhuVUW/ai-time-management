"""Loopback integration fixture for isolated staged browser tests; no Akahu credentials."""
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from expense_service import PlanStore, handler_for

server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
origin = "http://127.0.0.1:" + str(server.server_port)
base = handler_for(None, Path(sys.argv[1]), origin, PlanStore(Path(sys.argv[2])))
# The production handler is a functools.partial carrying the static directory.
offline_devices = set()
class Fixture(base.func):
    def __init__(self, *args):
        super().__init__(*args, **base.keywords)

    def send_response(self, code, message=None):
        if self.path == "/api/plan":
            print("PLAN_HTTP", self.command, code, "origin_state=" + ("absent" if self.headers.get("Origin") is None else "null" if self.headers.get("Origin") == "null" else "matched" if self.headers.get("Origin") == origin else "mismatch"),
                  "fetch_site=" + str(self.headers.get("Sec-Fetch-Site", "absent")), "has_challenge=" + str(bool(self.headers.get("X-Wealth-Plan-CSRF"))), file=sys.stderr, flush=True)
        return super().send_response(code, message)

    def unavailable(self):
        cookie = self.headers.get("Cookie", "")
        return self.path == "/api/plan" and any("wealth-fixture-device="+tag in cookie for tag in offline_devices)

    def do_GET(self):
        if self.unavailable():
            return self._json(503, {"error": "isolated temporary network failure"})
        return super().do_GET()

    def do_PUT(self):
        if self.path == "/_fixture/offline":
            # Never wired into the real server. Node drives only synthetic
            # loopback fixtures; keep the simulated device isolated from b.
            device = self.headers.get("X-Fixture-Device")
            assert device in ("WealthFixtureA", "WealthFixtureB")
            if self.headers.get("X-Fixture-Offline") == "1":
                offline_devices.add(device)
            else:
                offline_devices.discard(device)
            return self._json(200, {"ok": True})
        if self.unavailable():
            # The fixture uses the default short-lived HTTP connection.
            return self._json(503, {"error": "isolated temporary network failure"})
        return super().do_PUT()

server.RequestHandlerClass = Fixture
print(origin, flush=True)
server.serve_forever()
