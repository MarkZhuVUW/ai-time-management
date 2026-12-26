"""Authenticated, same-origin HTTP application.

Portfolio reads are read-only. Strategy orders exist only behind separate
private-config Paper/Live opt-ins (default off) plus the global halt.
"""
import hashlib
import hmac
import csv
import io
import json
import mimetypes
import os
import re
from pathlib import Path
import secrets
import threading
import time
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from datetime import datetime
from contextlib import contextmanager
from collections import deque
from .account_identity import valid_account_id, paper_account_id
from .broker import Broker, Transport, UnconfiguredBroker
from .history import load
from .diagnostics import diagnose_runtime
from .risk import Rejected, number
from .gateway_login import GatewayLogin, response as login_response
from .eventlog import event, recent, request_context, start_memory_monitor
from .history_import import PrivateHistory
from .benchmark import BenchmarkCache,fetch_fx_rates
from .tenant import TenantPool, ResidentPool, ResetClient, provision_slot
from .captcha import Turnstile, ORIGIN as CAPTCHA_ORIGIN
from .strategy_store import StrategyStore
from .strategy_runner import StrategyRunner
from .strategy_accounting import net_allocated_capital
from .strategy_valuation import record_valuation
from .us_calendar import NY

RELEASE_ROOT = Path(__file__).resolve().parent.parent
PRODUCTION_SITE = Path("/opt/rad-trader/current/site")
# Only the fixed root-owned production symlink can hot-switch assets.
SITE = PRODUCTION_SITE if RELEASE_ROOT.parent == Path("/opt/rad-trader/releases") else RELEASE_ROOT / "site"
STATIC = {"/": "index.html", "/app.js": "app.js", "/model.js": "model.js", "/style.css": "style.css",
          "/icon.svg": "icon.svg", "/manifest.webmanifest": "manifest.webmanifest"}
GATEWAY_STATIC = {"/gateway/vnc.html": "gateway.html", "/gateway/input.js": "gateway.js",
                  "/gateway/input.css": "gateway.css", "/gateway/input-model.js": "gateway-input.js"}

def site_revision():
    """Identify the active immutable public release, even after a static-only switch."""
    if SITE != PRODUCTION_SITE:
        return None
    try:
        revision = SITE.resolve(strict=True).parent.name
    except OSError:
        return None
    return revision if re.fullmatch(r"[0-9a-f]{40}", revision) else None


class App:
    def __init__(self, engine, password, origin, history_path=None, tailnet_user=None, gateway_login=None, history_store=None, benchmark_cache=None, flex_sync=None, tenant_pool=None, strategy_store=None, strategy_runner=None, manual_factory=None):
        if not isinstance(password, str) or not password or any(c in password for c in "\r\n\x00"):
            raise Rejected("应用密码不能为空或包含换行、空字符")
        parts = urlsplit(origin)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")):
            raise Rejected("私有访问必须使用 HTTPS")
        if parts.path or parts.query or parts.fragment or parts.username:
            raise Rejected("应用 Origin 格式无效")
        if tailnet_user is not None and (not isinstance(tailnet_user, str) or "@" not in tailnet_user
                                        or any(c.isspace() for c in tailnet_user) or parts.scheme != "https"):
            raise Rejected("Tailscale 身份必须限定为 HTTPS 下的指定用户")
        self.engine, self.origin, self.history_path = engine, origin, history_path
        self.tailnet_user = tailnet_user
        self.salt = secrets.token_bytes(32)
        self.password = hashlib.pbkdf2_hmac("sha256", password.encode(), self.salt, 200000)
        self.sessions, self.attempts = {}, {}
        self.auth_lock = threading.Lock()
        self.public_attempts = {"start":deque(),"broker_login":deque(),"captcha":deque()}
        self.gateway_login = gateway_login
        self.history_store, self.benchmark_cache = history_store, benchmark_cache
        self.flex_sync=flex_sync
        self.tenant_pool=tenant_pool
        self.strategy_store=strategy_store
        self.strategy_runner=strategy_runner
        self.manual_factory=manual_factory
        self.manual_trade=None
        self.manual_account=None
        self._manual_lock=threading.Lock()
        self._strategy_runner_lock=threading.Lock()
        self.owner_key=None
        self.captcha=None

    def owner_device(self, token):
        if not self.owner_key or not isinstance(token,str) or not re.fullmatch(r"[0-9]{10}[.][A-Za-z0-9_-]{43}[.][a-f0-9]{64}",token):return False
        expiry,nonce,signature=token.split(".")
        expected=hmac.new(self.owner_key,(expiry+"."+nonce).encode(),hashlib.sha256).hexdigest()
        return int(expiry)>time.time() and hmac.compare_digest(signature,expected)

    def owner_cookie(self):
        age=30*86400
        value=str(int(time.time())+age)+"."+secrets.token_urlsafe(32)
        value+="."+hmac.new(self.owner_key,value.encode(),hashlib.sha256).hexdigest()
        return "rad_device="+value+"; Path=/; HttpOnly; SameSite=Strict; Max-Age="+str(age)+("; Secure" if self.origin.startswith("https:") else "")

    def unlock_owner(self,password,ip):
        if not isinstance(password,str) or len(password)>256:
            event("auth_stage",stage="owner_password",outcome="invalid_format");raise PermissionError()
        try:token,_=self.login(password,ip)
        except PermissionError:
            event("auth_stage",stage="owner_password",outcome="denied");raise
        except Rejected:
            event("auth_stage",stage="owner_password",outcome="rate_limited");raise
        event("auth_stage",stage="owner_password",outcome="accepted")
        self.revoke_private(token)
        return self.owner_cookie()

    def revoke_private(self,token):
        with self.auth_lock:self.sessions.pop(token,None)

    def throttle(self, kind):
        # Global per-service limits cannot be bypassed using spoofed forwarding
        # headers, new browser cookies or a newly reset Gateway login bridge.
        limit,window={"start":(12,60),"broker_login":(12,300),"captcha":(30,60)}[kind]
        with self.auth_lock:
            now=time.monotonic()
            attempts=self.public_attempts[kind]
            while attempts and now-attempts[0]>=window:attempts.popleft()
            if len(attempts)>=limit:
                error=Rejected("请求过多，请稍后重试")
                error.code="rate_limited"
                event("auth_stage",stage=kind,outcome="rate_limited")
                raise error
            attempts.append(now)

    def login(self, password, ip):
        with self.auth_lock:
            now = time.time()
            self.attempts = {k: [t for t in v if now - t < 300] for k, v in self.attempts.items() if any(now-t < 300 for t in v)}
            while len(self.attempts) > 256:
                self.attempts.pop(next(iter(self.attempts)))
            attempts = self.attempts.setdefault(ip, [])
            if len(attempts) >= 10:
                raise Rejected("尝试过多，请五分钟后再试")
            attempts.append(now)
        # PBKDF2 outside the lock so login attempts cannot serialize
        # every session check behind the hash.
        actual = hashlib.pbkdf2_hmac("sha256", str(password).encode(), self.salt, 200000)
        if not hmac.compare_digest(actual, self.password):
            raise PermissionError()
        with self.auth_lock:
            self.attempts.pop(ip, None)
            return self.new_session(now)

    def new_session(self, now=None):
        # Called under auth_lock by password or the explicitly trusted loopback proxy path.
        now = time.time() if now is None else now
        self.sessions = {k: v for k, v in self.sessions.items() if v["expiry"] > now}
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.sessions[token] = {"expiry": now + 3600 * 12, "csrf": csrf}
        return token, csrf

    def session(self, token):
        with self.auth_lock:
            result = self.sessions.get(token)
            if not result or result["expiry"] < time.time():
                raise PermissionError()
            return result

    @contextmanager
    def access(self, token):
        if self.tenant_pool is None:
            yield self.session(token),self,None
        else:
            with self.tenant_pool.access(token) as lease:
                yield {"csrf":lease.csrf},lease.target,lease

    def revoke(self,token):
        if self.tenant_pool is not None:
            self.tenant_pool.logout(token)
        else:
            with self.auth_lock:self.sessions.pop(token,None)

    def history_account(self):
        identity=getattr(self.engine.broker,"history_identity",None)
        return identity() if identity else None

    def manual_service(self):
        if self.manual_factory is None:
            raise Rejected("Manual trading is unavailable")
        broker=self.engine.broker
        identity=getattr(broker,"history_identity",lambda:None)()
        if not valid_account_id(identity) or identity!=getattr(broker,"account",None):
            raise Rejected("Verify the IBKR account before trading")
        with self._manual_lock:
            if self.manual_trade is None or self.manual_account!=identity:
                self.manual_trade=self.manual_factory(broker,identity)
                self.manual_account=identity
            return self.manual_trade

    def monitor_manual_background(self):
        """Resident worker callback; no login, order writes or automatic replay."""
        if self.manual_factory is None:return
        if not self.history_account():
            if self.manual_trade is not None:self.manual_trade.note_monitor_unavailable()
            return
        try:self.manual_service().background_monitor()
        except Exception:event("manual_order_monitor",stage="resident",outcome="unavailable")

    def strategy_scope(self, target):
        if target.strategy_store is None:
            raise Rejected("策略服务尚未配置")
        broker=target.engine.broker
        account=getattr(broker,"account",None)
        if not valid_account_id(account):
            raise Rejected("策略需要先登录 IBKR 账户")
        if getattr(broker,"paper",None) is not paper_account_id(account):
            raise Rejected("策略账户模式无法核实")
        if hasattr(broker,"verified_session") and not (
                broker.verified_session and broker.submitted
                and not broker.reauth_required and broker.lost_since is None):
            raise Rejected("IBKR 会话尚未核实，策略功能暂不可用")
        return account

    def strategy_mode(self, target):
        return "PAPER" if paper_account_id(self.strategy_scope(target)) else "LIVE"

    def ensure_strategy_runner(self):
        """Start the scheduler only for a verified, opted-in account.

        Execution is default-off: without the private per-mode opt-in no
        runner exists and ENABLE/RESUME/halt-clear are rejected.
        """
        if self.strategy_store is None:
            return None
        broker=self.engine.broker
        account=getattr(broker,"account",None)
        if not valid_account_id(account):
            return None
        mode="PAPER" if paper_account_id(account) else "LIVE"
        with self._strategy_runner_lock:
            runner=self.strategy_runner
            if runner is not None and runner.scope==account and runner.mode==mode:
                enabled=getattr(broker,"execution_enabled",None)
                if not hasattr(broker,"verified_session") and not callable(enabled):
                    return runner
                verified=not hasattr(broker,"verified_session") or (
                    broker.verified_session and broker.submitted
                    and not broker.reauth_required and broker.lost_since is None)
                if verified and callable(enabled) and enabled(mode) is True:
                    return runner
                try:runner.stop()
                except Exception:pass
                self.strategy_runner=None
                return None
            if runner is not None:
                try:runner.stop()
                except Exception:pass
                self.strategy_runner=None
            enabled=getattr(broker,"execution_enabled",None)
            if not callable(enabled) or enabled(mode) is not True:
                return None
            runner=StrategyRunner(self.strategy_store,broker,account,mode=mode)
            runner.start()
            self.strategy_runner=runner
            event("strategy_runner",outcome="started",mode=mode)
            return runner

    def stop_strategy_runner(self):
        with self._strategy_runner_lock:
            runner,self.strategy_runner=self.strategy_runner,None
        if runner is not None:
            try:runner.stop()
            except Exception:pass

    def strategy_performance_snapshot(self, target, scope, strategy_id):
        if target.strategy_runner is None:
            return self._strategy_performance_snapshot(target,scope,strategy_id)
        with target.strategy_runner.serialized():
            return self._strategy_performance_snapshot(target,scope,strategy_id)

    def _strategy_performance_snapshot(self, target, scope, strategy_id):
        store = target.strategy_store
        broker = target.engine.broker if target.strategy_runner is not None else None
        current, position = record_valuation(store, scope, strategy_id, broker, time.time)
        return {
            "current": current,
            "history": store.performance_history(scope, strategy_id),
            "position": position,
            "verified_mark": current["mark_price"] is not None,
        }

    def history(self):
        account=self.history_account()
        if self.history_store is not None:
            result=self.history_store.read(account) if account else load(None)
            if account:
                result["ranking_estimates"]=self.history_store.live_pnl.pending(account,result.get("ranking_days",[]))
                try:
                    trade_data=self.history_store.trades.read(account,result.get("account_opened"))
                    result["trade_history"]={**trade_data,"rows":[{k:v for k,v in row.items() if k!="execution_fingerprint"} for row in trade_data["rows"]]}
                except (Rejected,OSError,ValueError):
                    from .trade_history import EMPTY
                    result["trade_history"]={**EMPTY,"status":"partial"}
        else:
            result=load(self.history_path)
        if self.benchmark_cache is not None:
            series,status=self.benchmark_cache.read()
            result["benchmarks"]=series
            result["benchmark_status"]=status
        result["sync_enabled"]=self.flex_sync is not None and account is not None
        if self.flex_sync is not None:
            result["flex_sync"]=self.flex_sync.status(account)
        result["mode"]=("PAPER" if paper_account_id(account) else "LIVE") if account else None
        result["paper"]=bool(account and paper_account_id(account))
        # Archive replay may take time. Never send records from a previously
        # verified lease after the broker switches identity or disconnects.
        if self.history_account()!=account:raise Rejected("历史账户身份发生变化")
        return result

    def recent_trade_history(self):
        account=self.history_account()
        broker=self.engine.broker
        read=getattr(broker,"recent_trade_history",None)
        if not account or not callable(read):raise Rejected("最近成交需要已核实的 IBKR Gateway 会话")
        result=read()
        from .recent_trades import without_archive_duplicates
        archive={}
        if self.history_store is not None:
            saved=self.history_store.read(account)
            archive=self.history_store.trades.read(account,saved.get("account_opened"))
        result=without_archive_duplicates(result,archive)
        if self.history_account()!=account:raise Rejected("成交账户身份发生变化")
        return {**result,"paper":paper_account_id(account)}

    def configure_flex(self,body):
        account=self.history_account()
        if not account or self.flex_sync is None:raise Rejected("请先连接 IBKR 账户")
        if body.get("disable") is True:self.flex_sync.disable(account)
        elif body.get("retry") is True:self.flex_sync.retry(account)
        else:self.flex_sync.configure(account,body.get("token"),body.get("query"))
        return self.flex_sync.status(account)

    def observe_pnl(self,account,source):
        if not self.history_store or not account:return
        try:self.history_store.live_pnl.record(account,source)
        except (OSError,ValueError,Rejected,AttributeError,TypeError):
            event("flex_sync",outcome="live_pnl_cache_write_failed")

    def portfolio(self, *, owner_default=False):
        source = self.engine.broker.snapshot()
        # Resident background reads use the same observer directly. On the
        # older private runtime, capture here after the identity is verified.
        if getattr(self.engine.broker,"snapshot_observer",None) is None:
            self.observe_pnl(self.history_account(),source)
        allowed = {"authenticated", "timestamp", "cash", "holdings", "nav_nzd", "leverage",
                   "source", "quote_status", "quotes_partial", "cash_total_nzd", "nav_timestamp", "estimated_nav_nzd", "market_session", "positions_value_nzd", "live_mark_count", "delayed_mark_count", "last_mark_count", "market_data_down", "quote_timestamp", "mark_timestamp", "pnl_mark_count", "daily_pnl_nzd", "daily_pnl_timestamp"}
        status=getattr(self.engine.broker,"manual_api_state",None)
        manual_state=status() if callable(status) else "read_only"
        if manual_state not in {"enabled","read_only","unverified"}:
            manual_state="unverified"
        result={**{k: v for k, v in source.items() if k in allowed},
                "paper": self.engine.broker.paper, "read_only": True,
                "manual_api_state":manual_state}
        # This is a hint only. The subsequent owner-device and CSRF-checked
        # POST revalidates the same account and generation before any repair.
        pending=getattr(self.engine.broker,"default_live_recovery_pending",None)
        if self.manual_factory is not None and callable(pending) and pending(owner_default=owner_default) is True:
            result["default_live_recovery_pending"]=True
        return result


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        ROUTES = {'/api/owner/unlock':'owner_unlock','/api/start':'tenant_start','/api/login':'website_login','/api/session':'website_session','/api/gateway-login':'broker_login','/api/gateway-login/reset':'broker_reauth','/api/gateway-login/status':'broker_status','/api/gateway-login/ready':'broker_ready','/api/dashboard':'dashboard','/api/diagnostics':'diagnostics','/api/events':'events','/api/logout':'logout','/api/disconnect':'broker_disconnect','/api/history':'history','/api/history/sync':'history_sync','/api/manual-order/enable':'manual_enable','/api/manual-order/contract':'manual_contract','/api/manual-order/preview':'manual_preview','/api/manual-order/submit':'manual_submit','/api/manual-order/amend-preview':'manual_amend_preview','/api/manual-order/amend':'manual_amend','/api/manual-order/orders':'manual_orders','/api/manual-order/cancel':'manual_cancel'}

        def setup(self):
            # Bound idle/partial request reads; broker operations have their
            # own independent timeouts.
            self.request.settimeout(15)
            super().setup()

        def handle_one_request(self):
            # Initialise once at the HTTP dispatch boundary, including
            # subclass routes and each request on an HTTP/1.1 connection.
            self.active_lease=None
            self.started = time.monotonic()
            self.request_id = secrets.token_hex(8)
            with request_context(self.request_id):
                return super().handle_one_request()

        def trace(self, status, code=None):
            path = urlsplit(self.path).path
            route = self.ROUTES.get(path, 'unknown_api' if path.startswith('/api/') else None)
            if path.startswith('/api/strategies'):
                route = 'strategies'
            if route and route != 'events':
                if self.active_lease is not None:
                    self.active_lease.logs.append({"event":"http_response","route":route,"status":status,"request_id":self.request_id,"code":code or "ok"})
                event('http_response', route=route, method=self.command, status=status, request_id=self.request_id,
                      duration_ms=int((time.monotonic()-self.started)*1000), code=code or 'ok')

        def failure(self, status, code, message):
            return self.output(status, {'error':message,'code':code,'request_id':self.request_id})
        # Access logs must never become an account or order audit log.
        def log_message(self, format, *args):
            pass

        def output(self, status, body, content_type="application/json", cookie=None, gateway=False):
            if content_type == 'application/json' and isinstance(body,dict) and status >= 400:
                body = {**body, 'request_id':self.request_id, 'code':body.get('code','request_failed')}
            self.trace(status, body.get('code') if isinstance(body,dict) else None)
            raw = json.dumps(body, ensure_ascii=False).encode() if content_type == "application/json" else body
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            revision = site_revision()
            if revision:
                self.send_header("X-Rad-Release", revision)
            self.send_header('X-Request-ID',self.request_id)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            images = "'self' data: blob:" if gateway else "'self'"
            connections = "'self' " + app.origin.replace('https:', 'wss:', 1).replace('http:', 'ws:', 1) if gateway else "'self'"
            ancestors = "'self'" if gateway else "'none'"
            captcha_src=" "+CAPTCHA_ORIGIN if app.captcha and not gateway else ""
            self.send_header("Content-Security-Policy", f"default-src 'self'; script-src 'self'{captcha_src}; frame-src 'self'{captcha_src}; style-src 'self'; img-src {images}; connect-src {connections}{captcha_src}; object-src 'none'; frame-ancestors {ancestors}; base-uri 'none'; form-action 'self'")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
            if not gateway:self.send_header("X-Frame-Options","DENY")
            if app.origin.startswith("https:"):
                self.send_header("Strict-Transport-Security","max-age=31536000")
            self.send_header("Cross-Origin-Resource-Policy","same-origin")
            if cookie:
                for item in ([cookie] if isinstance(cookie,str) else cookie):
                    self.send_header("Set-Cookie",item)
            self.end_headers()
            try:self.wfile.write(raw)
            except (BrokenPipeError,ConnectionResetError):
                event('http_exception',route=self.ROUTES.get(urlsplit(self.path).path,'other'),request_id=self.request_id,error_type='client_disconnected')

        def device_token(self):
            try:
                cookie=SimpleCookie();cookie.load(self.headers.get("Cookie",""))
                return cookie["rad_device"].value if "rad_device" in cookie else ""
            except CookieError:return ""

        def trusted_device_cookie(self,lease):
            # Migrate only a previously verified resident lease, never an
            # anonymous reservation. New leases must pass the device gate.
            if app.owner_key and lease is not None and isinstance(app.tenant_pool,ResidentPool) and not app.owner_device(self.device_token()):
                bound=lease.target.engine.broker
                if bound.account and bound.submitted and bound.verified_session:
                    return app.owner_cookie()
            return None

        def token(self):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
                return cookie["rad_session"].value if "rad_session" in cookie else ""
            except CookieError:
                raise PermissionError() from None

        def body(self, limit=8192):
            lengths=self.headers.get_all("Content-Length",[])
            if self.headers.get_all("Transfer-Encoding",[]) or len(lengths)!=1 or not re.fullmatch(r"[0-9]{1,8}",lengths[0]):
                raise Rejected("请求长度格式无效")
            size=int(lengths[0])
            if not 0 < size <= limit or self.headers.get_all("Content-Type",[])==[] or len(self.headers.get_all("Content-Type",[]))!=1 or self.headers.get_content_type() != "application/json":
                raise Rejected("请求格式无效")
            def unique(pairs):
                obj={}
                for key,value in pairs:
                    if key in obj:raise Rejected("JSON 字段重复")
                    obj[key]=value
                return obj
            raw=self.rfile.read(size)
            if len(raw)!=size:raise Rejected("请求不完整")
            value = json.loads(raw,object_pairs_hook=unique)
            if not isinstance(value, dict):
                raise Rejected("请求必须为对象")
            return value

        def do_GET(self):
            try:
                if self.path.startswith(("http://","https://")):
                    return self.output(403,{"error":"请求来源无效"})
                # Browser cross-origin API requests are never legitimate.
                # Non-browser local diagnostics may omit Fetch Metadata.
                if self.path.startswith("/api/") and (self.headers.get("Sec-Fetch-Site") in {"cross-site","same-site"} or self.headers.get("Origin") not in (None,app.origin)):
                    return self.output(403,{"error":"请求来源无效"})
                if self.path in STATIC:
                    name = STATIC[self.path]
                    mime = {".js": "text/javascript", ".webmanifest": "application/manifest+json"}.get(Path(name).suffix,
                                                                                      mimetypes.guess_type(name)[0])
                    return self.output(200, (SITE / name).read_bytes(), mime)
                if self.path == "/health":
                    return self.output(200, {"service": "rad-trader", "version": 2, "read_only": True,
                                             "live_static": SITE == PRODUCTION_SITE,"login_mode":"broker" if app.tenant_pool is not None else "private","owner_gate":bool(app.owner_key),"captcha_sitekey":app.captcha.sitekey if app.captcha else None,"device_authorized":app.owner_device(self.device_token()),"resident_gateway":isinstance(app.tenant_pool,ResidentPool),"strategies_available":app.strategy_store is not None,"manual_trading_available":app.manual_factory is not None,"gateway_ready":not isinstance(app.tenant_pool,ResidentPool) or app.tenant_pool.warmed is not None or bool(app.tenant_pool.leases)})
                if self.path == "/api/session" and app.tenant_pool is None and app.tailnet_user is not None:
                    # Tailscale Serve strips incoming identity headers and injects the
                    # authenticated user. Bind only to loopback; never use this behind Funnel.
                    if (self.client_address[0] != "127.0.0.1" or
                            self.headers.get_all("Tailscale-User-Login", []) != [app.tailnet_user]):
                        raise PermissionError()
                    try:
                        session = app.session(self.token())
                    except PermissionError:
                        with app.auth_lock:
                            token, csrf = app.new_session()
                        return self.output(200, {"csrf": csrf}, cookie=f"rad_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=43200; Secure")
                    return self.output(200, {"csrf": session["csrf"]})
                with app.access(self.token()) as (session,target,lease):
                    self.active_lease=lease
                    path = urlsplit(self.path).path
                    if lease is not None and (path.startswith('/gateway/') or path=='/api/proxy-auth'):
                        return self.output(403, {'error':'共享 Gateway 桌面已禁用'})
                    if path in GATEWAY_STATIC:
                        if self.headers.get("Origin") not in (None, app.origin):
                            return self.output(403, {"error": "请求来源无效"})
                        name = GATEWAY_STATIC[path]
                        mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}[Path(name).suffix]
                        return self.output(200, (SITE / name).read_bytes(), mime, gateway=True)
                    if self.path == "/api/session":
                        cookie=None
                        if isinstance(app.tenant_pool,ResidentPool):
                            secure="; Secure" if app.origin.startswith("https:") else ""
                            cookie=f"rad_session={self.token()}; Path=/; HttpOnly; SameSite=Strict; Max-Age={ResidentPool.cookie_age}{secure}"
                        device=self.trusted_device_cookie(lease)
                        result={"csrf":session["csrf"]}
                        if isinstance(app.tenant_pool,ResidentPool) and lease is not None:
                            result.update(lease.target.engine.broker.login_info())
                        return self.output(200,result,cookie=[x for x in (cookie,device) if x])
                    if self.path == "/api/gateway-login/ready":
                        if not isinstance(app.tenant_pool,ResidentPool) or not app.owner_key or lease is None:
                            return self.output(405,{"error":"仅限常驻账户验证"})
                        data=lease.target.engine.broker.verify_login()
                        # A verified login must be durable before a successful
                        # response can acknowledge it to the phone. Persisting
                        # only on context exit races a service restart.
                        app.tenant_pool.persist(app.tenant_pool.key(self.token()),lease)
                        return self.output(200,data,cookie=self.trusted_device_cookie(lease))
                    if self.path == "/api/gateway-login/status":
                        return self.output(200, target.gateway_login.status() if target.gateway_login else login_response("unavailable"))
                    # The forward-auth rewrite preserves the Gateway URL query.
                    # Query parameters configure noVNC; authentication uses the session.
                    if urlsplit(self.path).path == "/api/proxy-auth":
                        if self.headers.get("Origin") not in (None, app.origin):
                            return self.output(403, {"error": "请求来源无效"})
                        return self.output(200, {"authenticated": True})
                    if self.path == "/api/events":
                        return self.output(200, {"events":list(lease.logs) if lease is not None else recent()})
                    if self.path == "/api/dashboard":
                        owner_default=(lease is not None and isinstance(app.tenant_pool,ResidentPool)
                                       and app.owner_device(self.device_token()))
                        data=target.portfolio(owner_default=owner_default)
                        if isinstance(app.tenant_pool,ResidentPool) and lease is not None:
                            app.tenant_pool.persist(app.tenant_pool.key(self.token()),lease)
                        return self.output(200,data,cookie=self.trusted_device_cookie(lease))
                    if self.path == "/api/diagnostics":
                        with target.engine.lock:
                            return self.output(200, target.engine.broker.diagnostics() if lease is not None else diagnose_runtime(target.engine.broker))
                    if self.path == "/api/history":
                        return self.output(200, target.history())
                    if self.path == "/api/trade-history/recent":
                        return self.output(200,target.recent_trade_history())
                    if path == "/api/manual-order/orders":
                        service=target.manual_service()
                        result=service.monitor()
                        from .tws import order_session_window
                        stamp=result["monitor"].get("checked_at")
                        fields=("id","symbol","side","quantity","filled","filled_verified","price","type","currency","status","observed","session","tif","cancel_pending","amend_pending","editable","replaceable","replacement_for","replacement_status","submitted_at","submitted_time_source")
                        return self.output(200,{"orders":[{**{k:r[k] for k in fields if k in r}, **order_session_window(r,stamp if stamp is not None else time.time()),
                                                       "cancellable":bool(r.get("active") and str(r.get("id","")).isdigit() and int(r["id"])>0 and not r.get("cancel_pending") and not r.get("amend_pending") and r.get("observed") is not False and re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(r.get("ref",""))))}
                                                      for r in result["orders"]],
                                                "monitor":result["monitor"],"paper":result["paper"]})
                    if path == "/api/strategies":
                        scope=target.strategy_scope(target)
                        target.ensure_strategy_runner()
                        rows=target.strategy_store.list(scope)
                        expanded=[]
                        for item in rows:
                            financial=target.strategy_store.financial_state(scope,item["id"])
                            expanded.append({
                                **item,
                                "net_allocated_capital":str(net_allocated_capital(
                                    financial["capital_events"])),
                                "cash_balance":financial["cash_balance"],
                                "position":financial["position"],
                            })
                        rows=expanded
                        return self.output(200,{"strategies":rows,"limit":10,"count":len(rows),
                                                "control":target.strategy_store.control_state(scope),
                                                "mode":target.strategy_mode(target),
                                                "execution_enabled":target.strategy_runner is not None,
                                                "execution_recovering":bool(target.strategy_runner and getattr(target.strategy_runner,"recovery_pending",False))})
                    if path == "/api/strategy-control":
                        scope=target.strategy_scope(target)
                        target.ensure_strategy_runner()
                        return self.output(200,{"control":target.strategy_store.control_state(scope),
                                                "mode":target.strategy_mode(target),
                                                "execution_enabled":target.strategy_runner is not None,
                                                "execution_recovering":bool(target.strategy_runner and getattr(target.strategy_runner,"recovery_pending",False))})
                    history_match=re.fullmatch(
                        r"/api/strategies/([A-Za-z0-9_-]+)/(orders|fills|audit|performance|export[.]csv)",path
                    )
                    if history_match:
                        scope=target.strategy_scope(target)
                        strategy_id,kind=history_match.groups()
                        if kind=="performance":
                            return self.output(
                                200,target.strategy_performance_snapshot(target,scope,strategy_id))
                        if kind=="export.csv":
                            output=io.StringIO(newline="")
                            writer=csv.writer(output)
                            writer.writerow(["record_type","date","action","symbol","side","quantity",
                                             "price","commission","currency","status","order_ref"])
                            for order in target.strategy_store.order_history(scope,strategy_id):
                                writer.writerow(["ORDER",order["trading_date"],order["action"],order["symbol"],
                                                 order["side"],order["quantity"],order["average_fill_price"] or "",
                                                 "",order["currency"],order["status"],order["order_ref"]])
                            for fill in target.strategy_store.fill_history(scope,strategy_id):
                                writer.writerow(["FILL",datetime.fromtimestamp(
                                    float(fill["executed_at"]),NY).isoformat(),fill["action"],fill["symbol"],
                                    fill["side"],fill["quantity"],fill["price"],fill["commission"],
                                    fill["currency"],"FILLED",fill["order_ref"]])
                            return self.output(200,output.getvalue().encode("utf-8"),"text/csv")
                        if kind=="orders":
                            rows=target.strategy_store.order_history(scope,strategy_id)
                        elif kind=="fills":
                            rows=target.strategy_store.fill_history(scope,strategy_id)
                        else:
                            rows=target.strategy_store.audit_history(scope,strategy_id)
                        return self.output(200,{"history":rows})
                    lifecycle_match=re.fullmatch(r"/api/strategies/([A-Za-z0-9_-]+)/lifecycle",path)
                    if lifecycle_match:
                        scope=target.strategy_scope(target)
                        return self.output(200,{"history":target.strategy_store.audit_history(
                            scope,lifecycle_match[1])})
                    capital_match=re.fullmatch(r"/api/strategies/([A-Za-z0-9_-]+)/capital-events",path)
                    if capital_match:
                        scope=target.strategy_scope(target)
                        return self.output(200,{"events":target.strategy_store.capital_events(scope,capital_match[1])})
                    match=re.fullmatch(r"/api/strategies/([A-Za-z0-9_-]+)",path)
                    if match:
                        scope=target.strategy_scope(target)
                        rows=target.strategy_store.list(scope,include_archived=True)
                        row=next((item for item in rows if item["id"]==match[1]),None)
                        if row is None:return self.output(404,{"error":"找不到策略"})
                        return self.output(200,row)
                    self.output(404, {"error": "找不到页面"})
            except PermissionError:
                self.failure(401, "website_auth_required", "请先登录 Rad Trader")
            except Rejected as error:
                code=getattr(error,"code","broker_rejected")
                self.failure(409,code,str(error))
            except Exception as error:
                event("http_exception",route=self.ROUTES.get(urlsplit(self.path).path,"other"),request_id=self.request_id,error_type=type(error).__name__)
                self.failure(503,"internal_read_error","读取失败，请提供错误编号；未使用示例数据")

        def do_POST(self):
            try:
                if self.headers.get_all("Origin",[]) != [app.origin] or self.headers.get("Sec-Fetch-Site") in {"cross-site","same-site"}:
                    return self.output(403, {"error": "请求来源无效"})
                body = self.body()
                if self.path == "/api/owner/unlock":
                    if not app.owner_key or set(body)!=( {"password","captcha"} if app.captcha else {"password"} ):return self.output(405,{"error":"设备授权不可用"})
                    if app.captcha:
                        app.throttle("captcha");app.captcha.require(body.get("captcha"))
                    cookie=app.unlock_owner(body["password"],self.client_address[0])
                    return self.output(200,{"trusted":True},cookie=cookie)
                if self.path in ("/api/login","/api/start"):
                    if self.path == "/api/start":
                        if app.tenant_pool is None or (body and (set(body)!=( {"password","captcha"} if app.captcha else {"password"} ) or not app.owner_key or not isinstance(app.tenant_pool,ResidentPool))):
                            return self.output(405,{"error":"独立登录模式尚未启用"})
                        # A browser with an existing lease must not allocate another.
                        try:
                            with app.access(self.token()):
                                return self.output(409,{"error":"请先退出已有的 IBKR 会话"})
                        except PermissionError:pass
                        fresh=False
                        if body:
                            # Fresh proof is required to claim a locked authenticated runtime.
                            # A persistent device cookie alone is deliberately insufficient.
                            if app.captcha:
                                app.throttle("captcha");app.captcha.require(body.get("captcha"))
                            app.unlock_owner(body["password"],self.client_address[0]);fresh=True
                        if app.owner_key and not fresh and not app.owner_device(self.device_token()):
                            event("auth_stage",stage="device_gate",outcome="denied")
                            return self.failure(403,"owner_required","请先授权此设备；未授权访客无法占用 Gateway")
                        app.throttle("start")
                        started=time.monotonic()
                        try:token,csrf=app.tenant_pool.start(reauthenticated=fresh) if isinstance(app.tenant_pool,ResidentPool) else app.tenant_pool.start()
                        except Rejected as error:
                            event("auth_stage",stage="lease_start",outcome="denied",code=getattr(error,"code","broker_rejected"),duration_ms=int((time.monotonic()-started)*1000));raise
                        event("auth_stage",stage="lease_start",outcome="accepted",duration_ms=int((time.monotonic()-started)*1000))
                    else:
                        if app.tenant_pool is not None:return self.output(405,{"error":"请直接登录 IBKR"})
                        token, csrf = app.login(body.get("password", ""), self.client_address[0])
                    secure = "; Secure" if app.origin.startswith("https:") else ""
                    age=ResidentPool.cookie_age if isinstance(app.tenant_pool,ResidentPool) else 43200
                    cookie=f"rad_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}"
                    result={"csrf":csrf}
                    if self.path=="/api/start" and isinstance(app.tenant_pool,ResidentPool):
                        with app.tenant_pool.access(token) as lease:
                            result.update(lease.target.engine.broker.login_info())
                    return self.output(200,result,cookie=[cookie,app.owner_cookie()] if self.path=="/api/start" and body else cookie)
                with app.access(self.token()) as (session,target,lease):
                    self.active_lease=lease
                    csrf_headers=self.headers.get_all("X-CSRF-Token",[])
                    if len(csrf_headers)!=1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}",csrf_headers[0]) or not hmac.compare_digest(csrf_headers[0], session["csrf"]):
                        return self.output(403, {"error": "请刷新后重试"})
                    if self.path in ("/api/logout","/api/disconnect"):
                        if body:return self.output(400,{"error":"请求格式无效"})
                        device=self.trusted_device_cookie(lease)
                        kept=False
                        if self.path=="/api/logout" and app.owner_key and isinstance(app.tenant_pool,ResidentPool):
                            kept=app.tenant_pool.lock_session(self.token())
                        else:app.revoke(self.token())
                        event("auth_stage",stage="website_logout",outcome="parked" if kept else "released")
                        secure="; Secure" if app.origin.startswith("https:") else ""
                        return self.output(200, {"broker_retained":kept}, cookie=[x for x in ("rad_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"+secure,device) if x])
                    if self.path == "/api/history/sync":
                        return self.output(200,target.configure_flex(body))
                    if self.path == "/api/gateway-login/reset":
                        if lease is None or not isinstance(app.tenant_pool,ResidentPool) or body:
                            return self.output(405,{"error":"仅允许原会话所有者重置失效的 Gateway"})
                        return self.output(200,target.gateway_login.reset_login(lease.slot.prepare))
                    if self.path == "/api/gateway-login":
                        if target.gateway_login is None:
                            return self.output(503, login_response("unavailable"))
                        app.throttle("broker_login")
                        if body.get("recover") is True:
                            if lease is None or not isinstance(app.tenant_pool,ResidentPool):
                                return self.output(405,{"error":"仅允许原会话所有者重新登录"})
                            body.pop("recover")
                            return self.output(202,target.gateway_login.recover_and_login(lease.slot.prepare,body))
                        return self.output(202, target.gateway_login.login(body))
                    if self.path == "/api/manual-order/enable":
                        # Explicit owner Live authorization, including its bounded
                        # same-account SDK recovery. Trusted device, resident
                        # lease, same-origin and CSRF gates remain mandatory.
                        if (lease is None or not isinstance(app.tenant_pool,ResidentPool)
                                or not app.owner_key or not app.owner_device(self.device_token())
                                or target.manual_factory is None):
                            return self.output(403,{"error":"Verified owner device required"})
                        if body=={"confirmation":"ENABLE LIVE MANUAL API","default":True} and body.get("default") is True:
                            if lease.csrf!=session["csrf"]:
                                return self.output(403,{"error":"Owner lease changed"})
                            return self.output(200,target.engine.broker.enable_default_live_manual_api(body["confirmation"],owner_default=True))
                        if body!={"confirmation":"ENABLE LIVE MANUAL API"}:
                            return self.output(400,{"error":"Explicit Live trading confirmation required"})
                        return self.output(200,target.engine.broker.enable_attended_live_manual_api(body["confirmation"]))
                    if self.path == "/api/manual-order/contract":
                        if set(body)!={"symbol"}:return self.output(400,{"error":"Invalid ticker request"})
                        service=target.manual_service()
                        with service.lock:
                            result=service.broker.manual_contract(body["symbol"])
                        return self.output(200,result)
                    if self.path == "/api/manual-order/preview":
                        return self.output(200,target.manual_service().preview(body))
                    if self.path == "/api/manual-order/amend-preview":
                        return self.output(200,target.manual_service().preview_amend(body))
                    if self.path == "/api/manual-order/amend":
                        if set(body)!={"token","confirmation"}:return self.output(400,{"error":"Invalid edit confirmation"})
                        return self.output(200,target.manual_service().amend(body["token"],body["confirmation"]))
                    if self.path == "/api/manual-order/cancel":
                        if set(body)=={"order_id","confirmation","session_change"} and isinstance(body["session_change"],str):
                            return self.output(200,target.manual_service().cancel(body["order_id"],body["confirmation"],session_change=body["session_change"]))
                        if set(body)=={"order_id","confirmation","replacement_token"} and isinstance(body["replacement_token"],str):
                            return self.output(200,target.manual_service().cancel(body["order_id"],body["confirmation"],body["replacement_token"]))
                        if set(body)!={"order_id","confirmation"}:return self.output(400,{"error":"Invalid cancellation"})
                        return self.output(200,target.manual_service().cancel(body["order_id"],body["confirmation"]))
                    if self.path == "/api/manual-order/submit":
                        if set(body)!={"token","confirmation"}:return self.output(400,{"error":"Invalid confirmation"})
                        return self.output(200,target.manual_service().submit(body["token"],body["confirmation"]))
                    if self.path == "/api/strategies":
                        scope=target.strategy_scope(target)
                        return self.output(201,target.strategy_store.create(
                            scope,body,mode=target.strategy_mode(target)))
                    if self.path == "/api/strategy-control":
                        if set(body)-{"halted","confirmation"} or type(body.get("halted")) is not bool:
                            return self.output(400,{"error":"请求格式无效"})
                        scope=target.strategy_scope(target)
                        mode=target.strategy_mode(target)
                        halted=body["halted"]
                        runner=target.ensure_strategy_runner()
                        if runner is not None:
                            state=runner.set_global_halt(halted,body.get("confirmation"))
                        elif halted:
                            state=target.strategy_store.set_global_halt(
                                scope,True,body.get("confirmation"),mode=mode,reason="manual_stop")
                        else:
                            raise Rejected("策略执行尚未在私有配置中启用")
                        return self.output(200,{"control":state,"mode":mode})
                    capital_match=re.fullmatch(r"/api/strategies/([A-Za-z0-9_-]+)/capital-events",urlsplit(self.path).path)
                    if capital_match:
                        if set(body)-{"type","amount","peer_strategy_id"} or not {"type","amount"}<=set(body):
                            return self.output(400,{"error":"请求格式无效"})
                        scope=target.strategy_scope(target)
                        return self.output(201,target.strategy_store.record_capital_event(
                            scope,capital_match[1],body["type"],body["amount"],body.get("peer_strategy_id")))
                    strategy_match=re.fullmatch(r"/api/strategies/([A-Za-z0-9_-]+)(/archive)?",urlsplit(self.path).path)
                    if strategy_match:
                        if strategy_match[2]:
                            if body:return self.output(400,{"error":"请求格式无效"})
                            scope=target.strategy_scope(target)
                            return self.output(200,target.strategy_store.archive(scope,strategy_match[1]))
                        scope=target.strategy_scope(target)
                        return self.output(200,target.strategy_store.update(
                            scope,strategy_match[1],body,mode=target.strategy_mode(target)))
                    lifecycle_match=re.fullmatch(
                        r"/api/strategies/([A-Za-z0-9_-]+)/lifecycle",urlsplit(self.path).path
                    )
                    if lifecycle_match:
                        if set(body)!={"action"} or not isinstance(body["action"],str):
                            return self.output(400,{"error":"请求格式无效"})
                        scope=target.strategy_scope(target)
                        action=body["action"]
                        runner=target.ensure_strategy_runner()
                        if runner is not None:
                            result=runner.transition_strategy(lifecycle_match[1],action)
                        elif action not in {"ENABLE","RESUME","START"}:
                            result=target.strategy_store.transition_strategy(
                                scope,lifecycle_match[1],action)
                        else:
                            raise Rejected("策略执行尚未在私有配置中启用")
                        return self.output(200,result)
                    return self.output(405, {"error": "此版本仅供查看；券商写入接口已移除"})
            except PermissionError:
                self.failure(401,"website_auth_required","登录失败或会话已过期")
            except Rejected as error:
                self.failure(409,getattr(error,"code","broker_rejected"),str(error))
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                event("http_exception",route=self.ROUTES.get(urlsplit(self.path).path,"other"),request_id=self.request_id,error_type=type(error).__name__)
                self.failure(400,"invalid_json","请求格式无效")
            except Exception as error:
                event("http_exception",route=self.ROUTES.get(urlsplit(self.path).path,"other"),request_id=self.request_id,error_type=type(error).__name__)
                self.failure(503,"internal_request_error","请求未确认，请勿重复提交；请提供错误编号")
    return Handler


class BoundedHTTPServer(ThreadingHTTPServer):
    """Cap concurrent sockets before creating worker threads."""
    def __init__(self,address,handler_cls):
        self.slots=threading.BoundedSemaphore(32)
        super().__init__(address,handler_cls)
    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:super().process_request(request,client_address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self,request,client_address):
        try:super().process_request_thread(request,client_address)
        finally:self.slots.release()

def execution_flags(config):
    paper = config.get("strategy_execution_enabled", False)
    live = config.get("live_strategy_execution_enabled", False)
    if type(paper) is not bool or type(live) is not bool:
        raise Rejected("策略执行开关无效")
    return paper, live


def configured_broker(config):
    if config.get("live_enabled") is True:
        raise Rejected("旧版手动交易开关已停用")
    strategy_execution_enabled, live_execution_enabled = execution_flags(config)
    if config.get("broker_kind") == "tws":
        from .tws import TWSReader
        return TWSReader(config.get("account"), config.get("gateway_port", 4001),
                         paper_port=config.get("paper_gateway_port"),
                         paper_execution_enabled=strategy_execution_enabled,
                         live_execution_enabled=live_execution_enabled,
                         max_order_nzd=config.get("max_order_nzd", "10000"))
    if config.get("account") is None:
        if strategy_execution_enabled:
            raise Rejected("Paper 策略执行需要明确配置 Paper 账户")
        return UnconfiguredBroker()
    if live_execution_enabled:
        raise Rejected("实盘策略执行仅支持 Gateway 登录路径")
    if strategy_execution_enabled and not paper_account_id(config["account"]):
        raise Rejected("Web API 策略执行仅允许 Paper Trading 账户")

    class ReadTransport(Transport):
        def __call__(self, method, path, body=None):
            allowed = method == "GET" and body is None
            if strategy_execution_enabled and method == "POST" and body is not None:
                allowed = (
                    path == f"/iserver/account/{config['account']}/orders"
                    and isinstance(body, dict)
                    and set(body) == {"orders"}
                    and isinstance(body["orders"], list)
                    and len(body["orders"]) == 1
                    and self._strategy_order_ticket(body["orders"][0], config["account"])
                )
            if strategy_execution_enabled and method == "DELETE" and body is None:
                allowed = re.fullmatch(
                    rf"/iserver/account/{re.escape(config['account'])}/order/[0-9]{{1,20}}", path
                ) is not None
            if not allowed:
                raise Rejected("只读连接不允许券商写入")
            return super().__call__(method, path, body)

        @staticmethod
        def _strategy_order_ticket(ticket, account):
            expected = {
                "acctId", "conid", "secType", "orderType", "side", "tif", "quantity",
                "cOID", "outsideRTH", "listingExchange",
            }
            if not isinstance(ticket, dict) or set(ticket) != expected:
                return False
            valid_order = (
                (ticket.get("orderType"), ticket.get("side"), ticket.get("tif")) == ("MOC", "BUY", "DAY")
                or (ticket.get("orderType"), ticket.get("side"), ticket.get("tif")) == ("MKT", "SELL", "OPG")
            )
            return (
                ticket.get("acctId") == account
                and ticket.get("secType") == "STK"
                and valid_order
                and type(ticket.get("conid")) is int
                and ticket["conid"] > 0
                and type(ticket.get("quantity")) is int
                and 0 < ticket["quantity"] <= 1_000_000
                and re.fullmatch(r"rad-strat-[a-f0-9]{40}", ticket.get("cOID", "")) is not None
                and ticket.get("outsideRTH") is False
                and ticket.get("listingExchange") == "NASDAQ.NMS"
            )

    return Broker(ReadTransport(config["broker_url"], config.get("ca_file"), config.get("bearer_file")),
                  config["account"], config["contracts"], config["max_order_nzd"],
                  strategy_execution_enabled=strategy_execution_enabled)


def production_read_only_config(config):
    """Retire automatic trading irrespective of stale private opt-in flags.

    Do not delete the private strategy ledger, cancel orders, liquidate
    positions, or change authentication. The service can only read IBKR.
    The strategy implementation remains available solely to isolated tests.
    """
    return {**config, "strategy_execution_enabled": False, "live_strategy_execution_enabled": False}


def main():
    from types import SimpleNamespace
    config = production_read_only_config(json.loads(Path(os.environ["RAD_CONFIG"]).read_text()))
    broker=configured_broker(config)
    paper_execution_enabled, live_execution_enabled = execution_flags(config)
    manual_enabled = config.get("resident_gateway") is True and bool(config.get("tenant_slots"))
    reader = SimpleNamespace(broker=broker, lock=threading.RLock())
    private=Path(os.environ["RAD_CONFIG"]).parent
    from .manual_trade import ManualTrade, ManualJournal
    manual_services={}
    manual_lock=threading.Lock()
    def manual_factory(bound,identity):
        # One durable fence per verified account; the selected lease owner
        # must explicitly preview and confirm every single order.
        with manual_lock:
            existing=manual_services.get(identity)
            if existing is not None and existing.broker is bound:
                return existing
            scope=hashlib.sha256(identity.encode()).hexdigest()
            service=ManualTrade(bound, ManualJournal(private/"manual-orders"/(scope+".json")))
            manual_services[identity]=service
            return service
    manual_factory=manual_factory if manual_enabled else None
    history_store=PrivateHistory(private/"history")
    # Per-account Flex configurations in every runtime: live and paper each
    # keep their own token/query and history scope, never overwriting or
    # mixing each other. Legacy single-account config migrates once.
    from .tenant_flex import AccountFlex
    flex_sync=AccountFlex(private/"flex-accounts",history_store,legacy=private/"flex-sync.json")
    flex_sync.start()
    app = App(reader, os.environ["RAD_PASSWORD"], config["origin"], config.get("history_file"), config.get("tailnet_user"), GatewayLogin(),
              history_store=history_store, benchmark_cache=BenchmarkCache(fx_fetch=fetch_fx_rates),flex_sync=flex_sync,
              manual_factory=manual_factory)
    slots=config.get("tenant_slots")
    if slots is not None:
        # Explicitly provisioned, isolated local runtimes only. No default
        # shared Gateway or owner password fallback in broker-only mode.
        if not isinstance(slots,list) or not slots:raise Rejected("独立 Gateway 尚未配置")
        reset=ResetClient()
        benchmarks=app.benchmark_cache
        account_flex=flex_sync
        def make_target(bound):
            # The fresh official Flex category can only establish a margin
            # account for the exact current authenticated Live identity.
            bound.broker.margin_capability_provider=account_flex.margin_capability
            target=App(SimpleNamespace(broker=bound,lock=threading.RLock()),secrets.token_urlsafe(32),
                       config["origin"],gateway_login=bound,history_store=history_store,
                       benchmark_cache=benchmarks,flex_sync=account_flex,manual_factory=manual_factory)
            bound.snapshot_observer=target.observe_pnl
            return target
        ports=set();paths=set();prepared=[]
        for slot in slots:
            name,port,path=slot["name"],slot["port"],slot["bridge"]
            paper_port=slot.get("paper_port", 4002 if port==4001 else port+1 if type(port) is int else None)
            if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9]{1,16}",name):
                raise Rejected("独立 Gateway 名称无效")
            if (type(port) is not int or port not in range(4001,4200) or port in ports
                    or type(paper_port) is not int or paper_port not in range(4001,4200)
                    or paper_port in ports or paper_port==port):
                raise Rejected("独立 Gateway 端口冲突")
            if not isinstance(path,str) or not re.fullmatch(r"/run/rad-(?:gateway-login|tenant-[a-z0-9]{1,16})/control[.]sock",path) or path in paths:
                raise Rejected("独立 Gateway 控制路径冲突")
            ports.add(port);ports.add(paper_port);paths.add(path)
            prepared.append(provision_slot(
                name,port,path,reset,make_target,paper_port=paper_port,
                paper_execution_enabled=paper_execution_enabled,
                live_execution_enabled=live_execution_enabled,
                max_order_nzd=config.get("max_order_nzd","10000"),manual_enabled=manual_enabled))
        app.tenant_pool=ResidentPool(prepared,private/"resident-session.json") if config.get("resident_gateway") is True else TenantPool(prepared)
        if isinstance(app.tenant_pool,ResidentPool):
            # Private release validation uses only an already verified Live
            # resident. It never creates an owner session or a submit token.
            if manual_enabled and RELEASE_ROOT.parent==Path("/opt/rad-trader/releases"):
                from .live_dry_run import LiveDryRun
                app.tenant_pool.live_dry_run=LiveDryRun(
                    RELEASE_ROOT.name,private/"live-dry-run.json",time.time,
                    approval=private/"live-manual-api-approval.json")
            # Separate random signing key, not derived from user password.
            keypath=private/"owner-device.key"
            try:
                fd=os.open(keypath,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            except FileExistsError:pass
            else:
                with os.fdopen(fd,"wb") as out:out.write(secrets.token_bytes(32));out.flush();os.fsync(out.fileno())
            if keypath.is_symlink() or keypath.stat().st_mode&0o077:raise Rejected("设备密钥权限不安全")
            app.owner_key=keypath.read_bytes()
            if len(app.owner_key)!=32:raise Rejected("设备密钥无效")
        sitekey=os.environ.get("RAD_TURNSTILE_SITEKEY");secret=os.environ.get("RAD_TURNSTILE_SECRET")
        if sitekey or secret:
            if not app.owner_key:raise Rejected("Turnstile requires owner authentication")
            app.captcha=Turnstile(sitekey,secret,config["origin"])
        app.tenant_pool.start_reaper()
    app.benchmark_cache.read()  # asynchronous public-data warmup
    start_memory_monitor()
    BoundedHTTPServer(("127.0.0.1", config.get("port", 8787)), handler(app)).serve_forever()


if __name__ == "__main__":
    main()


