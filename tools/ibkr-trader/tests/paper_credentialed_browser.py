"""Credentialed Paper-only acceptance on a disposable GitHub-hosted runner.

Runs the actual RadTrader browser, resident lease, native Java agent and official
IBKR SDK. No production route, account history, Cloudflare secret or deploy key
is used. No broker order submission/cancellation is permitted. The app's
production CAPTCHA remains unchanged (covered by separate production checks).
"""
import argparse
import hashlib
import json
import logging
import os
import re
from pathlib import Path
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from rad.broker import UnconfiguredBroker
from rad.gateway_login import GatewayLogin
from rad.history_import import PrivateHistory
from rad.risk import Rejected
from rad.server import App, BoundedHTTPServer, handler
from rad.strategy_store import StrategyStore
from rad.tenant import ResidentPool, provision_slot, port_closed
from rad.tws import TWSReader

STAGE = "guard"
# Stable x86_64 vendor release updated 2026-12-17. Independently obtained
# identical bytes from both official IBKR download hosts before pinning.
# This test-only pin does not update or restart the production ARM Gateway.
PAPER_GATEWAY_SHA256 = "b542186e2d78aab1877de7164720b4c389c08f7115d31207d31e026f4cea3c51"
# The reviewed native agent intentionally refuses other socket paths.
BRIDGE_SOCKET = Path("/run/rad-gateway-login/control.sock")


def stage(value):
    global STAGE
    STAGE = value
    print(json.dumps({"paper_acceptance_stage": value}), flush=True)


def validate_runner(env):
    if (env.get("GITHUB_REPOSITORY_ID") != "1493607562"
            or env.get("GITHUB_REF") != "refs/heads/master"
            or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise ValueError("Paper credentialed acceptance must use the owner repository's disposable master runner")


def paper_credentials(value):
    data = json.loads(value)
    if not isinstance(data, dict) or set(data) != {"username", "password"}:
        raise ValueError("Invalid Paper credential structure")
    user, password = data["username"], data["password"]
    if (not isinstance(user, str) or not user.lower().endswith("paper")
            or not isinstance(password, str) or not 1 <= len(password) <= 256
            or not 1 <= len(user) <= 256 or any(c in user + password for c in "\r\n\x00")):
        raise ValueError("Only a distinct Paper username is permitted")
    return user, password


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


class LocalRuntime:
    """Owns one fresh sandbox process; never contacts the production controller."""
    def __init__(self, root, installation, agent):
        self.root, self.installation, self.agent = root, installation, agent
        self.socket = BRIDGE_SOCKET
        info = self.socket.parent.lstat()
        check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
              and info.st_mode & 0o077 == 0 and not self.socket.exists()
              and not self.socket.is_symlink(), "Unsafe or occupied isolated bridge directory")
        self.process = None
        self.env = dict(os.environ)
        self.env["HOME"] = str(root / "home")
        (root / "home").mkdir(mode=0o700)
        options = installation / "ibgateway.vmoptions"
        source = options.read_text().splitlines()
        # Do not inherit production agent/options or change the vendor binaries.
        source = [line for line in source if not line.startswith(("-javaagent:", "-Xmx", "-Xms", "-Duser.home="))]
        options.write_text("\n".join(source + ["-Xmx512m", "-Xms64m",
            "-Duser.home=" + self.env["HOME"], "-javaagent:" + str(agent) + "=" + str(self.socket)]) + "\n")
        self.window_manager = None
        self.started = False
        self.closed = False

    def call(self, action, name):
        if name != "primary" or action not in {"prepare", "ensure", "release"}:
            raise ValueError("Invalid isolated runtime operation")
        if action == "release":
            self.close()
            return
        if self.closed:
            raise RuntimeError("Acceptance runtime has been released")
        if self.process is not None and self.process.poll() is None:
            if action == "ensure":
                return
            raise RuntimeError("Do not reset an existing acceptance session")
        if self.started:
            raise RuntimeError("No automatic retry of broker login")
        check(port_closed(4001) and port_closed(4002), "Broker listener exists before acceptance")
        self.started = True
        self.window_manager = subprocess.Popen(["openbox"], env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.process = subprocess.Popen([str(self.installation / "ibgateway")],
            cwd=self.root / "home", env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def close(self):
        self.closed = True
        for process in (self.process, self.window_manager):
            if process is None:
                continue
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
        self.socket.unlink(missing_ok=True)


def install(destination):
    # Reuse exactly the independently reviewed vendor digest, not an arbitrary
    # third-party image, and never install with the credential in the environment.
    from deploy.install_ibapi import download
    from deploy.setup_readonly_host import GATEWAY_URL
    check("RAD_PAPER_ACCEPTANCE_CREDENTIALS" not in os.environ, "Setup must not receive credentials")
    destination.mkdir(mode=0o700)
    installer = destination / "gateway.sh"
    try:
        try:
            download(GATEWAY_URL, PAPER_GATEWAY_SHA256, installer, 500 * 1024**2)
        except RuntimeError:
            if installer.is_file():
                with installer.open("rb") as stream:
                    print(json.dumps({"observed_vendor_sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                                      "vendor_bytes": installer.stat().st_size}), flush=True)
            raise
        stage("vendor_digest_verified")
        subprocess.run(["bash", str(installer), "-q", "-dir", str(destination / "gateway")],
                       check=True, timeout=300, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        check((destination / "gateway/ibgateway").is_file(), "Pinned vendor install is missing")
    finally:
        installer.unlink(missing_ok=True)


def native_failure_category(text):
    """Return a fixed label only; raw OCR/GUI text may contain private data."""
    text = " ".join(text.casefold().split())
    patterns = (
        ("competing_session", r"another (?:trading )?session|existing login session|already logged in|competing session|disconnect.*session"),
        ("authentication_required", r"two.factor|mobile (?:authentication|authenticator)|security code|verification code|approve.*(?:login|request)|ib key|challenge code|authentication challenge"),
        ("broker_rejected", r"invalid (?:user|password)|incorrect (?:username|password)|login failed|login unsuccessful|account.*locked|password.*expired"),
        ("gateway_connection_error", r"connection (?:failed|refused|timed out)|cannot connect|unable to connect|server.*unavailable|network error"),
        ("paper_warning", r"paper trading disclaimer|simulated trading account|simulated.*confirm|paper.*acknowledge"),
        ("gateway_connected_window", r"api client|connection status|market data farm"),
        ("login_form_visible", r"paper log in|live log in|forgot password|username.*password"),
        ("gateway_connecting", r"connecting|initializing|logging in|establishing connection"),
    )
    for category, expression in patterns:
        if re.search(expression, text):
            return category
    return "unclassified"


def native_timeout_metadata(runtime):
    # Never persist/copy a screenshot or log raw GUI text. Capture the isolated
    # display in memory once to distinguish the official prompts; no interaction.
    label = "diagnostic_unavailable"
    try:
        picture = subprocess.run(["import", "-window", "root", "png:-"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 check=True, timeout=8).stdout
        result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng"],
                                input=picture, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=15)
        label = native_failure_category(result.stdout.decode(errors="replace"))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        state = GatewayLogin(str(runtime.socket)).status().get("state")
    except Exception:
        state = "unavailable"
    safe_states = {"login_ready", "awaiting_confirmation", "login_rejected", "unsupported_layout",
                   "unavailable", "window_starting"}
    print(json.dumps({"paper_native_timeout": label, "native_state": state if state in safe_states else "other",
                      "paper_api_listening": not port_closed(4002),
                      "live_api_listening": not port_closed(4001)}), flush=True)


def verify_cap(targets, strategy):
    # Account and contract must both be verified by the real Paper Gateway.
    # Test a mathematically impossible order without actual order writes.
    runner = targets[-1].strategy_runner
    check(runner is not None and runner.mode == "PAPER", "Expected verified Paper runner")
    stage("paper_cap_contract_resolving")
    try:
        contract = runner.broker.strategy_contract(strategy["symbol"], strategy["currency"])
    except Rejected as exc:
        stage("paper_cap_contract_unavailable" if "Nasdaq NMS" in str(exc) else "paper_cap_contract_request_rejected")
        raise
    stage("paper_cap_contract_verified")
    snapshot = runner.broker.strategy_snapshot()
    check(snapshot.get("authenticated") is True and bool(snapshot.get("timestamp")),
          "Actual Paper cash/positions snapshot not verified")
    stage("paper_cap_broker_snapshot_verified")
    check(runner.store.control_state(runner.scope)["global_halt"] is False,
          "CAP must trigger a new global halt, not inherit one")
    try:
        with runner.serialized():
            runner._pre_trade_check(strategy, "ENTRY", contract, 10**9)
    except Rejected as exc:
        if "超过可用现金/分配资本" not in str(exc):
            stage("paper_cap_unexpected_rejection")
            raise
    else:
        raise RuntimeError("Impossible order was not blocked")
    control = runner.store.control_state(runner.scope)
    check(control["global_halt"] is True and "No margin or leverage" in control.get("alert",""),
          "CAP halt and alert did not persist")
    stage("paper_cap_numeric_limit_verified")


def run_browser(origin, owner, credentials, runtime, targets):
    from playwright.sync_api import sync_playwright, expect
    submitted = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 402, "height": 874},
                                      is_mobile=True, has_touch=True,
                                      service_workers="block")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda _: errors.append(True))

        def guard_login(route):
            body = route.request.post_data_json
            allowed = (isinstance(body, dict) and body.get("paper") is True
                       and body.get("username") == credentials[0] and not submitted)
            if not allowed:
                route.abort()
                return
            submitted.append(True)
            route.continue_()

        page.route("**/api/gateway-login", guard_login)
        stage("owner_login")
        check(context.request.get(origin + "/api/dashboard").status == 401, "Guest was not denied")
        page.goto(origin, wait_until="domcontentloaded")
        expect(page.locator("#password")).to_be_visible(timeout=30000)
        expect(page.locator("#entry-button")).to_be_enabled(timeout=30000)
        page.locator("#password").fill(owner)
        page.locator("#entry-button").click()
        expect(page.locator("#gateway-dialog")).to_be_visible(timeout=30000)
        expect(page.locator("#ibkr-connect")).to_be_enabled(timeout=60000)
        stage("fresh_paper_login")
        page.locator("#ibkr-paper").check()
        check(page.locator("#ibkr-paper").is_checked(), "Paper switch not enabled")
        page.locator("#ibkr-username").fill(credentials[0])
        page.locator("#ibkr-password").fill(credentials[1])
        page.locator("#ibkr-connect").click()
        # One login only; any broker-requested MFA remains the owner's action.
        stage("awaiting_broker_verification")
        try:
            expect(page.locator("#gateway-dialog")).to_be_hidden(timeout=150000)
        except Exception:
            native_timeout_metadata(runtime)
            raise
        check(submitted == [True], "Expected exactly one paper login")
        response = context.request.get(origin + "/api/dashboard", timeout=30000)
        check(response.ok and response.json().get("paper") is True,
              "Actual broker dashboard is not verified Paper")
        check(port_closed(4001) and not port_closed(4002), "Unexpected broker API port")
        stage("paper_dashboard_verified")
        page.locator('[data-page="strategies"]').click()
        control = context.request.get(origin + "/api/strategy-control", timeout=30000)
        data = control.json()
        check(control.ok and data.get("mode") == "PAPER" and data.get("execution_enabled") is True
              and data["control"]["global_halt"] is True, "Fresh paper strategy control is not halted")
        # Fresh-login acceptance alone misses the original mobile failure:
        # Resume after the short-lived full-download freshness window expires.
        stage("paper_wait_for_aged_account_snapshot")
        reader = targets[-1].engine.broker.broker
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            with reader.lock:
                session = reader.session
                downloaded = session.positions_downloaded_at if session else None
                aged = downloaded is not None and reader.clock() - downloaded > 15
            if aged:
                break
            time.sleep(0.25)
        check(aged, "Could not establish the aged account snapshot test precondition")
        stage("clear_global_stop")
        clear = page.get_by_role("button", name="Clear Global Stop")
        expect(clear).to_be_enabled(timeout=45000)
        clear.click()
        expect(page.locator("#strategy-resume-phrase")).to_have_text("RESUME PAPER STRATEGIES")
        page.locator("#strategy-resume-input").fill("RESUME PAPER STRATEGIES")
        page.locator("#strategy-resume-dialog").get_by_role("button", name="Confirm").click()
        expect(page.locator("#strategy-safety")).to_contain_text("PAPER strategy execution is armed", timeout=85000)
        control = context.request.get(origin + "/api/strategy-control", timeout=30000)
        check(control.ok and control.json()["control"]["global_halt"] is False, "Broker reconciliation did not clear halt")
        stage("paper_global_stop_cleared")
        # Use a synthetic allocation in a disposable ledger, never the user's real
        # saved strategies. Saving disabled must never send an order.
        page.locator("#strategy-add").click()
        page.locator("#strategy-name").fill("Acceptance fixture")
        page.locator("#strategy-symbol").fill("MU")
        page.locator("#strategy-currency").fill("USD")
        page.locator("#strategy-capital").fill("1000")
        page.locator("#strategy-save").click()
        expect(page.locator("#strategy-list")).to_contain_text("Acceptance fixture", timeout=30000)
        rows = context.request.get(origin + "/api/strategies", timeout=30000).json()
        check(rows["mode"] == "PAPER" and len(rows["strategies"]) == 1
              and rows["strategies"][0]["status"] == "DISABLED",
              "Saved strategy must remain disabled")
        stage("disabled_strategy_saved")
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Emergency Stop").click()
        expect(page.locator("#strategy-safety")).to_contain_text("Global emergency stop is active", timeout=85000)
        control = context.request.get(origin + "/api/strategy-control", timeout=30000)
        check(control.ok and control.json()["control"]["global_halt"] is True,
              "Emergency stop not restored")
        check(not errors, "UI emitted a runtime error")
        stage("paper_emergency_stop_verified")
        # Clear through the actual UI once more, with no active strategy, so
        # the separate CAP test must transition from armed to halted itself.
        expect(clear).to_be_enabled(timeout=45000)
        clear.click()
        expect(page.locator("#strategy-resume-phrase")).to_have_text("RESUME PAPER STRATEGIES")
        page.locator("#strategy-resume-input").fill("RESUME PAPER STRATEGIES")
        page.locator("#strategy-resume-dialog").get_by_role("button", name="Confirm").click()
        expect(page.locator("#strategy-safety")).to_contain_text("PAPER strategy execution is armed", timeout=85000)
        stage("paper_cap_probe")
        verify_cap(targets, rows["strategies"][0])
        page.reload(wait_until="domcontentloaded")
        page.locator('[data-page="strategies"]').click()
        expect(page.locator("#strategy-safety")).to_contain_text("Global emergency stop is active", timeout=45000)
        context.close()
        browser.close()


def acceptance(installation, agent):
    user_password = paper_credentials(os.environ.pop("RAD_PAPER_ACCEPTANCE_CREDENTIALS"))
    logging.disable(logging.CRITICAL)
    check(port_closed(4001) and port_closed(4002), "Runner already has a Gateway")
    check(installation.is_dir() and agent.is_file(), "Reviewed gateway inputs missing")
    with tempfile.TemporaryDirectory(prefix="rad-paper-", dir=os.environ["RUNNER_TEMP"]) as tmp:
        root = Path(tmp)
        runtime = LocalRuntime(root, installation, agent)
        store = StrategyStore(root / "isolated.sqlite3")
        history = PrivateHistory(root / "history")
        owner = secrets.token_urlsafe(32)  # unrelated to production website password
        app = App(SimpleNamespace(broker=UnconfiguredBroker(), lock=threading.RLock()), owner,
                  "http://127.0.0.1", strategy_store=store)
        app.owner_key = secrets.token_bytes(32)
        server = BoundedHTTPServer(("127.0.0.1", 0), handler(app))
        app.origin = "http://127.0.0.1:" + str(server.server_port)
        targets = []

        def make_target(bound):
            target = App(SimpleNamespace(broker=bound, lock=threading.RLock()),
                         secrets.token_urlsafe(32), app.origin, gateway_login=bound,
                         strategy_store=store, history_store=history)
            bound.snapshot_observer = target.observe_pnl
            bound.on_verified = target.ensure_strategy_runner
            bound.on_close = target.stop_strategy_runner
            targets.append(target)
            return target

        slot = provision_slot("primary", 4001, str(runtime.socket), runtime, make_target,
                              paper_port=4002, paper_execution_enabled=True, live_execution_enabled=False)
        pool = app.tenant_pool = ResidentPool([slot], root / "resident.json")
        # Safety belt for test only: the actual read + native permissions path is
        # untouched, but SDK submission and cancellation must never be invoked.
        writes = []
        def forbidden(*args, **kwargs):
            writes.append(True)
            raise RuntimeError("Broker writes forbidden for this acceptance")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        reaper = None
        try:
            stage("native_gateway_start")
            with patch.object(TWSReader, "submit_strategy_order", forbidden), \
                    patch.object(TWSReader, "cancel_strategy_order", forbidden):
                pool.warm()
                check(pool.warmed is not None, "Fresh native Gateway could not be warmed")
                thread.start()
                reaper = pool.start_reaper()
                run_browser(app.origin, owner, user_password, runtime, targets)
                check(not writes, "Unexpected broker order write was attempted")
            stage("verified_no_broker_writes")
        finally:
            if reaper is not None:
                reaper.set()
                pool.wake.set()
            if thread.is_alive():
                server.shutdown()
                thread.join(5)
            server.server_close()
            for target in targets:
                target.stop_strategy_runner()
                try:
                    target.engine.broker.close()
                except Exception:
                    pass
            runtime.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("install", "acceptance"))
    parser.add_argument("destination", type=Path)
    parser.add_argument("--agent", type=Path)
    args = parser.parse_args()
    try:
        validate_runner(os.environ)
        if args.phase == "install":
            stage("pinned_gateway_install")
            install(args.destination)
        else:
            check(args.agent is not None, "Missing tested native agent")
            acceptance(args.destination / "gateway", args.agent)
        stage(args.phase + "_passed")
    except Exception as exc:
        # Playwright exceptions can contain input or private DOM values. Never
        # print the exception, traceback, page, screenshots or actual account data.
        print(json.dumps({"paper_acceptance_failed": STAGE, "error_type": type(exc).__name__}), flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
