"""Account-bound persistent Flex configurations for broker-only sessions."""
import hashlib
import threading
from pathlib import Path
from .account_identity import valid_account_id
from .flex_sync import FlexSync
from .risk import Rejected
from .eventlog import event

class AccountFlex:
    def __init__(self,root,store,legacy=None):
        self.root,self.store=Path(root),store
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.lock=threading.RLock()
        self.jobs={}
        if legacy is not None and not (self.root/".legacy-migrated").exists():
            old=FlexSync(legacy,store)
            cfg=old.config
            if cfg:
                target=self.path(cfg["account"])
                if not target.exists():
                    job=FlexSync(target,store)
                    job.save(cfg)
            # Do not resurrect a token the owner subsequently disabled,
            # and never leave a second copy of the token on disk.
            (self.root/".legacy-migrated").touch(mode=0o600)
            try:
                Path(legacy).unlink(missing_ok=True)
            except OSError:
                pass
        for path in self.root.glob("*.json"):
            if len(self.jobs)>=64:break
            job=FlexSync(path,store)
            account=job.config.get("account")
            if account and path==self.path(account):self.jobs[account]=job
    def path(self,account):
        if not valid_account_id(account):
            raise Rejected("账户未核实")
        return self.root/(hashlib.sha256(account.encode()).hexdigest()+".json")
    def status(self,account):
        with self.lock:
            job=self.jobs.get(account)
            return job.status(account) if job else {"status":"not_configured"}
    def margin_capability(self,account):
        # Exact private configuration only, no fallback across account IDs.
        with self.lock:
            job=self.jobs.get(account)
            return job.capability(account) if job else "unverified"
    def configure(self,account,token,query):
        FlexSync.validate(account,token,query)
        with self.lock:
            if account not in self.jobs:
                if len(self.jobs)>=64:raise Rejected("历史同步服务已达到容量上限")
                self.jobs[account]=FlexSync(self.path(account),self.store)
            self.jobs[account].configure(account,token,query)
    def retry(self,account):
        with self.lock:
            job=self.jobs.get(account)
            if not job:raise Rejected("请先启用自动同步")
            job.retry(account)
    def disable(self,account):
        with self.lock:
            job=self.jobs.pop(account,None)
            if job:job.disable(account)
    def worker(self,stop):
        while not stop.is_set():
            with self.lock:jobs=list(self.jobs.values())
            for job in jobs:
                try:
                    job.run_work_once()
                except Exception as exc:event("flex_sync",outcome="worker_error",error_type=type(exc).__name__)
            if stop.wait(60):break
    def start(self):
        stop=threading.Event()
        threading.Thread(target=self.worker,args=(stop,),daemon=True).start()
        return stop
