"""Attended native login, no credential storage or trading commands."""
import hashlib
import hmac
import re
import secrets
import socket
import struct
import threading
import time
from .risk import Rejected
from .eventlog import event

STATES = {"login_ready", "awaiting_confirmation", "login_rejected", "unsupported_layout",
          "window_starting", "rate_limited", "invalid_request",
          "paper_api_ready", "paper_api_pending", "paper_api_blocked",
          "live_api_ready", "live_api_pending", "live_api_blocked",
          "session_restart_ready", "session_restart_pending", "session_restart_blocked"}
MESSAGES = {
    "session_restart_ready": "Gateway 原生自动重启设置已重新打开核实。",
    "session_restart_pending": "正在核实 Gateway 原生自动重启。",
    "session_restart_blocked": "未能安全核实 Gateway 自动重启设置。",
    "live_api_ready": "实盘 API 原生配置已处理，正在核实订单读取权限。",
    "live_api_pending": "正在处理实盘 API 原生配置。",
    "live_api_blocked": "Gateway 实盘 API 原生设置无法安全核实。",
    "paper_api_ready": "模拟盘 API 原生配置已处理，正在核实券商订单权限。",
    "paper_api_pending": "正在处理模拟盘 API 原生配置。",
    "paper_api_blocked": "Gateway 原生设置未能安全核实；全局停止保持启用。",
    "login_ready": "填写 IBKR 账号密码后连接，随后在手机 App 批准验证。",
    "awaiting_confirmation": "正在等待 IBKR 确认连接。",
    "login_rejected": "IBKR 未接受本次登录，请检查账号密码后手动重试。",
    "unsupported_layout": "官方登录窗口暂无法完成本次填写，未提交登录。",
    "window_starting": "正在等待官方登录窗口就绪。",
    "rate_limited": "登录操作过于频繁，请稍后再试；没有自动重发。",
    "invalid_request": "登录请求格式无效。",
    "unavailable": "登录服务暂未就绪，请稍后检查。",
    "reauth_required": "IBKR 会话无法恢复，请重新登录。",
    "uncertain": "提交结果尚未确认，不会自动重发。请检查手机验证消息或账户连接。",
}


def response(state):
    return {"state": state, "message": MESSAGES[state], "can_submit": state in {"login_ready", "login_rejected"}}


def validate_login_body(body):
    if set(body) not in ({"attempt_id", "username", "password"},
                         {"attempt_id", "username", "password", "paper"}):
        raise Rejected("登录请求格式无效")
    paper = body.get("paper", False)
    if type(paper) is not bool:
        raise Rejected("登录模式无效")
    attempt = body["attempt_id"]
    if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f-]{36}", attempt):
        raise Rejected("登录请求标识无效")
    for name in ("username", "password"):
        value = body[name]
        if (not isinstance(value, str) or not 0 < len(value) <= 256
                or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise Rejected("请填写有效的 IBKR 账号和密码")
        try: value.encode("utf-8")
        except UnicodeError: raise Rejected("账号或密码字符无效") from None
    return attempt, paper

class GatewayLogin:
    def __init__(self, path="/run/rad-gateway-login/control.sock", clock=time.time):
        self.path, self.clock = path, clock
        self.lock = threading.Lock()
        self.results, self.attempts = {}, []
        self._bind_key = secrets.token_bytes(32)

    @staticmethod
    def read(channel, size):
        data = b""
        while len(data) < size:
            part = channel.recv(size-len(data))
            if not part: raise OSError("Incomplete login reply")
            data += part
        return data

    def exchange(self, *fields):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(5)
            channel.connect(self.path)
            for field in fields:
                raw = field.encode("utf-8")
                channel.sendall(struct.pack(">I", len(raw)) + raw)
            size = struct.unpack(">I", self.read(channel, 4))[0]
            if not 0 < size <= 64: raise ValueError("Invalid login reply")
            state = self.read(channel, size).decode("ascii")
            if state not in STATES: raise ValueError("Invalid login state")
            return response(state)

    def status(self):
        try:
            result=self.exchange("STATUS")
            event("bridge_status",state=result["state"])
            return result
        except (OSError,ValueError,UnicodeError) as exc:
            event("bridge_error",stage="status",error_type=type(exc).__name__)
            return response("unavailable")

    def configure_auto_restart(self, account):
        """Select and re-read the official Auto restart option, no credentials."""
        if not isinstance(account,str) or re.fullmatch(r"(?:U|DU|DUR)[0-9]+",account) is None:
            return False
        if not self.lock.acquire(blocking=False):return False
        verified=False
        try:
            deadline=time.monotonic()+22
            for _ in range(30):
                if time.monotonic()>=deadline:break
                result=self.exchange("SESSION_RESTART",account)
                event("bridge_status",stage="session_restart",state=result["state"])
                if result["state"]=="session_restart_ready":
                    verified=True
                    return True
                if result["state"]!="session_restart_pending":break
                time.sleep(.35)
            return False
        except (OSError,ValueError,UnicodeError) as exc:
            event("bridge_error",stage="session_restart",error_type=type(exc).__name__)
            return False
        finally:
            if not verified:
                try:self.exchange("SESSION_RESTART_CANCEL",account)
                except (OSError,ValueError,UnicodeError):pass
            self.lock.release()

    def configure_paper_api(self):
        # Private bridge, one bounded native step per round trip. The caller
        # holds the bound account lock and re-verifies SDK permissions after.
        if not self.lock.acquire(blocking=False):return False
        try:
            deadline=time.monotonic()+18
            for _ in range(12):
                if time.monotonic()>=deadline:return False
                result=self.exchange("PAPER_API_SETTINGS")
                event("bridge_status",stage="paper_api_settings",state=result["state"])
                if result["state"]=="paper_api_ready":return True
                if result["state"]!="paper_api_pending":return False
                time.sleep(.35)
            return False
        except (OSError,ValueError,UnicodeError) as exc:
            event("bridge_error",stage="paper_api_settings",error_type=type(exc).__name__)
            return False
        finally:
            self.lock.release()

    def configure_live_manual_api(self, account):
        if not isinstance(account,str) or re.fullmatch(r"U[0-9]+",account) is None:
            return False
        if not self.lock.acquire(blocking=False):return False
        try:
            deadline=time.monotonic()+18
            for _ in range(12):
                if time.monotonic()>=deadline:return False
                result=self.exchange("LIVE_API_SETTINGS",account)
                event("bridge_status",stage="live_api_settings",state=result["state"])
                if result["state"]=="live_api_ready":return True
                if result["state"]!="live_api_pending":return False
                time.sleep(.35)
            return False
        except (OSError,ValueError,UnicodeError) as exc:
            event("bridge_error",stage="live_api_settings",error_type=type(exc).__name__)
            return False
        finally:
            self.lock.release()

    def login(self, body):
        attempt, paper = validate_login_body(body)
        if not self.lock.acquire(blocking=False): raise Rejected("已有登录操作正在处理，请勿重复提交")
        try:
            now = self.clock()
            self.results = {key: value for key, value in self.results.items() if now-value[0] < 300}
            bind = hmac.new(self._bind_key,
                            (body["username"] + "\0" + str(paper)).encode(),
                            hashlib.sha256).hexdigest()
            if attempt in self.results:
                stored_bind, result = self.results[attempt][1], self.results[attempt][2]
                if not hmac.compare_digest(stored_bind, bind):
                    raise Rejected("登录请求标识与本次登录不匹配")
                return result
            self.attempts = [value for value in self.attempts if now-value < 300]
            if len(self.attempts) >= 3: return response("rate_limited")
            readiness_started = time.monotonic()
            ready = self.status()
            event("bridge_submit",stage="native_preflight",state=ready["state"],duration_ms=int((time.monotonic()-readiness_started)*1000))
            # A busy native form also reports awaiting_confirmation. A STATUS
            # reply cannot acknowledge a LOGIN we never sent.
            if not ready["can_submit"]: return {**ready,"submitted":False}
            self.attempts.append(now)
            # Record uncertainty BEFORE transmission. Never retry a lost reply.
            self.results[attempt] = (now, bind, response("uncertain"))
            event("bridge_submit",stage="forward_to_gateway")
            submitted_at=time.monotonic()
            try:
                # LOGIN_PAPER keeps the live wire format byte-identical for
                # an older bridge jar: it rejects the unknown command
                # cleanly instead of misreading fields, and paper login
                # starts working once the updated bridge is installed.
                command = "LOGIN_PAPER" if paper else "LOGIN"
                result = self.exchange(command, attempt, body["username"], body["password"])
                # Explicit pre-submit rejection preserves the transient draft.
                # A successful native reply is returned after doClick.
                if result["state"] in {"window_starting","unsupported_layout","invalid_request","rate_limited"}:
                    result={**result,"submitted":False}
                event("bridge_submit",stage="native_reply",state=result["state"],duration_ms=int((time.monotonic()-submitted_at)*1000))
            except (OSError,ValueError,UnicodeError) as exc:
                event("bridge_error",stage="submit",error_type=type(exc).__name__,duration_ms=int((time.monotonic()-submitted_at)*1000))
                result=response("uncertain")
            self.results[attempt] = (now, bind, result)
            return result
        finally: self.lock.release()
