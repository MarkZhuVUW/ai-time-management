"""Non-mutating, redacted connection diagnostics. Never logs credentials or accounts."""
import argparse
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def _opener(request, timeout=10):
    return build_opener(_NoRedirect(), ProxyHandler({})).open(request, timeout=timeout)

PUBLIC_PROBES = {
    "oracle_console": "https://cloud.oracle.com/",
    "oracle_public_control": "https://www.oracle.com/cloud/",
    "oracle_sydney_identity": "https://identity.ap-sydney-1.oci.oraclecloud.com/20160918/regions",
    "ibkr_mcp": "https://api.ibkr.com/v1/api/mcp-public",
}
PUBLIC_HEADERS = {"server", "content-type", "via", "x-mitmproxy-blocked-reason", "x-denied-reason", "x-openai-site-blocked"}


def classify_http(status, headers=None, body=""):
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if 200 <= status < 300:
        return "reachable"
    if status == 401:
        return "reachable_authentication_required"
    if status == 405:
        return "reachable_method_restricted"
    if status == 403:
        if headers.get("x-openai-site-blocked", "").strip().lower() == "true":
            return "execution_environment_site_blocked"
        policy = headers.get("x-mitmproxy-blocked-reason", "") + headers.get("x-denied-reason", "")
        return "network_policy_denied" if policy.strip() else "access_denied_unattributed"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "upstream_error"
    if 300 <= status < 400:
        return "redirect"
    return "http_error"


def public_probe(name, opener=_opener):
    # Targets are server-owned. No caller URLs, account ids, cookies or tokens.
    if name not in PUBLIC_PROBES:
        raise ValueError("Unknown diagnostic target")
    request = Request(PUBLIC_PROBES[name], headers={"Accept": "application/json, text/event-stream, text/html"})
    try:
        try:
            response = opener(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            body = response.read(8192).decode("utf-8", errors="replace")
            headers = {k.lower(): str(v)[:160] for k, v in response.headers.items() if k.lower() in PUBLIC_HEADERS}
            status = response.status
            result = {"target": name, "status": status, "result": classify_http(status, headers, body), "headers": headers,
                      "site_unavailable_marker": "site unavailable" in body.lower(),
                      "oauth_challenge_present": bool(response.headers.get("WWW-Authenticate"))}
            # Deliberately omit bodies, response cookies and full redirect URLs.
            return result
    except (URLError, TimeoutError, OSError):
        return {"target": name, "status": None, "result": "transport_unavailable"}


def mcp_capabilities(flow_type, tool_names):
    names = set(tool_names)
    if flow_type == "REVIEW_AND_APPROVE":
        return {"flow": flow_type, "direct_order_submission": False, "broker_review_required": True,
                "reason": "instruction_is_not_an_order", "scope": "authorized_connection"}
    if flow_type == "AUTONOMOUS":
        required = {"preview_order", "submit_order", "get_order_rules", "get_order_status",
                    "get_account_balances", "get_account_orders", "cancel_order"}
        missing = sorted(required - names)
        return {"flow": flow_type, "direct_order_submission": not missing, "broker_review_required": False,
                "scope": "authorized_ai_partition_only", "missing_tools": missing,
                "reason": "tools_available" if not missing else "missing_required_tools"}
    return {"flow": "UNKNOWN", "direct_order_submission": False, "broker_review_required": True,
            "reason": "flow_not_verified", "scope": "none"}


def diagnose_runtime(broker):
    if callable(getattr(broker, "diagnostics", None)):
        return broker.diagnostics()
    result = {"provider": "ibkr_web_api", "stages": [], "session_ready": False, "trading_verified": False}
    if getattr(broker, "configured", True) is False:
        result["code"] = "broker_not_configured"
        return result
    if not hasattr(broker, "request"):
        result["code"] = "diagnostic_transport_unavailable"
        return result

    def read(path, shape, code):
        try:
            value = broker.request("GET", path)
            if not isinstance(value, shape):
                result["code"] = "invalid_broker_response"
                return None
            result["stages"].append({"code": code, "status": "ok"})
            return value
        except Exception:
            # Exception text may include private endpoints, identifiers or tokens.
            result["code"] = code + "_failed"
            return None

    auth = read("/iserver/auth/status", dict, "broker_transport")
    if auth is None:
        return result
    if auth.get("competing") is True:
        result["code"] = "competing_broker_session"
        return result
    if auth.get("authenticated") is not True or auth.get("connected") is not True:
        result["code"] = "broker_authentication_required"
        return result
    result["stages"].append({"code": "broker_authentication", "status": "ok"})
    accounts = read("/iserver/accounts", dict, "broker_account_access")
    if accounts is None:
        return result
    if broker.account not in accounts.get("accounts", []) or accounts.get("selectedAccount") != broker.account:
        result["code"] = "selected_account_mismatch"
        return result
    portfolio = read("/portfolio/accounts", list, "broker_portfolio_access")
    if portfolio is None:
        return result
    found = [row for row in portfolio if isinstance(row, dict) and row.get("id") == broker.account]
    if len(found) != 1 or found[0].get("currency") != "NZD":
        result["code"] = "account_base_currency_mismatch"
        return result
    result.update(code="broker_session_ready", session_ready=True)
    # Read-only session readiness is deliberately not a cash/quote/order acceptance test.
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", action="store_true", help="Probe fixed public endpoints without credentials")
    args = parser.parse_args(argv)
    if args.network:
        print(json.dumps({"public_network_only": True, "probes": [public_probe(name) for name in PUBLIC_PROBES]}, sort_keys=True))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

