"""Release gate: the same revision must pass actual isolated Paper acceptance."""
import json
import os
import re
import subprocess


def api(path):
    return json.loads(subprocess.check_output(["gh","api",path],text=True))


def check(repository,revision,read=api):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repository) or not re.fullmatch(r"[a-f0-9]{40}",revision):
        raise ValueError("Invalid release identity")
    base="repos/"+repository+"/actions"
    data=read(base+"/workflows/rad-paper-acceptance.yml/runs?head_sha="+revision+"&event=workflow_dispatch&status=success&per_page=20")
    for run in data.get("workflow_runs",[]):
        if (run.get("head_sha")!=revision or run.get("conclusion")!="success"
                or run.get("event")!="workflow_dispatch" or run.get("head_branch")!="master"):
            continue
        jobs=read(base+"/runs/"+str(run["id"])+"/jobs").get("jobs",[])
        paper=[j for j in jobs if j.get("name")=="paper" and j.get("conclusion")=="success"]
        if len(paper)==1 and any(s.get("name")=="Fresh authenticated Paper browser acceptance (no order writes)"
                                and s.get("conclusion")=="success" for s in paper[0].get("steps",[])):
            return True
    raise RuntimeError("Manual trade release requires successful credentialed Paper acceptance on this revision")


if __name__=="__main__":
    check(os.environ["REPOSITORY"],os.environ["RELEASE_SHA"])
    print("Exact revision has verified Paper acceptance")
