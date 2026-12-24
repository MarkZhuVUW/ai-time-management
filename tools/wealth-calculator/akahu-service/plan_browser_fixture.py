"""Loopback integration fixture for isolated staged browser tests; no Akahu credentials."""
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from expense_service import PlanStore, handler_for

server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
origin = "http://127.0.0.1:" + str(server.server_port)
server.RequestHandlerClass = handler_for(None, Path(sys.argv[1]), origin, PlanStore(Path(sys.argv[2])))
print(origin, flush=True)
server.serve_forever()
