"""Test-only candidate service policy on a disposable Paper acceptance VM.

This is not a production deployment. An isolated test-only bridge may set a
near-term native restart, and the test verifies actual Paper listener recovery
and the same verified account without submitting credentials again.
"""
import os
import json
import re
from pathlib import Path
import pwd
import subprocess
import time
import uuid

import paper_credentialed_browser as harness

def run(*args):
    result=subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, check=True, timeout=30)
    return result.stdout.strip()

class IsolatedServiceRuntime(harness.LocalRuntime):
    def __init__(self, *args):
        harness.check(os.environ.get("GITHUB_ACTIONS") == "true"
                      and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                      and Path("/proc/1/comm").read_text().strip() == "systemd",
                      "Candidate test must use a disposable GitHub hosted runner")
        harness.check("RAD_PAPER_ACCEPTANCE_CREDENTIALS" not in os.environ,
                      "Paper credential must not be inherited by a service")
        super().__init__(*args)
        self.unit="rad-paper-handoff-" + uuid.uuid4().hex
        self.unit_started=False
        self.layout_reported=False
        self.operator_reported=False
        self.timed=os.environ.get("RAD_HANDOFF_TIMED")=="true"
        if self.timed:
            options=self.installation/"ibgateway.vmoptions"
            with options.open("a") as file:file.write("-Drad.paper.timer.test=true\n-Duser.timezone=UTC\n")

    def call(self, action, name):
        if name!="primary" or action not in {"prepare","ensure","release"}:
            raise ValueError("Invalid isolated runtime action")
        if action=="release":
            self.close()
            return
        if self.closed:
            raise RuntimeError("Acceptance runtime has been released")
        if self.unit_started:
            if action=="ensure" and run("systemctl","show","--property=ActiveState","--value",self.unit)=="active":
                return
            raise RuntimeError("No repeated login or reset on candidate")
        harness.check(harness.port_closed(4001) and harness.port_closed(4002),
                      "Broker listener already exists")
        self.started=True
        self.window_manager=subprocess.Popen(["openbox"],env=self.env,stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        env_args=[]
        for key in ("HOME","DISPLAY","XAUTHORITY"):
            value=self.env.get(key)
            harness.check(bool(value), "Missing isolated desktop configuration")
            env_args.append("--setenv="+key+"="+value)
        env_args.append("--setenv=TZ=UTC")
        # Only explicitly enumerated desktop variables and the test timezone; no login credential or
        # other runner secrets in the systemd environment or arguments.
        self.unit_started=True
        run("sudo","systemd-run","--unit="+self.unit,
            "--property=Type=simple","--property=ExitType=cgroup",
            "--property=KillMode=control-group","--property=Restart=always",
            "--property=RestartSec=15","--property=RuntimeMaxSec=1200",
            "--property=User="+pwd.getpwuid(os.getuid()).pw_name,
            "--property=WorkingDirectory="+str(self.root/"home"),
            *env_args,str(self.installation/"ibgateway"))
        for prop,wanted in (("ExitType","cgroup"),("KillMode","control-group"),("Restart","always")):
            harness.check(run("systemctl","show","--property="+prop,"--value",self.unit)==wanted,
                          "Candidate systemd policy not active")
        harness.stage("paper_candidate_service_policy_verified")

    def report_operator_zone(self):
        path=self.root/"home"/".rad-paper-operator-zone"
        if getattr(self,"operator_reported",False) or not path.is_file() or path.is_symlink():
            return
        if path.stat().st_size>64:raise RuntimeError("Invalid operator timezone marker")
        result=path.read_text()
        if result not in {"options_unidentified","zone_unidentified","paper_mode_unverified","login_window_changed",
                          "options_collapse_unidentified","operator_matches_jvm","operator_differs_jvm"}:
            raise RuntimeError("Invalid operator timezone category")
        print(json.dumps({"paper_operator_timezone":result}),flush=True)
        self.operator_reported=True

    def report_layout(self):
        path=self.root/"home"/".rad-paper-timer-layout"
        if self.layout_reported or not path.is_file() or path.is_symlink():
            return
        raw=path.read_text()
        if len(raw)>16 or not re.fullmatch(r"[0-9]{1,2}(,[0-9]{1,2}){3}",raw):
            raise RuntimeError("Invalid Paper timer layout counters")
        values=list(map(int,raw.split(",")))
        if any(value>64 for value in values):
            raise RuntimeError("Paper timer counter out of bounds")
        print(json.dumps({"paper_timer_layout":dict(zip(("date_spinners","number_spinners","time_fields","meridiem"),values))}),flush=True)
        self.layout_reported=True

    def listener(self,port):
        if port not in (4001,4002):raise ValueError("Unexpected fixed test listener")
        return bool(run("ss","-H","-ltn","sport = :"+str(port)))

    def paper_listener_owner(self):
        # Only the fixed isolated test port; don't emit output, PID or process
        # name. Accept one listener PID only if it belongs to this transient unit.
        output=run("ss","-H","-ltnp","sport = :4002")
        pids=set(re.findall(r"\bpid=([1-9][0-9]*)\b",output))
        if len(pids)!=1:return None
        pid=next(iter(pids))
        path=Path("/sys/fs/cgroup/system.slice")/(self.unit+".service")/"cgroup.procs"
        try:
            if pid not in path.read_text().splitlines():return None
            # Kernel start tick disambiguates PID reuse; no process arguments.
            rest=Path("/proc")/pid/"stat"
            fields=rest.read_text().rsplit(")",1)[-1].split()
            tick=fields[19] # /proc stat field 22 (starttime)
            return (pid,tick) if tick.isdecimal() else None
        except (OSError,IndexError):
            return None

    def stopped(self):
        # Transient units can disappear completely after successful stop.
        # systemd considers a failed unit non-running, but require the exact
        # unit cgroup to be empty and no broker listeners to remain.
        state=subprocess.run(["systemctl","is-active",self.unit],capture_output=True,text=True,timeout=5)
        category=state.stdout.strip()
        if category not in {"inactive","unknown","failed","deactivating","active","activating"}:
            category="unclassified"
        events=Path("/sys/fs/cgroup/system.slice")/(self.unit+".service")/"cgroup.events"
        try:
            empty="populated 0" in events.read_text().splitlines()
        except FileNotFoundError:
            empty=True
        print(json.dumps({"paper_candidate_stop_state":category,"cgroup_empty":empty}),flush=True)
        return state.returncode!=0 and category in {"inactive","unknown","failed"} and empty and not self.listener(4002) and not self.listener(4001)

    def close(self):
        try:
            if self.unit_started:
                run("sudo","systemctl","stop",self.unit)
                # Observe beyond the configured automatic restart delay.
                time.sleep(17)
                harness.check(self.stopped(),"Candidate test unit did not stop without a replacement")
                self.unit_started=False
                harness.stage("paper_candidate_service_stopped")
        finally:
            try:
                self.report_operator_zone()
                self.report_layout()
            finally:
                super().close()

ORIGINAL_BROWSER=harness.run_browser

def timed_browser(origin,owner,credentials,runtime,targets,manual=False):
    ORIGINAL_BROWSER(origin,owner,credentials,runtime,targets,manual)
    if not runtime.timed:return
    from rad.account_identity import paper_account_id
    zone=runtime.root/"home"/".rad-paper-operator-zone"
    harness.check(zone.is_file() and not zone.is_symlink() and zone.stat().st_size<=64 and
                  zone.read_text() in {"operator_matches_jvm","operator_differs_jvm"},"Operator timezone not verified")
    print(json.dumps({"paper_operator_timezone":zone.read_text()}),flush=True)
    marker=runtime.root/"home"/".rad-paper-timer-verified"
    harness.check(marker.is_file() and not marker.is_symlink() and marker.read_text() in {"verified_utc","verified_non_utc"},
                  "Native Paper timer was not re-read")
    print(json.dumps({"paper_timer_jvm_timezone":"utc" if marker.read_text()=="verified_utc" else "non_utc"}),flush=True)
    broker=targets[-1].engine.broker
    account=broker.history_identity()
    harness.check(account is not None and paper_account_id(account),"Paper account identity not verified")
    # Check only the known local listener; no additional credentials, order
    # writes or active probing while the native restart is in progress.
    harness.check(runtime.listener(4002) and not runtime.listener(4001),
                  "Expected Paper listener unavailable before timer")
    initial=run("systemctl","show","--property=NRestarts","--value",runtime.unit)
    harness.stage("paper_native_timer_re_read_verified")
    initial_owner=runtime.paper_listener_owner()
    print(json.dumps({"paper_listener_owner_verifiable":initial_owner is not None}),flush=True)
    deadline=time.monotonic()+900
    stopped=False
    while time.monotonic()<deadline:
        harness.check(not runtime.listener(4001),"Unexpected Live listener in Paper test")
        listening=runtime.listener(4002)
        if not listening and not stopped:
            stopped=True
            harness.stage("paper_native_timer_listener_closed")
        if listening:
            observed_owner=runtime.paper_listener_owner()
            if initial_owner is not None and observed_owner is not None and observed_owner!=initial_owner:
                harness.stage("paper_native_timer_listener_owner_changed")
                break
            if stopped:
                harness.stage("paper_native_timer_listener_reopened")
                break
        time.sleep(.5)
    else:raise RuntimeError("Native Paper timed listener recovery not observed")
    harness.check(run("systemctl","show","--property=NRestarts","--value",runtime.unit)==initial,
                  "Systemd launched a new service instead of native handoff")
    # Same pinned resident; actual read-only API confirms authentication.
    # No credential replay: original acceptance submitted exactly once.
    for _ in range(8):
        try:
            result=broker.snapshot()
            if result.get("authenticated") is True and broker.history_identity()==account:
                harness.stage("paper_native_timer_same_account_recovered")
                return
        except Exception:
            pass # Expected bounded restart-period failures; no raw error output.
        time.sleep(5)
    raise RuntimeError("Paper timed restart could not restore authenticated API")

if __name__=="__main__":
    harness.LocalRuntime=IsolatedServiceRuntime
    harness.run_browser=timed_browser
    harness.main()
