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


def validate_runner(env, *, allow_push=False):
    if (env.get("GITHUB_REPOSITORY_ID") != "1493607562"
            or env.get("GITHUB_REF") != "refs/heads/master"
            or env.get("GITHUB_EVENT_NAME") not in ({"workflow_dispatch","push"} if allow_push else {"workflow_dispatch"})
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


def wait_for_aged_account_snapshot(reader):
    # Don't fake a timestamp: require an actual long-lived SDK subscription.
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        with reader.lock:
            current = reader.session
            downloaded = current.positions_downloaded_at if current else None
            if current is not None and current.connected() and downloaded is not None and reader.clock() - downloaded > 15:
                return current
        time.sleep(0.25)
    raise RuntimeError("Could not establish the aged account snapshot test precondition")


def resume_paper(page, expect, name="Acceptance fixture"):
    enable_fixture(page, expect, name)
    expect(page.locator("#strategy-safety")).to_contain_text("PAPER strategy execution is armed", timeout=85000)


def exercise_lifecycle(page, context, origin, expect, strategy_id, name="Acceptance fixture"):
    # The broker is real, but this test must never enter a broker order
    # window. Calendar/entry/exit execution is tested independently with a
    # synthetic broker in test_strategy_runner and test_strategy_calendar.
    # Retain the actual HTTP lifecycle handlers and broker reconciliations.
    card = page.locator(".strategy-card").filter(has_text=name)
    with patch("rad.strategy_runner.window_state", return_value="CLOSED"):
        for button, status in (("Enable","Enabled"),("Pause","Paused"),
                               ("Enable","Enabled"),("Stop","Halted"),
                               ("Disable","Disabled")):
            stage("paper_strategy_lifecycle_" + button.lower())
            action = card.get_by_role("button", name=button, exact=True)
            expect(action).to_be_enabled(timeout=45000)
            page.once("dialog", lambda dialog: dialog.accept())
            action.click()
            expect(card.locator(".strategy-state")).to_have_text(status, timeout=85000)
            response = context.request.get(origin+"/api/strategies", timeout=30000)
            check(response.ok, "Strategy list not available")
            item = next(row for row in response.json()["strategies"] if row["id"] == strategy_id)
            check(item["status"] == status.upper(), "Strategy lifecycle change not persisted")
    stage("paper_strategy_lifecycle_verified")


def exercise_internal_capital(page, context, origin, expect, strategy_id):
    # Entirely synthetic local ledger entries, not broker transfers.
    from decimal import Decimal
    card = page.locator(".strategy-card").filter(has_text="Acceptance fixture")
    for event_type, amount, total in (("ALLOCATION","200","1200"),("WITHDRAWAL","100","1100")):
        stage("paper_strategy_capital_" + event_type.lower())
        more = card.locator(".strategy-more")
        if not more.evaluate("(el) => el.open"):
            more.locator("summary").click()
        button = card.get_by_role("button", name="Capital", exact=True)
        expect(button).to_be_enabled(timeout=45000)
        button.click()
        page.locator("#strategy-capital-type").select_option(event_type)
        page.locator("#strategy-capital-amount").fill(amount)
        page.locator("#strategy-capital-dialog").get_by_role("button",name="Record Event").click()
        expect(page.locator("#strategy-capital-dialog")).to_be_hidden(timeout=30000)
        response = context.request.get(origin+"/api/strategies", timeout=30000)
        check(response.ok, "Capital ledger is unavailable")
        item = next(row for row in response.json()["strategies"] if row["id"] == strategy_id)
        check(Decimal(item["net_allocated_capital"]) == Decimal(total)
              and Decimal(item["cash_balance"]) == Decimal(total),
              "Capital event did not change strategy ledger correctly")
    stage("paper_strategy_capital_verified")


def exercise_second_strategy(page, context, origin, expect, strategy_id):
    from decimal import Decimal
    stage("paper_strategy_independent_capital")
    page.locator("#strategy-add").click()
    page.locator("#strategy-name").fill("Acceptance peer")
    page.locator("#strategy-symbol").fill("MU")
    page.locator("#strategy-currency").fill("USD")
    page.locator("#strategy-capital").fill("500")
    page.locator("#strategy-save").click()
    peer = page.locator(".strategy-card").filter(has_text="Acceptance peer")
    expect(peer.locator(".strategy-state")).to_have_text("Disabled", timeout=30000)
    rows = context.request.get(origin+"/api/strategies", timeout=30000).json()["strategies"]
    peer_id = next(row["id"] for row in rows if row["name"]=="Acceptance peer")
    source = page.locator(".strategy-card").filter(has_text="Acceptance fixture")
    more = source.locator(".strategy-more")
    if not more.evaluate("(el) => el.open"):
        more.locator("summary").click()
    source.get_by_role("button", name="Capital", exact=True).click()
    page.locator("#strategy-capital-type").select_option("TRANSFER")
    page.locator("#strategy-capital-target").select_option(peer_id)
    page.locator("#strategy-capital-amount").fill("100")
    page.locator("#strategy-capital-dialog").get_by_role("button",name="Record Event").click()
    expect(page.locator("#strategy-capital-dialog")).to_be_hidden(timeout=30000)
    rows = context.request.get(origin+"/api/strategies", timeout=30000).json()["strategies"]
    balances = {row["id"]:Decimal(row["cash_balance"]) for row in rows}
    check(balances=={strategy_id:Decimal("1000"),peer_id:Decimal("600")},
          "Independent strategy transfer did not conserve virtual funds")
    stage("paper_strategy_transfer_verified")
    return peer_id


def open_details(card):
    more = card.locator(".strategy-more")
    if not more.evaluate("el => el.open"):
        more.locator("summary").click()


def exercise_reports(page, expect):
    # Only the disposable fixture's flat ledger. Never export account data.
    stage("paper_strategy_reports")
    card = page.locator(".strategy-card").filter(has_text="Acceptance fixture")
    open_details(card)
    panel = card.locator(".strategy-history")
    for button, text in (("Capital History", "TRANSFER OUT"), ("Orders", "No orders recorded."),
                         ("Fills", "No fills recorded."), ("Audit", "LIFECYCLE"),
                         ("Performance", "Cash ledger · flat position")):
        card.get_by_role("button", name=button, exact=True).click()
        expect(panel).to_contain_text(text, timeout=30000)
        if button == "Capital History":
            expect(panel.locator(".strategy-history-row")).to_have_count(4)
        elif button == "Audit":
            for action in ("ENABLE", "PAUSE", "RESUME", "HALT", "DISABLE"):
                expect(panel).to_contain_text('"action":"' + action + '"')
    expect(panel).to_contain_text("USD 1,000.00")
    expect(page.locator("#strategy-total-capital")).to_have_text("USD 1,600.00")
    expect(page.locator("#strategy-combined-return")).to_have_text("0.00%")
    with page.expect_download() as exported:
        card.get_by_role("button", name="CSV Export", exact=True).click()
    download = exported.value
    try:
        header = "record_type,date,action,symbol,side,quantity,price,commission,currency,status,order_ref"
        check(download.suggested_filename == "mu-strategy.csv"
              and download.path().read_text(encoding="utf-8").splitlines() == [header],
              "Flat fixture export must be an empty order/fill ledger")
    finally:
        download.delete()
    stage("paper_strategy_reports_verified")


def exercise_modes(page, context, origin, expect):
    # The UI must round-trip every supported overnight combination before
    # real Paper reconciliation. Keep the existing two fixtures independent.
    days = ["MONDAY", "WEDNESDAY", "FRIDAY"]
    for weekend in (False, True):
        for reinvest in (False, True):
            label = ("weekend" if weekend else "weekday") + ("_reinvest" if reinvest else "_fixed")
            stage("paper_mode_" + label)
            name = "Schedule " + label
            page.locator("#strategy-add").click()
            page.locator("#strategy-name").fill(name)
            options = page.locator("#strategy-options")
            options.locator("summary").click()
            expect(options.locator("#strategy-weekdays input:checked")).to_have_count(5)
            expect(page.locator("#strategy-weekend")).to_be_checked()
            expect(page.locator("#strategy-reinvest")).not_to_be_checked()
            for day in ("Tuesday", "Thursday"):
                options.get_by_role("checkbox", name=day).uncheck()
            page.locator("#strategy-weekend").set_checked(weekend)
            page.locator("#strategy-reinvest").set_checked(reinvest)
            page.locator("#strategy-save").click()
            card = page.locator(".strategy-card").filter(has_text=name)
            expect(card.locator(".strategy-state")).to_have_text("Disabled", timeout=30000)
            open_details(card)
            card.get_by_role("button", name="Edit", exact=True).click()
            expect(page.locator("#strategy-capital")).to_be_disabled()
            options.locator("summary").click()
            check(page.locator("#strategy-weekend").is_checked() == weekend
                  and page.locator("#strategy-reinvest").is_checked() == reinvest,
                  "Paper options did not survive reopening")
            page.locator("#strategy-name").fill(name + " edited")
            page.locator("#strategy-save").click()
            expect(card.locator("h2")).to_have_text(name + " edited", timeout=30000)
            response = context.request.get(origin + "/api/strategies", timeout=30000)
            data = response.json()
            check(response.ok and data["mode"] == "PAPER" and len(data["strategies"]) == 3,
                  "Expected two original strategies and one schedule")
            row = next(item for item in data["strategies"] if item["name"] == name + " edited")
            check(row["status"] == "DISABLED" and row["trading_mode"] == "PAPER"
                  and row["type"] == "OVERNIGHT" and row["entry_order"] == "MOC"
                  and row["exit_order"] == "MOO" and row["allow_margin"] is False
                  and row["hold_over_weekend"] is weekend and row["reinvest_profits"] is reinvest
                  and row["trading_days"] == days, "Saved Paper schedule changed")
            exercise_lifecycle(page, context, origin, expect, row["id"], name)
            open_details(card)
            page.once("dialog", lambda dialog: dialog.accept())
            card.get_by_role("button", name="Archive", exact=True).click()
            expect(card).to_have_count(0, timeout=30000)
            expect(page.locator(".strategy-card")).to_have_count(2)
            stage("paper_mode_" + label + "_verified")


def enable_fixture(page, expect, name, button_name="Enable"):
    card=page.locator(".strategy-card").filter(has_text=name)
    button=card.get_by_role("button", name=button_name, exact=True)
    expect(button).to_be_enabled(timeout=45000)
    page.once("dialog", lambda dialog: dialog.accept())
    button.click()
    expect(card.locator(".strategy-state")).to_have_text("Enabled", timeout=85000)


def exercise_refresh_timeout(page, reader, expect):
    current = wait_for_aged_account_snapshot(reader)
    # Fault injection on the retired SDK socket only. The fallback must
    # establish an actual fresh socket, re-pin the real Paper account and
    # download real cash/positions. No credentials or writes are replayed.
    stage("paper_resume_after_missing_cash_callback")
    with patch.object(current.client, "reqAccountUpdates", return_value=None) as dropped, \
            patch.object(current, "timeout", 0.5):
        resume_paper(page, expect)
        check(dropped.call_count >= 2, "Missing callback fault was not reached")
    with reader.lock:
        check(reader.session is not current and not current.connected()
              and reader.session is not None and reader.session.connected()
              and reader.session.positions_downloaded_at is not None,
              "Resume did not recover through a fresh verified SDK download")
    stage("paper_resume_recovered_after_refresh_timeout")


def run_browser(origin, owner, credentials, runtime, targets, manual=False):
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
        # Verify the actual native scheduling control in the same authenticated
        # isolated Gateway. This changes neither API permission nor any order.
        check(targets[-1].engine.broker.ensure_auto_restart() is True,
              "Official Paper Gateway Auto restart setting was not verified")
        stage("paper_native_auto_restart_verified")
        if manual:
            from trade_history_acceptance import exercise_trade_history
            stage("paper_trade_history")
            outcome=exercise_trade_history(page,context,origin)
            print(json.dumps({"paper_trade_history":outcome}),flush=True)
            expect(page.locator('[data-page="strategies"]')).to_have_count(0)
            page.locator('[data-page="trade"]').click()
            expect(page.locator('[data-view="trade"]')).to_be_visible()
            expect(page.locator("#trade-mode")).to_have_text(re.compile(r"^PAPER · simulated · (Verify API with Preview \(no order\)|Manual API verified)$"))
            expect(page.locator("#trade-submit")).to_be_disabled()
            page.locator("#trade-new").click()
            expect(page.locator("#trade-dialog")).to_be_visible()
            # An actual WhatIf asks the authenticated broker for its commission
            # and margin estimate, without transmitting an order.
            for session in ("REGULAR","EXTENDED","ALL_DAY"):
                stage("manual_paper_preview_"+session.lower())
                page.locator("#trade-symbol").fill("MU")
                page.locator("#trade-quantity").fill("1")
                page.locator("#trade-type").select_option("LMT")
                # Use a realistic limit for the current verified December
                # 2026 MU market; a far-off price is rejected before IBKR can
                # return fees. WhatIf alone cannot execute.
                page.locator("#trade-price").fill("775")
                page.locator("#trade-session").select_option(session)
                with page.expect_response(lambda r:r.url.endswith("/api/manual-order/preview"),timeout=90000) as result:
                    page.locator("#trade-preview").click()
                check(result.value.ok,"Real Paper preview was rejected")
                data=result.value.json()
                check(data["paper"] is True and data["order"]["session"]==session,
                      "Manual preview account or session mismatch")
                check("estimated_fee" in data and isinstance(data.get("fee_currency"),str)
                      and re.fullmatch(r"[A-Z]{3}",data["fee_currency"])
                      and type(data["would_use_leverage"]) is bool,
                      "Actual commission currency or cash risk missing")
                expect(page.locator("#trade-preview-values")).to_contain_text("IBKR estimated commission")
                # Do not click submit. The user must personally confirm orders;
                # the independent synthetic browser test covers submission/cancel.
                if not data["allowed"]:
                    expect(page.locator("#trade-submit")).to_be_disabled()
                if session=="REGULAR":
                    # The label must follow the fresh dashboard evidence after
                    # the attended read-only WhatIf, without waiting for a list poll.
                    expect(page.locator("#trade-mode")).to_have_text("PAPER · simulated · Manual API verified",timeout=10000)
                stage("manual_paper_preview_"+session.lower()+"_verified")
            # Invalid market/extended combination is normalized by the UI.
            page.locator("#trade-type").select_option("MKT")
            expect(page.locator("#trade-session")).to_have_value("REGULAR")
            check(not errors,"Manual trade UI emitted an error")
            check(page.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth"),
                  "Mobile trade UI overflows")
            context.close();browser.close()
            stage("manual_paper_no_order_writes")
            return
        page.locator('[data-page="strategies"]').click()
        control = context.request.get(origin + "/api/strategy-control", timeout=30000)
        data = control.json()
        check(control.ok and data.get("mode") == "PAPER" and data.get("execution_enabled") is True
              and data["control"]["global_halt"] is True, "Fresh paper strategy control is not halted")
        # Fresh-login acceptance alone misses the original mobile failure:
        # Resume after the short-lived full-download freshness window expires.
        stage("paper_wait_for_aged_account_snapshot")
        reader = targets[-1].engine.broker.broker
        wait_for_aged_account_snapshot(reader)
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
        strategy_id = rows["strategies"][0]["id"]
        exercise_internal_capital(page, context, origin, expect, strategy_id)
        peer_id = exercise_second_strategy(page, context, origin, expect, strategy_id)
        wait_for_aged_account_snapshot(reader)
        exercise_lifecycle(page, context, origin, expect, strategy_id)
        exercise_reports(page, expect)
        exercise_modes(page, context, origin, expect)
        with patch("rad.strategy_runner.window_state", return_value="CLOSED"):
            enable_fixture(page, expect, "Acceptance fixture")
            enable_fixture(page, expect, "Acceptance peer")
            stage("paper_emergency_stop_two_enabled_strategies")
            page.once("dialog", lambda dialog: dialog.accept())
            page.get_by_role("button", name="Stop All Strategies").click()
            expect(page.locator("#strategy-safety")).to_contain_text("Global emergency stop is active", timeout=85000)
            expect(page.locator(".strategy-card .strategy-state")).to_have_text(["Halted","Halted"],timeout=85000)
        control = context.request.get(origin + "/api/strategy-control", timeout=30000)
        check(control.ok and control.json()["control"]["global_halt"] is True,
              "Emergency stop not restored")
        check(not errors, "UI emitted a runtime error")
        stage("paper_emergency_stop_verified")
        # A single explicit Enable must reconcile and enable only that strategy.
        with patch("rad.strategy_runner.window_state", return_value="CLOSED"):
            exercise_refresh_timeout(page, reader, expect)
            rows = context.request.get(origin + "/api/strategies", timeout=30000).json()
            check({row["id"]:row["status"] for row in rows["strategies"]} ==
                  {strategy_id:"ENABLED",peer_id:"HALTED"}, "Single enable unexpectedly started peer")
            enable_fixture(page, expect, "Acceptance peer")
            rows = context.request.get(origin + "/api/strategies", timeout=30000).json()
            check(all(row["status"]=="ENABLED" for row in rows["strategies"]), "Strategies not individually resumed")
            stage("paper_cap_probe")
            verify_cap(targets, next(row for row in rows["strategies"] if row["id"]==strategy_id))
            rows=context.request.get(origin+"/api/strategies",timeout=30000).json()["strategies"]
            check({row["id"]:row["status"] for row in rows} ==
                  {strategy_id:"HALTED",peer_id:"HALTED"}, "CAP did not stop both strategies")
            stage("paper_cap_stops_all_strategies")
        stage("paper_cap_reload_started")
        page.reload(wait_until="domcontentloaded")
        stage("paper_cap_reload_document_ready")
        nav = page.locator('[data-page="strategies"]')
        expect(nav).to_have_attribute("aria-current", "page", timeout=45000)
        expect(page.locator('[data-view="strategies"]')).to_be_visible(timeout=45000)
        expect(page.locator("#strategy-safety")).to_contain_text("No margin or leverage", timeout=45000)
        check(page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"),
              "CAP warning overflowed mobile viewport")
        # The actual mobile navigation must remain actionable after refresh
        # even with the longer CAP stop warning; do not force clicks.
        page.locator('[data-page="overview"]').click()
        nav.click()
        stage("paper_cap_reload_navigation_verified")
        expect(page.locator("#strategy-safety")).to_contain_text("Global emergency stop is active", timeout=45000)
        expect(page.locator("#strategy-safety")).to_contain_text("No margin or leverage", timeout=45000)
        expect(page.locator(".strategy-card .strategy-state")).to_have_text(["Halted","Halted"], timeout=45000)
        check(not errors, "UI emitted a runtime error")
        stage("paper_cap_persistence_after_reload")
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
        from rad.manual_trade import ManualTrade, ManualJournal
        history = PrivateHistory(root / "history")
        def manual_factory(bound,identity):
            return ManualTrade(bound,ManualJournal(root/"manual.json"))
        owner = secrets.token_urlsafe(32)  # unrelated to production website password
        app = App(SimpleNamespace(broker=UnconfiguredBroker(), lock=threading.RLock()), owner,
                  "http://127.0.0.1", manual_factory=manual_factory)
        app.owner_key = secrets.token_bytes(32)
        server = BoundedHTTPServer(("127.0.0.1", 0), handler(app))
        app.origin = "http://127.0.0.1:" + str(server.server_port)
        targets = []

        def make_target(bound):
            target = App(SimpleNamespace(broker=bound, lock=threading.RLock()),
                         secrets.token_urlsafe(32), app.origin, gateway_login=bound,
                         manual_factory=manual_factory, history_store=history)
            bound.snapshot_observer = target.observe_pnl
            targets.append(target)
            return target

        slot = provision_slot("primary", 4001, str(runtime.socket), runtime, make_target,
                              paper_port=4002, paper_execution_enabled=False, live_execution_enabled=False,manual_enabled=True)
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
                    patch.object(TWSReader, "cancel_strategy_order", forbidden), \
                    patch.object(TWSReader, "manual_submit", forbidden), \
                    patch.object(TWSReader, "manual_cancel", forbidden):
                pool.warm()
                check(pool.warmed is not None, "Fresh native Gateway could not be warmed")
                thread.start()
                reaper = pool.start_reaper()
                run_browser(app.origin, owner, user_password, runtime, targets, manual=True)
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
        validate_runner(os.environ,allow_push=True)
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
