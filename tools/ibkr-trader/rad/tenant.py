"""Broker-only browser leases. Never reuse an authenticated gateway as a guest slot."""
from collections import deque
import hashlib
import json
from pathlib import Path
from .account_identity import valid_account_id, paper_account_id
from .history_import import atomic_json
from contextlib import contextmanager
from dataclasses import dataclass,field
import re
import secrets
import socket
import threading
import time
from .risk import Rejected
from .gateway_login import GatewayLogin,response,validate_login_body
from .eventlog import event

class TenantError(Rejected):
    def __init__(self,code,message):
        self.code=code
        super().__init__(message)

class BoundBroker:
    """No snapshot or account identity is available before this lease's own login."""
    configured=True
    retry_after=15
    approval_timeout=90
    def __init__(self,broker,bridge,clock=time.monotonic):
        self.broker,self.bridge=broker,bridge
        self.submitted=False
        self.account=None
        self.resident=False
        self.clock=clock
        self.lost_since=None
        self.reauth_required=False
        self.verified_session=False
        self.attempt_started=None
        self.attempt_uncertain=False
        self.attempt_error=None
        self.attempt_returned=False
        self.blocked_since=None
        self.identity_at_loss=False
        self.snapshot_observer=None
        self.on_verified=None
        self.on_close=None
        self.login_paper=None
        self.recovery_attempts={}
        self.attended_live_enable_attempted=False
        self.default_live_until=None
        # Memory-only authority from a successful explicit owner Live grant.
        # A verified native repair advances the SDK generation; an uncertain
        # repair revokes the grant until the owner verifies again.
        self.default_live_account=None
        self.default_live_generation=None
        self.default_live_probed_generation=None
        self.auto_restart_configured=None
        self.lock=threading.RLock()
    @property
    def paper(self):
        return self.broker.paper if self.account else False
    @property
    def mode(self):
        if not self.account:
            return None
        return "PAPER" if paper_account_id(self.account) else "LIVE"
    def _strategy_session_ready(self):
        return (self.account and self.submitted and self.verified_session
                and not self.reauth_required and self.lost_since is None)

    def execution_enabled(self, mode):
        if (not self._strategy_session_ready() or self.mode != mode
                or getattr(self.broker, "account", None) != self.account):
            return False
        enabled=getattr(self.broker,"execution_enabled",None)
        return bool(enabled and enabled(mode) is True)
    def _strategy_broker(self):
        if not self._strategy_session_ready():
            # A different named account is never a recoverable outage.
            if (self.account and self.submitted and self.verified_session
                    and getattr(self.broker, "account", None) not in (None, self.account)):
                raise TenantError("broker_identity_changed","账户身份发生变化，请退出并重新登录")
            # A previously authenticated, pinned Paper resident can temporarily
            # lose its upstream connection during IBKR's scheduled resets.
            # Distinguish it from a fresh/expired login: no broker operation
            # is allowed until snapshot() verifies the same identity again.
            if (self.resident and self.mode == "PAPER" and self.submitted
                    and self.verified_session and self.lost_since is not None
                    and not self.reauth_required
                    and getattr(self.broker, "account", None) in (None, self.account)):
                raise TenantError("broker_session_recovering","IBKR 模拟账户正在恢复连接")
            raise TenantError("broker_login_required","请先登录自己的 IBKR 账户")
        if getattr(self.broker,"account",None) != self.account:
            raise TenantError("broker_identity_changed","账户身份发生变化，请退出并重新登录")
        return self.broker
    def ready(self):
        return self._strategy_broker().ready()
    def strategy_contract(self,symbol,currency):
        return self._strategy_broker().strategy_contract(symbol,currency)
    def quote(self,conid):
        return self._strategy_broker().quote(conid)
    def orders(self):
        return self._strategy_broker().orders()
    def configure_paper_api(self):
        # Only a verified, explicitly opted-in Paper lease can call this.
        # Hold the existing session/reset lock through the native operation.
        with self.lock:
            if not self.execution_enabled("PAPER") or not paper_account_id(self.account):
                return False
            broker=self._strategy_broker()
            broker.ready()
            if broker.history_identity()!=self.account or broker.paper is not True:
                return False
            configure=getattr(self.bridge,"configure_paper_api",None)
            return bool(callable(configure) and broker.configure_paper_api(configure))

    def ensure_auto_restart(self):
        """Only a freshly verified, pinned resident may change session settings."""
        with self.lock:
            if not self.resident or not self._strategy_session_ready() or self.broker.history_identity()!=self.account:
                return None
            if self.auto_restart_configured is not None:
                return self.auto_restart_configured
            configure=getattr(self.bridge,"configure_auto_restart",None)
            self.auto_restart_configured=False
            try:
                if callable(configure):
                    self.auto_restart_configured=configure(self.account) is True
            except Exception as exc:
                event("bridge_error",stage="session_restart",error_type=type(exc).__name__)
            event("bridge_status",stage="session_restart",outcome="verified" if self.auto_restart_configured else "unverified")
            return self.auto_restart_configured

    def manual_api_state(self):
        with self.lock:
            if not self._strategy_session_ready() or self.broker.history_identity()!=self.account:
                return "unverified"
            state=getattr(self.broker,"manual_api_state",None)
            return state() if callable(state) else "unverified"

    def live_permission_identity(self, confirmation, *, connect=False):
        """Verify the pinned Live SDK for a private owner permission grant.

        Never clears normal reauth or read-recovery guards. No replay of
        login credentials and no Gateway restart.
        """
        with self.lock:
            if (confirmation!="ENABLE LIVE MANUAL API" or not self.account
                    or not re.fullmatch(r"U[0-9]+",self.account)
                    or not self.submitted or not self.verified_session or self.reauth_required
                    or self.login_paper is True or self.broker.account!=self.account
                    or getattr(self.broker,"manual_enabled",False) is not True
                    or self.broker.paper is not False):
                return None
            if self.lost_since is not None and not self.resident:return None
            current=self.broker.history_identity()
            if current==self.account:return current
            if current is not None or not connect or not self.resident:return None
            self.broker.ready()
            return self.account if self.broker.history_identity()==self.account else None

    def live_permission_state(self, confirmation):
        with self.lock:
            if self.live_permission_identity(confirmation)!=self.account or not self.account:
                return "unverified"
            return self.broker.manual_api_state()

    def configure_live_manual_api(self, confirmation):
        with self.lock:
            identity=self.live_permission_identity(confirmation)
            if identity is None:return False
            broker=self.broker
            configure=getattr(self.bridge,"configure_live_manual_api",None)
            return bool(callable(configure) and broker.configure_live_manual_api(configure,confirmation)
                        and self.live_permission_identity(confirmation)==identity
                        and self.live_permission_state(confirmation)=="enabled")

    def default_live_permission_pending(self):
        return bool(self.default_live_until is not None and self.clock()<=self.default_live_until)

    def revoke_default_live_permission(self):
        with self.lock:
            self.default_live_until=None
            self.default_live_account=None
            self.default_live_generation=None
            self.default_live_probed_generation=None

    def arm_default_live_permission(self):
        # Called only after an explicit, reauthenticated owner website reclaim.
        with self.lock:
            if (self.resident and self.submitted and self.verified_session and not self.reauth_required
                    and self.mode=="LIVE"):
                self.revoke_default_live_permission()
                # Fresh owner verification allows one new attempt. The fresh
                # order-read evidence still prevents replay if already enabled.
                self.attended_live_enable_attempted=False
                self.default_live_until=self.clock()+180

    def _live_generation(self):
        generation=getattr(self.broker,"manual_api_generation",None)
        value=generation() if callable(generation) else None
        return value if type(value) is int and value>=0 else None

    def _remember_default_live_verified(self,identity):
        generation=self._live_generation()
        if generation is not None:
            self.default_live_account=identity
            self.default_live_generation=generation
            self.default_live_probed_generation=None

    def default_live_recovery_pending(self, *, owner_default=False):
        """A new same-account verified SDK may need its permission rechecked.

        GETs only advertise the need for an owner-authenticated POST. Never
        alter native settings from a dashboard read or background monitor.
        The attended owner device's active, verified resident lease also
        qualifies for the default after a web restart or expired login hint.
        A native repair with an uncertain outcome stays fenced in this runtime.
        """
        with self.lock:
            if not self.resident or not self._strategy_session_ready():
                return False
            identity=self.live_permission_identity("ENABLE LIVE MANUAL API")
            if not identity or (self.default_live_account and identity!=self.default_live_account):return False
            generation=self._live_generation()
            if generation is None:return False
            state=self.manual_api_state()
            if not self.default_live_account or generation==self.default_live_generation:
                # Default-on for an authenticated, trusted owner, even when
                # the in-memory grant disappeared during a web deployment.
                # The POST must still prove the pinned Live account again.
                if not owner_default or self.attended_live_enable_attempted:return False
                return (state=="read_only" or (state=="unverified" and generation!=self.default_live_probed_generation))
            if state=="enabled":
                self._remember_default_live_verified(self.default_live_account)
                return False
            # An unverified generation receives one read-only probe; a later
            # authoritative read-only rejection may still permit one repair.
            return state=="read_only" or (state=="unverified" and generation!=self.default_live_probed_generation)

    def enable_default_live_manual_api(self,confirmation, *, owner_default=False):
        """An explicit owner Live login/reclaim, or its verified same-account SDK recovery."""
        with self.lock:
            identity=self.live_permission_identity(confirmation)
            recent=self.default_live_permission_pending()
            restoring=not recent and self.default_live_recovery_pending(owner_default=owner_default)
            if (not self.resident or not identity or not self._strategy_session_ready()
                    or identity!=self.history_identity()):
                raise TenantError("manual_permission_unverified","No verified recent owner Live login or authorized recovery")
            if not (recent or restoring):
                # A monitor may have verified the new SDK after the dashboard
                # advertised recovery. Return that evidence; never reapply.
                if (identity==self.default_live_account or (owner_default and self._live_generation() is not None)) and self.manual_api_state()=="enabled":
                    self._remember_default_live_verified(identity)
                    return {"manual_api_state":"enabled"}
                raise TenantError("manual_permission_unverified","No verified recent owner Live login or authorized recovery")
            generation=self._live_generation()
            self.default_live_until=None
            state=self.manual_api_state()
            if state=="unverified":
                # A read can fail transiently. Do not repeat the automatic
                # probe on this generation; only fresh ordinary broker
                # evidence, or a real new SDK generation, may advance it.
                if generation is not None:self.default_live_probed_generation=generation
                probe_started=self.clock()
                try:
                    self.broker.orders(force=True)
                except Rejected as exc:
                    if getattr(exc,"code",None)!="gateway_api_read_only":
                        raise TenantError("manual_permission_unverified","IBKR order access could not be verified") from None
                except Exception:
                    raise TenantError("manual_permission_unverified","IBKR order access could not be verified") from None
                finally:
                    event("manual_live_permission",stage="order_read_probe",duration_ms=int((self.clock()-probe_started)*1000))
                state=self.manual_api_state()
            if (self.history_identity()!=identity or
                    (restoring and (generation is None or self._live_generation()!=generation))):
                raise TenantError("manual_permission_unverified","IBKR account or connection changed during verification")
            if state=="enabled":
                self._remember_default_live_verified(identity)
                return {"manual_api_state":"enabled"}
            if state!="read_only":
                raise TenantError("manual_permission_unverified","IBKR order access could not be verified")
            if restoring and self.default_live_account and generation!=self.default_live_generation:
                # The earlier native attempt was proved successful, and this
                # is a different authenticated SDK with a fresh read-only
                # rejection. Only this bounded operation may clear its fence.
                self.attended_live_enable_attempted=False
            # Clear recovery authority before the native action. An uncertain
            # outcome must require fresh owner verification, never auto replay.
            self.revoke_default_live_permission()
            result=self.enable_attended_live_manual_api(confirmation)
            self._remember_default_live_verified(identity)
            return result

    def enable_attended_live_manual_api(self,confirmation):
        """Owner-confirmed repair for this exact verified native session only."""
        with self.lock:
            identity=self.live_permission_identity(confirmation)
            if (not self.resident or not identity or not self._strategy_session_ready()
                    or identity!=self.history_identity()):
                raise TenantError("manual_permission_unverified","Verify the same Live account before enabling trading")
            state=self.manual_api_state()
            if state=="enabled":return {"manual_api_state":"enabled"}
            if state!="read_only" or self.attended_live_enable_attempted:
                raise TenantError("manual_permission_unverified","Native API permission has not been verified; do not repeat an uncertain change")
            self.attended_live_enable_attempted=True
            # The compatibility attended endpoint also fences any prior
            # automatic recovery grant before an uncertain native action.
            self.revoke_default_live_permission()
            event("manual_live_permission",stage="attended",outcome="requested")
            permission_started=self.clock()
            try:
                if self.configure_live_manual_api(confirmation) and self.history_identity()==identity:
                    event("manual_live_permission",stage="attended",outcome="verified",duration_ms=int((self.clock()-permission_started)*1000))
                    return {"manual_api_state":"enabled"}
            except Exception as exc:
                event("manual_live_permission",stage="attended",outcome="unverified",error_type=type(exc).__name__,duration_ms=int((self.clock()-permission_started)*1000))
            else:
                event("manual_live_permission",stage="attended",outcome="unverified",duration_ms=int((self.clock()-permission_started)*1000))
            raise TenantError("manual_permission_unverified","Gateway permission change could not be verified. Recheck IBKR; this session will not repeat an uncertain change")

    def recent_trade_history(self):
        with self.lock:
            return self._strategy_broker().recent_trade_history()

    def strategy_trades(self):
        return self._strategy_broker().strategy_trades()
    def strategy_snapshot(self):
        return self._strategy_broker().strategy_snapshot()
    def submit_strategy_order(self,order):
        # Serialize the final account/session check and dispatch with reset
        # and close. Slow market-data reads deliberately remain outside this
        # lock so they cannot delay a stop or a revoked session.
        with self.lock:
            return self._strategy_broker().submit_strategy_order(order)
    def cancel_strategy_order(self,order_id):
        with self.lock:
            return self._strategy_broker().cancel_strategy_order(order_id)
    def manual_contract(self,symbol):
        return self._strategy_broker().manual_contract(symbol)
    def manual_quote(self,contract):
        return self._strategy_broker().manual_quote(contract)
    def manual_whatif(self,order,contract):
        try:
            return self._strategy_broker().manual_whatif(order,contract)
        except Rejected as exc:
            # Only a user-requested, non-executing Paper preview can trigger
            # the existing official native API-settings repair. Never Live.
            if getattr(exc,"code",None)!="gateway_api_read_only" or not self.paper:
                raise
            with self.lock:
                broker=self._strategy_broker()
                if (getattr(broker,"manual_enabled",False) is not True
                        or broker.history_identity()!=self.account
                        or broker.paper is not True):
                    raise
                configure=getattr(self.bridge,"configure_paper_api",None)
                if not callable(configure) or not broker.configure_paper_api(configure):
                    raise
                return self._strategy_broker().manual_whatif(order,contract)
    def manual_snapshot(self):
        return self._strategy_broker().manual_snapshot()
    def manual_orders_snapshot(self):
        with self.lock:
            return self._strategy_broker().manual_orders_snapshot()
    def manual_submit(self,order,contract,reference):
        # Serialize final account/session verification with explicit logout.
        with self.lock:
            return self._strategy_broker().manual_submit(order,contract,reference)
    def manual_amend(self,original,order,contract):
        with self.lock:
            return self._strategy_broker().manual_amend(original,order,contract)
    def manual_cancel(self,order_id,reference,perm_id=None,original=None):
        with self.lock:
            broker=self._strategy_broker()
            if original is not None:return broker.manual_cancel(order_id,reference,perm_id,original)
            return broker.manual_cancel(order_id,reference,perm_id) if perm_id is not None else broker.manual_cancel(order_id,reference)
    def login_info(self):
        # Only a tracked, attended LOGIN can start the phone approval clock.
        # A resumed account pin and a disabled native form are not proof.
        with self.lock:
            info={"broker_submitted":self.submitted,"broker_pending":self.attempt_started is not None}
            if self.lost_since is not None:
                info["recovery_seconds"]=int(self.clock()-self.lost_since)
            if self.attempt_started is not None:
                age=int(self.clock()-self.attempt_started)
                info.update(broker_paper=self.login_paper,retry_in=max(0,self.retry_after-age),expires_in=max(0,self.approval_timeout-age),
                            uncertain=self.attempt_uncertain)
            if self.default_live_permission_pending():info["default_live_permission_pending"]=True
            return info
    def _form_ready(self,native):
        self.submitted=self.verified_session=self.reauth_required=False
        self.lost_since=self.attempt_started=self.blocked_since=None
        self.attempt_uncertain=self.identity_at_loss=False
        self.attempt_error=None
        self.attempt_returned=False
        self.attended_live_enable_attempted=False
        self.revoke_default_live_permission()
        self.auto_restart_configured=None
        return {**native,"relogin_ready":True}
    def _session_check(self):
        return {**response("awaiting_confirmation"),"check_session":True,"broker_pending":False}
    def status(self):
        with self.lock:
            if not self.resident:
                return self._session_check() if self.account else self.bridge.status()
            if self.submitted and self.verified_session and self.lost_since is None and not self.reauth_required:
                return self._session_check()
            native=self.bridge.status()
            if self.reauth_required or (self.submitted and self.verified_session):
                if native.get("can_submit") and not self.broker.history_identity():
                    # A native form after session displacement is not proof
                    # that the old authentication runtime can send a new MFA.
                    self.reauth_required=True
                if self.reauth_required:
                    if self.attempt_returned:
                        return {**response("reauth_required"),"returned_to_form":True,
                                "message":"IBKR 已返回登录窗口，模拟盘 API 未建立连接。请重新准备登录，不会自动重发。"}
                    return response("reauth_required")
                # Offer a manual action even if a stale SDK identity survives.
                return {**response("window_starting"),"can_relogin":True}
            if self.attempt_started is not None:
                if native["state"]=="login_rejected":
                    self.broker.close()
                    return self._form_ready(native)
                # A broker-confirmed native form, repeated attempted SDK
                # handshake failure and no verified identity are evidence
                # that this Paper attempt did not finish. Do not conceal it
                # behind an unconditional phone confirmation timer, nor
                # automatically reset or resubmit a user's credentials.
                if (self.login_paper is True and native["state"]=="login_ready"
                        and self.clock()-self.attempt_started>=25
                        and self.attempt_error in {"handshake_timeout","sdk_connect_failed"}
                        and not self.broker.history_identity()):
                    self.reauth_required=True
                    self.attempt_returned=True
                    event("resident_identity",outcome="returned_form",code=self.attempt_error)
                    return {**response("reauth_required"),"returned_to_form":True,
                            "message":"IBKR 已返回登录窗口，模拟盘 API 未建立连接。请重新准备登录，不会自动重发。"}
                return {**response("awaiting_confirmation"),**self.login_info()}
            if native.get("can_submit"):
                self.blocked_since=None
                return native
            if self.blocked_since is None:self.blocked_since=self.clock()
            # An unsubmitted form can get stuck behind a displaced session.
            if native["state"]=="awaiting_confirmation":native=response("window_starting")
            return {**native,"broker_pending":False,"can_relogin":self.clock()-self.blocked_since>=self.retry_after}

    def reset_login(self,prepare):
        # Only the CSRF-checked lease owner may prepare a new native window.
        # Recheck under the same lock as /ready and snapshot before tearing down.
        with self.lock:
            pending=self.attempt_started is not None
            blocked=self.blocked_since is not None and self.clock()-self.blocked_since>=self.retry_after
            stalled=pending and self.clock()-self.attempt_started>=self.retry_after
            interrupted=self.account and self.verified_session and self.submitted and self.lost_since is not None
            if not self.resident or not (self.reauth_required or interrupted or stalled or blocked):
                raise TenantError("reauth_not_required","当前会话不需要重置")
            identity=self.broker.history_identity()
            if identity and self.submitted:
                if self.account and identity!=self.account:
                    raise TenantError("broker_identity_changed","账户身份发生变化，请退出并重新登录")
                # A cached identity can survive displacement. Prove the
                # session with one authenticated read; if it fails, reset
                # in this same call so the credentials the owner just
                # entered are submitted once, not consumed by a bounce
                # back to a session check that clears the form.
                probe_started=self.clock()
                try:
                    self.snapshot()
                except Rejected as exc:
                    event("resident_reauth",stage="existing_session_probe",outcome="failed",code=getattr(exc,"code","broker_rejected"),duration_ms=int((self.clock()-probe_started)*1000))
                    if getattr(exc,"code",None)=="broker_identity_changed":raise
                else:
                    event("resident_reauth",stage="existing_session_probe",outcome="verified",duration_ms=int((self.clock()-probe_started)*1000))
                    return self._session_check()
            started=self.clock()
            try:
                closed_at=self.clock()
                self.broker.close()
                event("resident_reauth",stage="sdk_close",duration_ms=int((self.clock()-closed_at)*1000))
                # Always start with a clean native runtime after displacement
                # or a stalled approval; don't submit into the previous form.
                self.reauth_required=True
                prepare_at=self.clock()
                fresh=prepare().engine.broker
                event("resident_reauth",stage="fresh_runtime",duration_ms=int((self.clock()-prepare_at)*1000))
                if fresh.submitted or fresh.account is not None:raise RuntimeError("Reset not clean")
                self.broker,self.bridge=fresh.broker,fresh.bridge
                event("resident_reauth",outcome="login_ready",stage="fresh_ready",duration_ms=int((self.clock()-started)*1000))
                return self._form_ready(response("login_ready"))
            except Exception as exc:
                event("resident_reauth",outcome="reset_failed",error_type=type(exc).__name__)
                raise TenantError("reauth_reset_failed","Gateway 重置失败，请再次点击重新登录") from None
    def recover_and_login(self,prepare,body):
        # Same explicit owner action prepares the native window and transfers
        # credentials once; a lost HTTP reply can only trigger status reads.
        attempt,_=validate_login_body(body)
        with self.lock:
            now=self.clock()
            self.recovery_attempts={key:time for key,time in self.recovery_attempts.items() if now-time<300}
            if attempt in self.recovery_attempts:
                return self.status()
            self.recovery_attempts[attempt]=now
            result=self.reset_login(prepare)
            if result.get("can_submit"):
                return self.login(body)
            return result

    def login(self,body):
        with self.lock:
            if self.reauth_required:raise TenantError("reauth_required","IBKR 会话已失效，请重新登录")
            if self.resident and self.attempt_started is not None:
                return {**response("awaiting_confirmation"),**self.login_info()}
            if self.account is not None and (not self.resident or self.submitted or self.broker.history_identity()):
                raise TenantError("already_connected","该会话已经连接；切换账户前请退出")
            paper=body.get("paper",False) if isinstance(body,dict) else False
            if type(paper) is not bool:
                raise TenantError("invalid_login_mode","登录模式无效")
            set_mode=getattr(self.broker,"set_login_mode",None)
            if set_mode is not None:
                set_mode(paper)
            self.login_paper=paper
            result=self.bridge.login(body)
            if result.get("submitted") is False:
                if self.resident and self.blocked_since is None:self.blocked_since=self.clock()
                return result
            if result.get("state") in {"awaiting_confirmation","uncertain"}:
                self.submitted=True
                # Actual owner-selected confirmed Live submission, not an
                # ambiguous response, an implicit mode, or a restored lease.
                if self.resident and body.get("paper") is False and result.get("state")=="awaiting_confirmation":
                    self.default_live_until=self.clock()+180
                self.lost_since=self.blocked_since=None
                if self.resident:
                    self.attempt_started=self.clock()
                    self.attempt_error=None
                    self.attempt_returned=False
                    self.attempt_uncertain=result["state"]=="uncertain"
                    return {**result,**self.login_info()}
            return result

    def _verified(self,identity):
        if not valid_account_id(identity):
            raise TenantError("broker_identity_unverified","尚未核实该会话的 IBKR 账户")
        if self.account is not None and identity!=self.account:
            self.revoke_default_live_permission()
            raise TenantError("broker_identity_changed","账户身份发生变化，请退出并重新登录")
        if self.login_paper is not None and paper_account_id(identity) is not self.login_paper:
            self.revoke_default_live_permission()
            raise TenantError("account_mode_mismatch","登录账户与所选 Paper/Live 模式不匹配")
        self.account=identity
        self.verified_session=True
        self.lost_since=self.attempt_started=self.blocked_since=None
        self.reauth_required=self.identity_at_loss=self.attempt_uncertain=False
        self.attempt_error=None
        self.attempt_returned=False
        if self.on_verified is not None:
            try:self.on_verified()
            except Exception as exc:event("strategy_runner",outcome="ensure_failed",error_type=type(exc).__name__)
    def verify_login(self):
        with self.lock:
            if self.reauth_required:raise TenantError("reauth_required","IBKR 会话已失效，请重新登录")
            if not self.submitted:raise TenantError("broker_login_required","请先登录自己的 IBKR 账户")
            if self.resident and self.verified_session and self.lost_since is not None:
                # A cached handshake alone cannot end a reported outage.
                self.snapshot()
                return {"identity_verified":True}
            started=self.clock()
            try:
                identity=self.broker.authenticate()
            except Rejected as exc:
                if self.attempt_started is not None:
                    self.attempt_error=getattr(exc,"code","broker_rejected")
                if self.resident and self.verified_session and self.account is not None and not self.broker.history_identity() and self.lost_since is None:
                    self.lost_since=self.clock()
                event("resident_identity",outcome="pending",code=getattr(exc,"code","broker_rejected"),duration_ms=int((self.clock()-started)*1000))
                raise
            attempt_started=self.attempt_started
            self._verified(identity)
            event("resident_identity",outcome="verified",duration_ms=int((self.clock()-started)*1000))
            if attempt_started is not None:
                # This includes broker/MFA delivery, user approval and SDK
                # handshakes; it does not claim to measure Push alone.
                event("resident_identity",stage="login_to_identity",outcome="verified",duration_ms=int((self.clock()-attempt_started)*1000))
            result={"identity_verified":True}
            if self.default_live_permission_pending() and self.mode=="LIVE":
                result["default_live_permission_pending"]=True
            return result

    def snapshot(self):
        with self.lock:
            # A native login form can appear during an automatic restart.
            # Keep probing the read-only SDK for the pinned, previously verified
            # resident account even after showing a reauthentication warning.
            # Never replay credentials or restart Gateway from background polling.
            if self.reauth_required and not (self.resident and self.verified_session and self.submitted and self.account):
                raise TenantError("reauth_required","IBKR 会话已失效，请重新登录")
            if not self.submitted:
                raise TenantError("broker_login_required","请先登录自己的 IBKR 账户")
            try:
                data=self.broker.snapshot()
                self._verified(self.broker.history_identity() if data.get("authenticated") is True else None)
            except Rejected as exc:
                if getattr(exc,"code",None) in {"broker_identity_changed","account_not_authorized","account_mode_mismatch"}:
                    self.revoke_default_live_permission()
                    if getattr(exc,"code",None)=="broker_identity_changed":raise
                if self.resident and self.verified_session and self.account is not None:
                    now=self.clock()
                    if self.lost_since is None:self.lost_since=now
                    self.identity_at_loss=self.broker.history_identity()==self.account
                    # Transport loss is not proof of authentication loss. Only
                    # the native login form can establish that credentials are needed.
                    native=self.bridge.status().get("state")
                    if native in {"login_ready","login_rejected"} or self.reauth_required:
                        if not self.reauth_required:
                            event("resident_reauth",outcome="required",duration_ms=int((now-self.lost_since)*1000))
                        self.reauth_required=True
                        self.revoke_default_live_permission()
                        raise TenantError("reauth_required","IBKR 会话无法恢复，请重新登录") from None
                raise
            if self.snapshot_observer is not None:
                self.snapshot_observer(self.account,data)
            return data
    def history_identity(self):
        with self.lock:
            if not self.account or not self.submitted or not self.verified_session or self.reauth_required or self.lost_since is not None:return None
            return self.account if self.broker.history_identity()==self.account else None
    def diagnostics(self):
        if self.history_identity():
            return {"provider":"ibkr_tws_read_only","code":"broker_session_ready","session_ready":True,"read_only":True}
        return {"provider":"ibkr_tws_read_only","code":"gateway_unavailable","session_ready":False,"read_only":True}
    def close(self):
        with self.lock:
            self.account=None
            self.login_paper=None
            self._form_ready({})
            broker,on_close=self.broker,self.on_close
        # The session is already invalid, so new strategy dispatches fail
        # closed. Never join the scheduler while holding the broker lock:
        # a previous tick may be waiting for that lock to observe revocation.
        if on_close is not None:
            try:on_close()
            except Exception as exc:event("strategy_runner",outcome="stop_failed",error_type=type(exc).__name__)
        close=getattr(broker,"close",None)
        if close:close()

@dataclass
class Slot:
    name:str
    prepare:object
    release:object
    occupied:bool=False
    quarantined:bool=False
    resume:object=None
    ensure_ready:object=None

@dataclass
class Lease:
    slot:Slot
    target:object
    csrf:str
    started:float
    touched:float
    logs:deque=field(default_factory=lambda:deque(maxlen=120))
    refs:int=0
    releasing:bool=False

class TenantPool:
    def __init__(self,slots,clock=time.monotonic,pending_ttl=300,idle_ttl=900,max_ttl=43200):
        if not slots or len(slots)>8 or len({s.name for s in slots})!=len(slots):
            raise ValueError("Invalid dedicated tenant slots")
        self.slots=slots
        self.clock=clock
        self.pending_ttl,self.idle_ttl,self.max_ttl=pending_ttl,idle_ttl,max_ttl
        self.lock=threading.RLock()
        self.leases={}
        self.allocations=deque()
    def expired(self,lease):
        now=self.clock()
        bound=lease.target.engine.broker.account is not None
        return now-lease.started>=self.max_ttl or (not bound and now-lease.started>=self.pending_ttl) or now-lease.touched>=self.idle_ttl
    def _close_lease(self,lease):
        try:
            lease.target.engine.broker.close()
            lease.slot.release()
        except Exception:
            with self.lock:lease.slot.quarantined=True
            event("tenant_slot",outcome="quarantined")
        finally:
            with self.lock:lease.slot.occupied=False

    def _detach_lease(self,token):
        """Called with the pool lock held; return only a lease ready to close."""
        lease=self.leases.pop(token,None)
        if lease is None:return None
        lease.releasing=True
        return lease if lease.refs==0 else None

    def _release(self,token):
        # Detach under the pool lock; close outside it. In-flight requests
        # hold a refcount, so release completes when the last one finishes
        # instead of blocking (or being blocked by) slow broker reads.
        with self.lock:lease=self._detach_lease(token)
        if lease is not None:self._close_lease(lease)
    def reap(self):
        with self.lock:
            expired=[token for token,lease in list(self.leases.items())
                     if self.expired(lease)]
        for token in expired:self._release(token)
    def start(self):
        self.reap()
        with self.lock:
            slot=next((s for s in self.slots if not s.occupied and not s.quarantined),None)
            if slot is None:raise TenantError("tenant_capacity","所有独立 IBKR 实例正在使用，请稍后重试；不会连接其他人的账户")
            now=self.clock()
            while self.allocations and now-self.allocations[0]>=60:self.allocations.popleft()
            if len(self.allocations)>=8:
                raise TenantError("tenant_rate_limited","独立实例启动过于频繁，请稍后重试")
            self.allocations.append(now)
            slot.occupied=True
        try:
            target=slot.prepare()
            if target.engine.broker.submitted or target.engine.broker.account is not None:
                raise RuntimeError("Slot not fresh")
        except Exception:
            try:slot.release()
            except Exception:slot.quarantined=True
            slot.occupied=False
            event("tenant_slot",outcome="prepare_failed")
            raise TenantError("tenant_unavailable","独立 IBKR 实例未能安全启动；没有连接共享账户") from None
        token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
        now=self.clock()
        with self.lock:
            self.leases[token]=Lease(slot,target,csrf,now,now)
        event("tenant_slot",outcome="allocated")
        return token,csrf
    @contextmanager
    def access(self,token):
        # Refcount the lease, then run the request WITHOUT the pool lock:
        # a slow dashboard/reset must never block halt, logout or other
        # tenants. Release/reallocation still cannot race a request because
        # closing waits for the refcount to drain.
        if token not in self.leases:raise PermissionError()
        with self.lock:
            lease=self.leases.get(token)
            if not lease or lease.releasing:raise PermissionError()
            if self.expired(lease):
                expired=True
            else:
                expired=False
                lease.touched=self.clock()
                lease.refs+=1
        if expired:
            self._release(token);raise PermissionError()
        try:
            yield lease
        finally:
            with self.lock:
                lease.refs-=1
                close_now=lease.releasing and lease.refs==0
            if close_now:self._close_lease(lease)
    def logout(self,token):
        self._release(token)
    def worker(self,stop):
        while not stop.wait(15):self.reap()
    def start_reaper(self):
        stop=threading.Event()
        threading.Thread(target=self.worker,args=(stop,),daemon=True).start()
        return stop

class ResetClient:
    """Fixed Unix socket protocol with a privileged, separately installed controller."""
    def __init__(self,path="/run/rad-tenant-reset/control.sock"):
        self.path=path
    def call(self,action,name):
        if action not in {"prepare","release","ensure"} or not re.fullmatch(r"[a-z0-9]{1,16}",name):
            raise ValueError("Invalid reset action")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(170)
            sock.connect(self.path)
            sock.sendall((action+" "+name+"\n").encode("ascii"))
            sock.shutdown(socket.SHUT_WR)
            data=b""
            while len(data)<64 and not data.endswith(b"\n"):
                chunk=sock.recv(64-len(data))
                if not chunk:break
                data+=chunk
            if data!=b"ok\n":raise RuntimeError("Dedicated gateway reset failed")

def port_closed(port):
    try:
        with socket.create_connection(("127.0.0.1",port),timeout=.5):return False
    except ConnectionRefusedError:return True

def provision_slot(name,port,bridge_path,reset,target_factory,clock=time.monotonic,sleep=time.sleep,
                   paper_port=None,paper_execution_enabled=False,live_execution_enabled=False,
                   max_order_nzd="10000",manual_enabled=False):
    """Build an operator-provisioned slot. Freshness is checked again after reset."""
    def ready_runtime(operation):
        started=clock()
        reset.call(operation,name)
        event("resident_runtime",stage="controller_ready",duration_ms=int((clock()-started)*1000))
        bridge=GatewayLogin(bridge_path)
        deadline=clock()+45
        ready_since=None
        while clock()<deadline:
            if not port_closed(port) or not port_closed(paper_port or (4002 if port==4001 else port+1)):
                raise RuntimeError("Broker API already listening before credential submission")
            if bridge.status().get("state")=="login_ready":
                if ready_since is None:ready_since=clock()
                # Swing can expose a form while initialization is still in
                # flight. Require stable readiness before enabling submission.
                if clock()-ready_since>=1:
                    from .tws import TWSReader
                    event("resident_runtime",stage="native_ready",duration_ms=int((clock()-started)*1000))
                    return target_factory(BoundBroker(TWSReader(
                        port=port,tenant=True,paper_port=paper_port,
                        paper_execution_enabled=paper_execution_enabled,
                        live_execution_enabled=live_execution_enabled,
                        max_order_nzd=max_order_nzd,manual_enabled=manual_enabled),bridge))
            else:ready_since=None
            sleep(.25)
        raise RuntimeError("Fresh native login screen not ready")
    def prepare():
        return ready_runtime("prepare")
    def ensure_ready():
        return ready_runtime("ensure")
    def resume(account):
        reset.call("ensure",name)
        from .tws import TWSReader
        bound=BoundBroker(TWSReader(account=account,port=port,tenant=True,paper_port=paper_port,
                                    paper_execution_enabled=paper_execution_enabled,
                                    live_execution_enabled=live_execution_enabled,
                                    max_order_nzd=max_order_nzd,manual_enabled=manual_enabled),GatewayLogin(bridge_path))
        bound.account=account;bound.submitted=True;bound.resident=True;bound.verified_session=True
        bound.login_paper=paper_account_id(account)
        return target_factory(bound)
    return Slot(name,prepare,lambda:reset.call("release",name),resume=resume,ensure_ready=ensure_ready)

class ResidentPool(TenantPool):
    """Exactly one warmed Gateway; verified browser ownership survives web restarts.

    No idle logout for verified accounts. Store a hash of the browser cookie,
    not the cookie or broker password. A new guest cannot inherit a warm login.
    Unverified reservations expire quickly. A verified owner may lock the web
    session while keeping a private broker connection; fresh password proof
    is mandatory before a new browser lease can claim that connection.
    """
    cookie_age=90*86400
    def __init__(self,slots,state,clock=time.monotonic,wall=time.time):
        if len(slots)!=1:raise ValueError("Resident mode requires exactly one slot")
        super().__init__(slots,clock=clock)
        self.state=Path(state);self.wall=wall;self.warmed=None;self.last_saved=0
        self.parked=None
        self.warm_retry_at=0;self.warming=False
        self.restoring=True
        self.wake=threading.Event()
        self.background_read_at=0
        self.live_dry_run=None
    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).hexdigest()
    def expired(self,lease):
        if lease.target.engine.broker.account is None:return self.clock()-lease.started>=self.pending_ttl
        return self.clock()-lease.touched>=self.cookie_age
    def restore(self):
        with self.lock:
            if not self.restoring:return
            try:
                if self.state.exists():
                    if self.state.is_symlink() or self.state.stat().st_mode&0o077:raise ValueError()
                    data=json.loads(self.state.read_text())
                    locked=data.get("locked") is True
                    if not valid_account_id(data["account"]) or not self.wall()<data["expires"]<=self.wall()+self.cookie_age+60:
                        raise ValueError()
                    if not locked and (not re.fullmatch(r"[a-f0-9]{64}",data["key"]) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",data["csrf"])):
                        raise ValueError()
                    slot=self.slots[0];target=slot.resume(data["account"])
                    now=self.clock();touched=now-(self.cookie_age-(data["expires"]-self.wall()))
                    if locked:self.parked=Lease(slot,target,"",now,touched)
                    else:self.leases[data["key"]]=Lease(slot,target,data["csrf"],now,touched)
                    slot.occupied=True;self.last_saved=self.wall()
                    event("tenant_slot",outcome="restored_locked" if locked else "restored_active")
                self.restoring=False
            except (ValueError,KeyError,TypeError,AttributeError) as exc:
                event("tenant_slot",outcome="restore_invalid",error_type=type(exc).__name__)
                self.state.unlink(missing_ok=True);self.restoring=False
            except Exception as exc:
                # A temporary controller outage must never destroy saved ownership.
                event("tenant_slot",outcome="restore_pending",error_type=type(exc).__name__)
    def warm(self):
        self.restore()
        with self.lock:
            slot=self.slots[0]
            # A revoked lease disappears from self.leases immediately but
            # still owns the Gateway until all requests and native cleanup
            # have finished. Never rewarm the same listener during release.
            if (self.restoring or self.leases or self.parked is not None
                    or self.warmed is not None or self.warming or slot.occupied
                    or self.clock()<self.warm_retry_at):return
            self.warming=True
        # Never hold the lease lock while waiting for the clean native form.
        # start() remains fail-closed until a verified target is published.
        started=self.clock()
        try:
            target=(slot.ensure_ready or slot.prepare)()
            bound=target.engine.broker
            if bound.submitted or bound.account is not None:raise RuntimeError("Warm gateway not clean")
            bound.resident=True
            with self.lock:
                self.warmed=target;slot.quarantined=False;self.warm_retry_at=0
            event("tenant_slot",outcome="warm_ready",duration_ms=int((self.clock()-started)*1000))
        except Exception as exc:
            with self.lock:
                self.warmed=None;slot.quarantined=True;self.warm_retry_at=self.clock()+60
            event("tenant_slot",outcome="warm_failed",error_type=type(exc).__name__,duration_ms=int((self.clock()-started)*1000))
        finally:
            with self.lock:self.warming=False
    def start(self,reauthenticated=False):
        self.reap()
        with self.lock:
            if self.parked is not None:
                if self.expired(self.parked):
                    self.wake.set()
                    raise TenantError("tenant_starting","IBKR Gateway 正在安全清理过期连接")
                if not reauthenticated:raise TenantError("owner_reauth_required","请验证 Rad Trader 访问密码以恢复后台连接")
                token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
                now=self.clock();lease=self.parked
                # Persist the new lease before making its cookie usable.
                atomic_json(self.state,{"key":self.key(token),"csrf":csrf,"account":lease.target.engine.broker.account,"expires":self.wall()+self.cookie_age})
                lease.csrf=csrf;lease.touched=now;lease.started=now
                self.leases[self.key(token)]=lease;self.parked=None;self.last_saved=self.wall()
                lease.target.engine.broker.arm_default_live_permission()
                event("tenant_slot",outcome="parked_reclaimed")
                return token,csrf
            if self.leases:
                if not reauthenticated:
                    raise TenantError("tenant_capacity","IBKR instance is in use（正在使用）；请使用原登录浏览器或先退出")
                if len(self.leases)!=1:
                    raise TenantError("tenant_unavailable","常驻会话状态异常，请稍后重试")
                old_key,lease=next(iter(self.leases.items()))
                token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
                now=self.clock();account=lease.target.engine.broker.account
                # Fresh owner proof transfers the existing runtime. Persist the
                # rotated identity before revoking the old browser's lease.
                if account:
                    atomic_json(self.state,{"key":self.key(token),"csrf":csrf,"account":account,"expires":self.wall()+self.cookie_age})
                lease.csrf=csrf;lease.touched=now;lease.started=now
                self.leases.pop(old_key);self.leases[self.key(token)]=lease
                if account:self.last_saved=self.wall()
                lease.target.engine.broker.arm_default_live_permission()
                event("tenant_slot",outcome="owner_reclaimed")
                return token,csrf
            if self.restoring or self.warmed is None:raise TenantError("tenant_starting","IBKR Gateway 正在启动，请稍后重试")
            now=self.clock()
            while self.allocations and now-self.allocations[0]>=60:self.allocations.popleft()
            if len(self.allocations)>=8:raise TenantError("tenant_rate_limited","请稍后重试")
            self.allocations.append(now)
            token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            slot=self.slots[0];slot.occupied=True
            self.leases[self.key(token)]=Lease(slot,self.warmed,csrf,now,now)
            self.warmed=None
            event("tenant_slot",outcome="resident_allocated")
            return token,csrf
    def persist(self,key,lease):
        with self.lock:
            if self.leases.get(key) is not lease:return
            account=lease.target.engine.broker.account
            if account and (not self.state.exists() or self.wall()-self.last_saved>=3600):
                atomic_json(self.state,{"key":key,"csrf":lease.csrf,"account":account,"expires":self.wall()+self.cookie_age})
                self.last_saved=self.wall()
    @contextmanager
    def access(self,token):
        key=self.key(token)
        with super().access(key) as lease:
            try:yield lease
            finally:
                if self.leases.get(key) is lease:self.persist(key,lease)
    def _detach_lease(self,key):
        # Persisted ownership and in-memory membership must be revoked
        # together. A simultaneous owner reclaim must not be erased by an
        # old browser's logout after its cookie is rotated.
        if key in self.leases:self.state.unlink(missing_ok=True)
        return super()._detach_lease(key)

    def lock_session(self,token):
        with self.lock:
            key=self.key(token);lease=self.leases.get(key)
            if lease is None:raise PermissionError()
            bound=lease.target.engine.broker
            bound.revoke_default_live_permission()
            if not (bound.account and bound.submitted and bound.verified_session):
                # Pending or unverified login is never parked.
                closing=self._detach_lease(key)
            else:
                atomic_json(self.state,{"locked":True,"account":bound.account,"expires":self.wall()+self.cookie_age})
                self.leases.pop(key);lease.csrf="";lease.touched=self.clock()
                self.parked=lease
                event("tenant_slot",outcome="parked")
                return True
        if closing is not None:self._close_lease(closing)
        self.wake.set()
        return False

    def logout(self,token):
        self._release(self.key(token))
        # Wake the already-running service worker immediately. The old
        # authenticated runtime is destroyed before a fresh one can be used.
        self.wake.set()
    def worker(self,stop):
        while not stop.is_set():
            try:
                self.reap()
                self.warm()
                closing=None
                with self.lock:
                    if self.parked is not None and self.expired(self.parked):
                        self.state.unlink(missing_ok=True)
                        lease=self.parked;self.parked=None;lease.releasing=True
                        if lease.refs==0:closing=lease
                    resident=list(self.leases.values())
                    if self.parked is not None:resident.append(self.parked)
                if closing is not None:self._close_lease(closing)
                for lease in resident:
                    monitor=getattr(lease.target,"monitor_manual_background",None)
                    if callable(monitor):monitor()
                    now=self.clock()
                    if lease.target.engine.broker.account and now-lease.touched>30 and now>=self.background_read_at:
                        # During a bounded non-executing release matrix, probe
                        # one case at a time and allow other resident work
                        # between cases. Normal background polling stays 30s.
                        self.background_read_at=now+(5 if getattr(self.live_dry_run,"ongoing",False) else 30)
                        try:
                            bound=lease.target.engine.broker
                            if self.live_dry_run is not None and not lease.releasing and lease.refs==0:
                                # Native permission does not depend on position/cash downloads.
                                # Keep all existing verified identity and lease revocation guards.
                                with bound.lock:
                                    if self.live_dry_run.apply_permission(bound) is False:
                                        continue
                            dashboard=bound.snapshot()
                            # Do not compete with active browser requests or
                            # native permission setup. Once per runtime.
                            if not lease.releasing and lease.refs==0:
                                bound.ensure_auto_restart()
                            if self.live_dry_run is not None and not lease.releasing and lease.refs==0:
                                # Session identity cannot change mid-probe.
                                with bound.lock:
                                    self.live_dry_run.run(bound,dashboard)
                        except Exception as exc:
                            event("tenant_slot",outcome="background_read_failed",error_type=type(exc).__name__,code=getattr(exc,"code","read_failed"))
            except Exception as exc:
                event("tenant_slot",outcome="resident_check_failed",error_type=type(exc).__name__)
            self.wake.wait(1)
            self.wake.clear()

