import io
import json
import unittest
from contextlib import redirect_stdout
from urllib.error import HTTPError, URLError
from unittest.mock import patch
from rad.diagnostics import classify_http, public_probe, mcp_capabilities, diagnose_runtime, main
from rad.broker import Broker
from fakes import CONTRACTS, FakeBroker
from test_broker import Protocol


class Response:
    status = 200
    headers = {"Server": "synthetic", "Set-Cookie": "secret-cookie", "WWW-Authenticate": "Bearer"}
    def read(self, count): return b"secret-body-token"
    def __enter__(self): return self
    def __exit__(self, *args): pass


class DiagnosticsTests(unittest.TestCase):
    def test_http_status_does_not_invent_an_oracle_ban(self):
        for status, expected in [(200,"reachable"),(401,"reachable_authentication_required"),
                                  (405,"reachable_method_restricted"),(403,"access_denied_unattributed"),
                                  (429,"rate_limited"),(500,"upstream_error"),(302,"redirect"),(404,"http_error")]:
            self.assertEqual(classify_http(status,body="Site Unavailable"),expected)
        self.assertEqual(classify_http(403,{"X-Mitmproxy-Blocked-Reason":"policy"}),"network_policy_denied")

    def test_probe_is_fixed_target_bounded_and_redacted(self):
        calls=[]
        def opener(request,timeout):
            calls.append((request.full_url,request.headers,timeout))
            return Response()
        report=public_probe("oracle_console",opener)
        self.assertEqual(report["result"],"reachable")
        self.assertEqual(calls[0][0],"https://cloud.oracle.com/")
        self.assertNotIn("Authorization",calls[0][1])
        self.assertNotIn("Cookie",calls[0][1])
        self.assertTrue(report["oauth_challenge_present"])
        self.assertNotIn("secret",json.dumps(report))
        with self.assertRaises(ValueError): public_probe("https://attacker.invalid",opener)

    def test_openai_site_block_is_preserved_and_attributed_to_execution_environment(self):
        for flag in ["true", "TRUE", " true "]:
            self.assertEqual(classify_http(403, {"X-OpenAI-Site-Blocked": flag}),
                             "execution_environment_site_blocked")
        for flag in ["false", "", "unknown"]:
            self.assertEqual(classify_http(403, {"x-openai-site-blocked": flag}),
                             "access_denied_unattributed")
        class Blocked(Response):
            status = 403
            headers = {"X-OpenAI-Site-Blocked": "true", "Set-Cookie": "secret-cookie"}
        report = public_probe("oracle_console", lambda request, timeout: Blocked())
        self.assertEqual(report["result"], "execution_environment_site_blocked")
        self.assertEqual(report["headers"], {"x-openai-site-blocked": "true"})
        self.assertNotIn("secret", json.dumps(report))

    def test_probe_handles_denial_and_network_failure(self):
        def denied(request,timeout):
            raise HTTPError(request.full_url,403,"",{"Server":"synthetic"},io.BytesIO(b"Site Unavailable"))
        self.assertTrue(public_probe("oracle_console",denied)["site_unavailable_marker"])
        for error in [TimeoutError(), URLError("secret-token-in-url"), OSError("private")]:
            def broken(request,timeout): raise error
            report=public_probe("ibkr_mcp",broken)
            self.assertEqual(report["result"],"transport_unavailable")
            self.assertNotIn("secret",json.dumps(report))

    def test_mcp_review_mode_never_advertises_live_submission(self):
        r=mcp_capabilities("REVIEW_AND_APPROVE",["submit_order"])
        self.assertFalse(r["direct_order_submission"])
        self.assertTrue(r["broker_review_required"])
        self.assertFalse(mcp_capabilities(None,[])["direct_order_submission"])

    def test_autonomous_is_partition_scoped_and_requires_real_tools(self):
        tools={"preview_order","submit_order","get_order_rules","get_order_status",
               "get_account_balances","get_account_orders","cancel_order"}
        self.assertTrue(mcp_capabilities("AUTONOMOUS",tools)["direct_order_submission"])
        self.assertEqual(mcp_capabilities("AUTONOMOUS",tools)["scope"],"authorized_ai_partition_only")
        self.assertFalse(mcp_capabilities("AUTONOMOUS",tools-{"submit_order"})["direct_order_submission"])

    def test_runtime_reports_stage_without_private_account_or_exception(self):
        p=Protocol();b=Broker(p,"DU123",CONTRACTS,clock=lambda:100)
        r=diagnose_runtime(b)
        self.assertTrue(r["session_ready"]);self.assertFalse(r["trading_verified"])
        self.assertTrue(all(call[0]=="GET" for call in p.calls))
        self.assertNotIn("DU123",json.dumps(r))
        def failed(*args): raise RuntimeError("secret-account-and-token")
        b.request=failed
        self.assertEqual(diagnose_runtime(b)["code"],"broker_transport_failed")
        self.assertNotIn("secret",json.dumps(diagnose_runtime(b)))
        self.assertEqual(diagnose_runtime(FakeBroker())["code"],"diagnostic_transport_unavailable")

    def test_runtime_auth_and_account_errors_have_distinct_codes(self):
        cases=[("/iserver/auth/status",[],"invalid_broker_response"),
               ("/iserver/auth/status",{"competing":True},"competing_broker_session"),
               ("/iserver/auth/status",{"authenticated":False},"broker_authentication_required"),
               ("/iserver/accounts",None,"invalid_broker_response"),
               ("/iserver/accounts",{"accounts":[]},"selected_account_mismatch"),
               ("/portfolio/accounts",{},"invalid_broker_response"),
               ("/portfolio/accounts",[{"id":"DU123","currency":"USD"}],"account_base_currency_mismatch")]
        for path,data,code in cases:
            p=Protocol();p.data[path]=data
            self.assertEqual(diagnose_runtime(Broker(p,"DU123",CONTRACTS))["code"],code)

    def test_cli_has_no_config_or_secret_inputs(self):
        out=io.StringIO()
        with redirect_stdout(out),patch("rad.diagnostics.public_probe",return_value={"result":"reachable"}):
            main(["--network"])
        self.assertTrue(json.loads(out.getvalue())["public_network_only"])
        out=io.StringIO()
        with redirect_stdout(out):main([])
        self.assertIn("--network",out.getvalue())
