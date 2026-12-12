"""Local health and HTTP boundary regressions (no external services)."""
from contextlib import contextmanager
import http.client
from pathlib import Path
import sqlite3
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from control.server import BoundedServer, handler
from control.store import Store


class LocalHealthTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.store = Store(Path(self.work.name)/"test.sqlite")
        self.token = "a"*32
        self.server = BoundedServer(("127.0.0.1",0), None)
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = handler(self.store,self.token,self.port)
        self.thread = threading.Thread(target=self.server.serve_forever,kwargs={"poll_interval":0.01},daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self,path,method="GET",body=None,headers=None):
        import json
        h={"Authorization":"Bearer "+self.token}
        if method=="POST":
            h.update({"Origin":f"http://127.0.0.1:{self.port}","Content-Type":"application/json"})
        h.update(headers or {})
        c=http.client.HTTPConnection("127.0.0.1",self.port,timeout=3)
        try:
            c.request(method,path,body=body,headers=h)
            r=c.getresponse()
            return r.status,json.loads(r.read()),dict(r.getheaders())
        finally:
            c.close()

    def test_health_is_local_only_and_authenticated(self):
        uid=self.store.add_user({"email":"private@example.test"})
        self.assertEqual(self.request("/api/health",headers={"Authorization":""})[0],401)
        self.assertEqual(self.request("/api/health",headers={"Host":"example.test"})[0],403)
        status,data,headers=self.request("/api/health")
        self.assertEqual(status,200)
        self.assertEqual(data["database"],"available")
        self.assertEqual(data["scope"],"local_control_plane")
        self.assertEqual(data["gateway_status"],"unknown")
        self.assertEqual(data["payment_status"],"unknown")
        self.assertFalse(data["deployed"])
        self.assertGreaterEqual(data["uptime_seconds"],0)
        self.assertNotIn(uid,str(data))
        self.assertNotIn("private@example.test",str(data))
        self.assertEqual(headers["Cache-Control"],"no-store")

    def test_database_failure_returns_redacted_503(self):
        @contextmanager
        def unavailable(*args,**kwargs):
            raise sqlite3.OperationalError("secret database path")
            yield
        with patch.object(self.store,"db",unavailable):
            for path in ("/api/health","/api/state","/api/desired"):
                with self.subTest(path=path):
                    status,data,_=self.request(path)
                    self.assertEqual(status,503)
                    self.assertNotIn("secret database path",str(data))
                    if path=="/api/health":
                        self.assertEqual(data["status"],"degraded")
                        self.assertEqual(data["database"],"unavailable")
        self.assertEqual(self.request("/api/health")[0],200)

    def test_customer_bearer_cannot_read_operator_health(self):
        uid=self.store.add_user({"email":"customer@example.test"})
        token=self.store.issue_customer_token(uid)
        # Customer credentials are valid for their own portal, never for admin health.
        self.assertIsInstance(token,dict)
        self.assertEqual(self.request("/api/health",headers={"Authorization":"Bearer "+token["token"]})[0],401)

    def test_request_boundaries(self):
        cases=[
            ("/api/users","{}",{"Origin":"https://example.test"},403),
            ("/api/users","{}",{"Content-Type":"text/plain"},415),
            ("/api/users","[]",{},400),
            ("/api/users","{",{},400),
            ("/api/users","",{},413),
            ("/api/users","x"*16385,{},413),
            ("/api/unknown","{}",{},404),
            ("/api/sandbox/webhook","{}",{},403),
        ]
        for path,body,headers,expected in cases:
            with self.subTest(path=path,expected=expected):
                self.assertEqual(self.request(path,"POST",body,headers)[0],expected)
        self.assertEqual(self.request("/api/unknown")[0],404)

    def test_customer_database_failure_and_recovery(self):
        uid=self.store.add_user({"email":"fault@example.test"})
        token=self.store.issue_customer_token(uid)["token"]
        headers={"Authorization":"Bearer "+token}
        @contextmanager
        def unavailable(*args,**kwargs):
            raise sqlite3.OperationalError("private database path")
            yield
        with patch.object(self.store,"db",unavailable):
            for path,method,body in (
                ("/api/customer/state","GET",None),
                ("/api/customer/export","GET",None),
                ("/api/customer/logout","POST","{}"),
                ("/api/users","POST",'{"email":"new@example.test"}'),
            ):
                with self.subTest(path=path):
                    h=headers if "/customer/" in path else {}
                    status,data,_=self.request(path,method,body,h)
                    self.assertEqual(status,503)
                    self.assertEqual(data,{"error":"Local data unavailable"})
        self.assertEqual(self.request("/api/customer/state",headers=headers)[0],200)

    def raw_status(self,method,path,headers,body=b""):
        request=(f"{method} {path} HTTP/1.1\r\n"+"\r\n".join(headers)+"\r\n\r\n").encode()+body
        with socket.create_connection(("127.0.0.1",self.port),timeout=3) as client:
            client.sendall(request)
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as stream:
                return int(stream.readline().split()[1])

    def test_ambiguous_security_and_framing_headers_rejected(self):
        host=f"Host: 127.0.0.1:{self.port}"
        auth="Authorization: Bearer "+self.token
        origin=f"Origin: http://127.0.0.1:{self.port}"
        basic=[host,auth,origin,"Content-Type: application/json","Content-Length: 2"]
        cases=[
            ("GET","/api/health",[host,host,auth],b"",403),
            ("GET","/api/health",[host,auth,auth],b"",401),
            ("POST","/api/users",basic+[origin],b"{}",403),
            ("POST","/api/users",basic+["Content-Type: application/json"],b"{}",415),
            ("POST","/api/users",basic+["Content-Length: 2"],b"{}",400),
            ("POST","/api/users",basic+["Transfer-Encoding:"],b"{}",400),
            ("POST","/api/users",basic,b"{",400),
        ]
        for method,path,headers,body,expected in cases:
            with self.subTest(headers=headers,expected=expected):
                self.assertEqual(self.raw_status(method,path,headers,body),expected)
        self.assertEqual(self.store.snapshot()["users"],[])

    def test_auth_rate_limit_and_recovery(self):
        from control.security import RateGate
        clock=[100.0]
        gate=RateGate(limit=2,window=60,clock=lambda:clock[0])
        with patch("control.server.RateGate",return_value=gate):
            # A separate local handler allows deterministic time without sleeping.
            self.server.RequestHandlerClass=handler(self.store,self.token,self.port)
        for _ in range(2):
            self.assertEqual(self.request("/api/health",headers={"Authorization":""})[0],401)
        self.assertEqual(self.request("/api/health")[0],429)
        clock[0]+=60
        self.assertEqual(self.request("/api/health")[0],200)

    def test_signed_webhook_database_fault_is_retryable(self):
        import hashlib,hmac,json
        secret="test-webhook"
        self.server.RequestHandlerClass=handler(self.store,self.token,self.port,webhook_secret=secret)
        raw=json.dumps({"id":"evt_fixture","type":"ignored.fixture","livemode":False})
        stamp=self.store.now()
        signature=hmac.new(secret.encode(),f"{stamp}.{raw}".encode(),hashlib.sha256).hexdigest()
        headers={"Stripe-Signature":f"t={stamp},v1={signature}"}
        @contextmanager
        def unavailable(*args,**kwargs):
            raise sqlite3.OperationalError("secret")
            yield
        with patch.object(self.store,"db",unavailable):
            status,data,_=self.request("/api/sandbox/webhook","POST",raw,headers)
            self.assertEqual(status,503)
            self.assertEqual(data,{"error":"Local data unavailable"})
        self.assertEqual(self.request("/api/sandbox/webhook","POST",raw,headers)[0],200)
