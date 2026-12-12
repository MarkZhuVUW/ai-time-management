"""Synthetic namespace-only page; source address proves the connected browsing path."""
from http.server import BaseHTTPRequestHandler,HTTPServer
import os
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        body=("<!doctype html><title>VPN network acceptance</title><h1>"+os.environ["VPN_LAB_NONCE"]+"</h1><p id=peer>"+self.client_address[0]+"</p><p>"+"x"*65536+"</p>").encode()
        self.send_response(200);self.send_header("Content-Type","text/html");self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
HTTPServer(("10.66.0.1",9000),Handler).serve_forever()
