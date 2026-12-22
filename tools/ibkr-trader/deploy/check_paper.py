"""Release gate: the same revision must pass actual isolated Paper acceptance."""
import json
import os
import re
import subprocess
import time


def api(path):
    return json.loads(subprocess.check_output(["gh","api",path],text=True))


def check(repository,revision,read=api,wait_seconds=0):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repository) or not re.fullmatch(r"[a-f0-9]{40}",revision):
        raise ValueError("Invalid release identity")
    base="repos/"+repository+"/actions"
    deadline=time.monotonic()+wait_seconds
    while True:
        data=read(base+"/workflows/rad-paper-acceptance.yml/runs?head_sha="+revision+"&per_page=30")
        active=False
        for run in data.get("workflow_runs",[]):
            if (run.get("head_sha")!=revision or run.get("event") not in {"workflow_dispatch","push"}
                    or run.get("head_branch")!="master"):
                continue
            if run.get("status") in {"queued","in_progress","waiting","requested","pending"}:
                active=True
            if run.get("conclusion")!="success":continue
            jobs=read(base+"/runs/"+str(run["id"])+"/jobs").get("jobs",[])
            paper=[j for j in jobs if j.get("name")=="paper" and j.get("conclusion")=="success"]
            if len(paper)==1 and any(s.get("name")=="Fresh authenticated Paper browser acceptance (no order writes)"
                                    and s.get("conclusion")=="success" for s in paper[0].get("steps",[])):
                return True
        # Push events can take a few seconds to appear. Wait only a bounded
        # interval; never dispatch an order, retry a trade, or waive the gate.
        if time.monotonic()>=deadline or (not active and data.get("workflow_runs")):break
        time.sleep(min(10,max(0,deadline-time.monotonic())))
    raise RuntimeError("Manual trade release requires successful credentialed Paper acceptance on this revision")


if __name__=="__main__":
    check(os.environ["REPOSITORY"],os.environ["RELEASE_SHA"],wait_seconds=180)
    print("Exact revision has verified Paper acceptance")
