"""Test-only candidate service policy on a disposable Paper acceptance VM.

This is not a production deployment, and it does not trigger the timed restart.
It verifies ordinary Paper login and no-write acceptance inside the candidate
service, and a deliberate service stop. A later timer test must verify native
session recovery without a second login.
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
        # Only explicitly enumerated desktop variables; no login credential or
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

    def close(self):
        try:
            if self.unit_started:
                run("sudo","systemctl","stop",self.unit)
                time.sleep(1)
                state=subprocess.run(["systemctl","is-active",self.unit],capture_output=True,text=True,timeout=5)
                harness.check(state.returncode!=0 and state.stdout.strip() in {"inactive","unknown"},
                              "Candidate test unit did not stop")
                self.unit_started=False
                harness.stage("paper_candidate_service_stopped")
        finally:
            try:
                self.report_layout()
            finally:
                super().close()

if __name__=="__main__":
    harness.LocalRuntime=IsolatedServiceRuntime
    harness.main()
