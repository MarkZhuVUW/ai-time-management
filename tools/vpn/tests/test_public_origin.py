"""The fixed HTTPS reverse-proxy origin does not trust forwarding headers."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Invalid
from control.server import handler,configured_origin

class PublicOriginTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"db");self.token="fixture-admin-token"*3
        self.server=ThreadingHTTPServer(("127.0.0.1",0),None);self.port=self.server.server_port
        self.server.RequestHandlerClass=handler(self.store,self.token,self.port,public_origin="https://vpn.fixture.example",revision="a"*40)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
    def request(self,method,path,data=None,host="vpn.fixture.example",origin="https://vpn.fixture.example",auth=True,extra=None):
        headers={"Host":host,"Origin":origin,"Content-Type":"application/json"}
        if auth:headers["Authorization"]="Bearer "+self.token
        headers.update(extra or {})
        c=HTTPConnection("127.0.0.1",self.port,timeout=3)
        try:
            c.request(method,path,None if data is None else json.dumps(data),headers)
            r=c.getresponse();raw=r.read()
            return r.status,json.loads(raw) if r.getheader("Content-Type","").startswith("application/json") else raw
        finally:c.close()
    def test_configured_https_origin_allows_authenticated_proxy_requests(self):
        self.assertEqual(self.request("GET","/api/state")[0],200)
        self.assertEqual(self.request("GET","/api/state",auth=False)[0],401)
        self.assertEqual(self.request("POST","/api/users",{"email":"public@fixture.example"})[0],200)
        health=self.request("GET","/api/health")[1]
        self.assertTrue(health["deployed"]);self.assertEqual(health["revision"],"a"*40)
    def test_other_hosts_origins_and_forwarding_header_claims_reject(self):
        self.assertEqual(self.request("GET","/api/state",host="evil.fixture.example")[0],403)
        self.assertEqual(self.request("POST","/api/users",{"email":"bad@fixture.example"},origin="https://evil.fixture.example")[0],403)
        self.assertEqual(self.request("GET","/api/state",host="evil.fixture.example",extra={"X-Forwarded-Host":"vpn.fixture.example","X-Forwarded-Proto":"https"})[0],403)
        self.assertEqual(self.store.snapshot()["users"],[])
    def test_explicit_loopback_management_remains_authenticated(self):
        host=f"127.0.0.1:{self.port}"
        self.assertEqual(self.request("GET","/api/state",host=host,origin="http://"+host)[0],200)
        self.assertEqual(self.request("GET","/api/state",host=host,origin="http://"+host,auth=False)[0],401)
    def test_origin_configuration_cannot_contain_url_commands_or_credentials(self):
        for value in ("http://vpn.fixture.example","https://vpn.fixture.example/","https://vpn.fixture.example/a","https://user:secret@vpn.fixture.example","https://vpn.fixture.example?token=x","https://vpn.fixture.example#x","https://vpn.fixture.example:0","https://vpn.fixture.example\nx","https://vpn.fixture.example;cmd"):
            with self.subTest(value=value),self.assertRaises(Invalid):configured_origin(value)
        self.assertIsNone(configured_origin(None))
        self.assertEqual(configured_origin("https://VPN.fixture.example"),"https://vpn.fixture.example")

if __name__=="__main__":unittest.main()
