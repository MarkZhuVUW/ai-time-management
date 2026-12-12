"""Optional free Turnstile; no key is sent to the browser or written to logs."""
import json
import uuid
import time
import threading
from urllib.error import HTTPError
from .eventlog import event
from urllib.parse import urlencode,urlsplit
from urllib.request import Request,ProxyHandler,HTTPRedirectHandler,build_opener
from .risk import Rejected

ORIGIN="https://challenges.cloudflare.com"
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class Turnstile:
    def __init__(self,sitekey,secret,origin,verify=None):
        if not all(isinstance(x,str) and 10<=len(x)<=256 and x.isascii() and x.isalnum() or isinstance(x,str) and 10<=len(x)<=256 and all(c.isascii() and (c.isalnum() or c in "_-") for c in x) for x in (sitekey,secret)):
            raise Rejected("Turnstile configuration invalid")
        if sitekey.startswith("1x") or sitekey.startswith("2x") or sitekey.startswith("3x") or secret.startswith("1x") or secret.startswith("2x") or secret.startswith("3x"):
            raise Rejected("Production Turnstile test keys are forbidden")
        self.sitekey,self.secret,self.hostname=sitekey,secret,urlsplit(origin).hostname
        self.verify=verify or self.remote
        # Never let untrusted Siteverify calls consume the entire HTTP worker pool.
        self.validation_slots=threading.BoundedSemaphore(4)
    def remote(self,token):
        # Siteverify is single-use; only retry the same logical validation
        # with the same idempotency key, not a new redemption.
        request=Request(ORIGIN+"/turnstile/v0/siteverify",data=urlencode({"secret":self.secret,"response":token,"idempotency_key":str(uuid.uuid4())}).encode(),headers={"Content-Type":"application/x-www-form-urlencoded"},method="POST")
        opener=build_opener(ProxyHandler({}),NoRedirect())
        for attempt in range(2):
            started=time.monotonic()
            try:
                with opener.open(request,timeout=4) as response:
                    result=json.loads(response.read(16384))
                event("captcha_verify",stage="siteverify",outcome="reply",attempt=attempt+1,duration_ms=int((time.monotonic()-started)*1000))
                if isinstance(result,dict) and result.get("error-codes")==["internal-error"] and attempt==0:continue
                return result
            except HTTPError as exc:
                # urllib raises HTTPError for legitimate Siteverify JSON denials.
                # Never accept a non-2xx response as successful, even if its
                # body claims success. Permanent 4xx errors are not retried.
                status=exc.code
                event("captcha_verify",stage="siteverify",outcome="http_error",status=status,attempt=attempt+1,duration_ms=int((time.monotonic()-started)*1000))
                with exc:
                    if status==429 or 500<=status<=599:
                        if attempt:raise
                        continue
                    try:result=json.loads(exc.read(16384))
                    except (OSError,ValueError):return None
                    return result if isinstance(result,dict) and result.get("success") is False else None
            except (OSError,ValueError) as exc:
                event("captcha_verify",stage="siteverify",outcome="transport_error",attempt=attempt+1,error_type=type(exc).__name__,duration_ms=int((time.monotonic()-started)*1000))
                if attempt:raise
    def require(self,token):
        if not isinstance(token,str) or not 1<=len(token)<=2048:
            self.deny()
        if not self.validation_slots.acquire(blocking=False):
            self.deny("busy")
        try:
            try:result=self.verify(token)
            except Exception as exc:
                event("captcha_verify",stage="validation",outcome="exception",error_type=type(exc).__name__)
                self.deny("network")
        finally:
            self.validation_slots.release()
        if not isinstance(result,dict):self.deny("invalid_reply")
        if result.get("success") is not True:
            codes=result.get("error-codes")
            known=("invalid-input-secret","missing-input-secret","timeout-or-duplicate","invalid-input-response","missing-input-response","bad-request","internal-error")
            reason=next((code for code in known if isinstance(codes,list) and code in codes),"rejected")
            self.deny(reason)
        if result.get("hostname")!=self.hostname:self.deny("hostname_mismatch")
        if result.get("action")!="owner_login":self.deny("action_mismatch")
        event("captcha_verify",outcome="accepted")
    @staticmethod
    def deny(reason="missing_token"):
        # Fixed allowlisted codes only: never log token, secret, hostname,
        # Cloudflare response body or user credentials.
        event("captcha_verify",outcome="rejected",code=reason)
        if reason in {"invalid-input-secret","missing-input-secret","hostname_mismatch","action_mismatch","bad-request"}:
            message="人机验证服务配置异常，请联系管理员（"+reason+"）"
        elif reason in {"network","internal-error","invalid_reply","busy"}:
            message="服务器暂时无法核验 Cloudflare，请重新验证（"+reason+"）"
        else:message="人机验证失败或过期，请重新验证（"+reason+"）"
        error=Rejected(message)
        error.code="captcha_required"
        raise error
