"""Component tests using real HTTP, native bridge sockets and the pinned TWS SDK.

Only the broker and native window are simulated. No external connection, real
credentials, trading, or platform authentication bypass is involved.
"""
from contextlib import closing
import http.client
import json
import socketserver
import struct
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from ibapi.common import PROTOBUF_MSG_ID
from ibapi.message import IN, OUT
from ibapi.protobuf.AccountDataEnd_pb2 import AccountDataEnd
from ibapi.protobuf.AccountDataRequest_pb2 import AccountDataRequest
from ibapi.protobuf.AccountValue_pb2 import AccountValue
from ibapi.protobuf.CurrentTime_pb2 import CurrentTime
from ibapi.protobuf.ErrorMessage_pb2 import ErrorMessage
from ibapi.protobuf.ManagedAccounts_pb2 import ManagedAccounts
from ibapi.protobuf.NextValidId_pb2 import NextValidId
from ibapi.protobuf.PnL_pb2 import PnL
from ibapi.protobuf.PnLRequest_pb2 import PnLRequest

from rad.gateway_login import GatewayLogin
from rad.server import App, handler
from rad.tenant import BoundBroker, ResidentPool, Slot
from rad.tws import TWSReader, sdk_session


def read_exact(sock, count):
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise EOFError()
        data += chunk
    return data


def read_frame(sock):
    size = struct.unpack(">I", read_exact(sock, 4))[0]
    if not 0 < size < 65536:
        raise AssertionError("unexpected fixture frame size")
    return read_exact(sock, size)


def write_frame(sock, data):
    sock.sendall(struct.pack(">I", len(data)) + data)


class NativeWindow(socketserver.BaseRequestHandler):
    def handle(self):
        fixture = self.server.fixture
        command = read_frame(self.request).decode()
        if command == "LOGIN":
            attempt, username, password = (read_frame(self.request).decode() for _ in range(3))
            fixture.submissions.append((attempt, username, password))
            fixture.state = fixture.login_result
            if fixture.lose_reply:
                return  # Submission happened, but the reply was lost.
        elif command != "STATUS":
            raise AssertionError("unexpected native command")
        write_frame(self.request, fixture.state.encode())


class TWSPeer(socketserver.BaseRequestHandler):
    def handle(self):
        fixture = self.server.fixture
        self.request.settimeout(30)
        try:
            if read_exact(self.request, 4) != b"API\0" or not read_frame(self.request).startswith(b"v100.."):
                raise AssertionError("unexpected TWS handshake")
            # Modern protobuf-capable server, with the real pinned SDK decoder.
            write_frame(self.request, b"213\0synthetic\0")
            while True:
                frame = read_frame(self.request)
                code = int.from_bytes(frame[:4], "big") - PROTOBUF_MSG_ID
                fixture.requests.append(code)
                if code == OUT.START_API:
                    with fixture.lock:
                        fixture.connections += 1
                        fixture.peer = self.request
                        fixture.send(IN.NEXT_VALID_ID, NextValidId(orderId=1))
                        if fixture.approved:
                            fixture.send_identity()
                        fixture.started.set()
                elif code == OUT.REQ_ACCT_DATA:
                    request = AccountDataRequest.FromString(frame[4:])
                    if request.subscribe:
                        fixture.account_reads += 1
                        for key, value in (("NetLiquidation", "4000"), ("Leverage", "0.5"),
                                           ("CashBalance", "4000")):
                            fixture.send(IN.ACCT_VALUE, AccountValue(
                                key=key, value=value, currency="NZD", accountName=request.acctCode))
                        fixture.send(IN.ACCT_DOWNLOAD_END, AccountDataEnd(accountName=request.acctCode))
                elif code == OUT.REQ_CURRENT_TIME:
                    fixture.send(IN.CURRENT_TIME, CurrentTime(currentTime=123))
                elif code == OUT.REQ_PNL:
                    request = PnLRequest.FromString(frame[4:])
                    fixture.send(IN.PNL, PnL(reqId=request.reqId, dailyPnL=12.5,
                                             unrealizedPnL=0, realizedPnL=0))
                elif code in (OUT.CANCEL_PNL, OUT.CANCEL_PNL_SINGLE, OUT.REQ_PNL_SINGLE):
                    pass
                elif code != OUT.REQ_MARKET_DATA_TYPE:
                    raise AssertionError("unexpected SDK request: " + str(code))
        except (EOFError, ConnectionError):
            pass
        except OSError as exc:
            fixture.errors.append(type(exc).__name__)
        except Exception as exc:
            fixture.errors.append(str(exc))


class MockIBKR:
    """Independent loopback servers for native bridge and broker API."""
    def __init__(self, root, cleanup):
        self.state, self.login_result = "login_ready", "awaiting_confirmation"
        self.lose_reply = self.approved = False
        self.identity = "U123"
        self.submissions, self.requests, self.errors = [], [], []
        self.account_reads = self.connections = 0
        self.lock = threading.RLock()
        self.started = threading.Event()
        self.peer = None
        self.bridge_path = str(root / "bridge.sock")
        self.native = socketserver.UnixStreamServer(self.bridge_path, NativeWindow)
        self.tws = socketserver.ThreadingTCPServer(("127.0.0.1", 0), TWSPeer)
        self.tws.daemon_threads = True
        for server in (self.native, self.tws):
            server.fixture = self
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            cleanup(self.stop, server, thread)

    @staticmethod
    def stop(server, thread):
        server.shutdown()
        server.server_close()
        thread.join(5)

    def send(self, code, message):
        with self.lock:
            write_frame(self.peer, struct.pack(">I", code + PROTOBUF_MSG_ID) + message.SerializeToString())

    def send_identity(self):
        self.send(IN.MANAGED_ACCTS, ManagedAccounts(accountsList=self.identity + ","))

    def approve(self):
        with self.lock:
            self.approved = True
            self.state = "window_starting"
            if self.peer is not None:
                self.send_identity()

    def error(self, code):
        self.send(IN.ERR_MSG, ErrorMessage(id=-1, errorCode=code, errorMsg="synthetic"))

    def reset(self):
        with self.lock:
            self.state, self.login_result = "login_ready", "awaiting_confirmation"
            self.approved = self.lose_reply = False
            self.peer = None
            self.started.clear()

    def reader(self, clock):
        # Production restricts configurable ports; inject only the endpoint
        # into the normal SDK factory so the fixture can bind an ephemeral port.
        return TWSReader(clock=clock, factory=lambda _, now: sdk_session(self.tws.server_address[1], now))


class IBKRComponentTests(unittest.TestCase):
    BODY = {"attempt_id": "a" * 36, "username": "synthetic-user", "password": "synthetic-only"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.now = 1000
        self.mock = MockIBKR(root, self.addCleanup)
        self.resets = 0
        self.app = App(None, "fixture-pass", "http://127.0.0.1")
        self.app.owner_key = b"synthetic-owner-key"

        def target():
            reader = self.mock.reader(lambda: self.now)
            self.addCleanup(reader.close)
            bound = BoundBroker(reader, GatewayLogin(self.mock.bridge_path), clock=lambda: self.now)
            return App(SimpleNamespace(broker=bound), "fixture-pass", self.app.origin, gateway_login=bound)

        def prepare():
            self.resets += 1
            self.mock.reset()
            return target()

        self.pool = ResidentPool([Slot("primary", prepare, self.mock.reset)], root / "lease", clock=lambda: self.now)
        self.pool.warm()
        self.app.tenant_pool = self.pool
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.app))
        self.app.origin = f"http://127.0.0.1:{self.http.server_port}"
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(MockIBKR.stop, self.http, thread)
        self.cookie = self.csrf = ""
        result = self.request("/api/start", {"password": "fixture-pass"}, expected=200)
        self.csrf = result["csrf"]
        self.bound = next(iter(self.pool.leases.values())).target.engine.broker

    def request(self, path, body=None, expected=200):
        with closing(http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=30)) as conn:
            headers = {"Origin": self.app.origin, "Cookie": self.cookie, "X-CSRF-Token": self.csrf,
                       "Content-Type": "application/json"}
            conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            for name, value in response.getheaders():
                if name.lower() == "set-cookie" and value.startswith("rad_session="):
                    self.cookie = value.split(";")[0]
            self.assertIn(response.status, expected if isinstance(expected, tuple) else (expected,), data)
            return data

    def until(self, predicate):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.01)
        self.fail("broker callback did not arrive before deadline")

    def submit(self, body=None):
        return self.request("/api/gateway-login", body or self.BODY, expected=202)

    def pending(self):
        self.assertIn(self.request("/api/gateway-login/ready", expected=409)["code"], ("handshake_timeout", "account_auth_timeout"))
        self.assertTrue(self.mock.started.wait(30))
        self.until(lambda: self.bound.broker.session.handshake.is_set())
        self.assertEqual(self.request("/api/gateway-login/ready", expected=409)["code"], "account_auth_timeout")
        self.assertEqual(self.request("/api/dashboard", expected=409)["code"], "account_auth_timeout")
        self.assertEqual(self.mock.account_reads, 0)

    def approve(self):
        self.mock.approve()
        self.until(lambda: self.bound.broker.session.managed.is_set())
        self.assertTrue(self.request("/api/gateway-login/ready")["identity_verified"])
        data = self.request("/api/dashboard")
        self.assertEqual(data["nav_nzd"], "4000")
        self.assertTrue(data["read_only"])
        self.assertFalse(self.mock.errors)

    def test_attended_login_waits_for_both_sdk_callbacks_and_never_replays(self):
        self.assertEqual(self.request("/api/dashboard", expected=409)["code"], "broker_login_required")
        self.assertEqual(self.request("/api/gateway-login/status")["state"], "login_ready")
        result = self.submit()
        self.assertEqual(result["state"], "awaiting_confirmation")
        self.assertTrue(result["broker_pending"])
        self.pending()
        self.now += 16
        self.assertEqual(self.request("/api/gateway-login/status")["retry_in"], 0)
        self.assertTrue(self.submit()["broker_pending"])
        self.assertEqual(self.mock.submissions, [tuple(self.BODY[k] for k in ("attempt_id", "username", "password"))])
        self.approve()
        self.assertFalse(self.request("/api/session")["broker_pending"])
        self.assertEqual(self.mock.connections, 1)
        self.assertEqual(self.mock.account_reads, 1)

    def test_lost_login_reply_is_uncertain_and_can_still_complete(self):
        self.mock.lose_reply = True
        result = self.submit()
        self.assertEqual(result["state"], "uncertain")
        self.assertTrue(result["uncertain"])
        self.pending()
        self.submit()
        self.assertEqual(len(self.mock.submissions), 1)
        self.approve()

    def test_stalled_approval_can_reset_and_submit_to_fresh_window(self):
        self.submit()
        self.pending()
        self.now += 91
        self.assertEqual(self.request("/api/gateway-login/status")["expires_in"], 0)
        result = self.request("/api/gateway-login/reset", {})
        self.assertTrue(result["can_submit"])
        self.assertTrue(result["relogin_ready"])
        self.assertEqual(self.resets, 2)  # Initial warm plus explicit reset.
        self.assertFalse(self.request("/api/session")["broker_pending"])
        self.submit({**self.BODY, "attempt_id": "b" * 36})
        self.pending()
        self.approve()
        self.assertEqual(len(self.mock.submissions), 2)

    def test_upstream_outage_recovers_without_password_or_gateway_reset(self):
        self.submit()
        self.pending()
        self.approve()
        self.mock.error(1100)
        self.until(lambda: self.bound.broker.session.upstream_down)
        self.assertEqual(self.request("/api/dashboard", expected=409)["code"], "broker_upstream_unavailable")
        self.assertTrue(self.request("/api/gateway-login/status")["can_relogin"])
        self.mock.error(1102)
        self.until(lambda: self.bound.broker.session.dead)
        self.assertEqual(self.request("/api/dashboard", expected=409)["code"], "broker_disconnected")
        self.assertIsNone(self.bound.broker.session)
        self.now += 1
        self.assertEqual(self.request("/api/dashboard", expected=409)["code"], "broker_disconnected")
        self.assertEqual(self.mock.connections,1)
        self.now += 1
        result = self.request("/api/dashboard", expected=(200, 409))
        if "code" in result:
            self.assertIn(result["code"], ("handshake_timeout", "account_auth_timeout"))
        self.until(lambda: self.bound.broker.session.managed.is_set())
        self.assertEqual(self.request("/api/dashboard")["nav_nzd"], "4000")
        self.assertEqual(len(self.mock.submissions), 1)
        self.assertEqual(self.resets, 1)
        self.assertEqual(self.mock.connections, 2)
        self.assertFalse(self.mock.errors)

    def test_client_conflict_cannot_be_bypassed_by_dashboard_or_identity_poll(self):
        self.submit()
        self.pending()
        self.approve()
        self.mock.error(326)
        self.until(lambda: self.bound.broker.session.client_id_conflict)
        for seconds in (0,1,15,29):
            self.now = 1000 + seconds
            self.assertEqual(self.request("/api/dashboard", expected=409)["code"], "broker_disconnected")
            self.assertEqual(self.request("/api/gateway-login/ready",expected=409)["code"], "broker_disconnected")
            self.assertIsNone(self.bound.broker.history_identity())
            self.assertEqual(self.mock.connections,1)
            self.assertEqual(self.mock.account_reads,1)
        self.now += 1
        result = self.request("/api/dashboard", expected=(200,409))
        if "code" in result:
            self.assertIn(result["code"], ("handshake_timeout","account_auth_timeout"))
        self.until(lambda: self.bound.broker.session.managed.is_set())
        self.assertEqual(self.request("/api/dashboard")["nav_nzd"],"4000")
        self.assertEqual(self.mock.account_reads,2)
        self.assertEqual(self.mock.connections,2)
        self.assertEqual(len(self.mock.submissions),1)
        self.assertEqual(self.resets,1)
        self.assertFalse(self.mock.errors)

    def test_native_rejection_does_not_start_approval_and_can_retry(self):
        self.mock.login_result = "login_rejected"
        result = self.submit()
        self.assertEqual(result["state"], "login_rejected")
        self.assertFalse(self.request("/api/session")["broker_pending"])
        self.assertEqual(self.request("/api/gateway-login/ready", expected=409)["code"], "broker_login_required")
        self.assertEqual(self.mock.connections, 0)
        self.mock.login_result = "awaiting_confirmation"
        self.submit({**self.BODY, "attempt_id": "b" * 36})
        self.pending()
        self.approve()
        self.assertEqual(len(self.mock.submissions), 2)

    def test_owner_unlock_retains_verified_broker_without_resubmission(self):
        self.submit()
        self.pending()
        self.approve()
        old_cookie = self.cookie
        self.assertTrue(self.request("/api/logout", {})["broker_retained"])
        self.cookie = old_cookie
        self.request("/api/dashboard", expected=401)
        self.cookie = ""
        self.request("/api/start", {}, expected=403)
        result = self.request("/api/start", {"password": "fixture-pass"})
        self.csrf = result["csrf"]
        self.assertNotEqual(self.cookie, old_cookie)
        self.assertTrue(self.request("/api/gateway-login/ready")["identity_verified"])
        self.assertEqual(self.request("/api/dashboard")["nav_nzd"], "4000")
        self.assertEqual(len(self.mock.submissions), 1)
        self.assertEqual(self.mock.connections, 1)
        self.assertEqual(self.resets, 1)
        self.assertFalse(self.mock.errors)

    def test_anonymous_browser_cannot_access_verified_resident_session(self):
        self.submit()
        self.pending()
        self.approve()
        owner_cookie, owner_csrf = self.cookie, self.csrf
        self.cookie = self.csrf = ""
        for path in ("/api/dashboard", "/api/history", "/api/session",
                     "/api/gateway-login/status", "/api/gateway-login/ready",
                     "/api/diagnostics", "/api/events"):
            data = self.request(path, expected=401)
            self.assertNotIn("nav_nzd", data)
            self.assertNotIn("portfolio", data)
        self.request("/api/start", {}, expected=403)
        self.request("/api/logout", {}, expected=401)
        self.cookie, self.csrf = owner_cookie, owner_csrf
        self.assertEqual(self.request("/api/dashboard")["nav_nzd"], "4000")
        self.assertEqual(len(self.mock.submissions), 1)
        self.assertEqual(self.mock.connections, 1)
        self.assertEqual(self.resets, 1)
