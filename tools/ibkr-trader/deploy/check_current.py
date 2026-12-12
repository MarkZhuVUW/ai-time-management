"""Require the tested project/workflow to match master, allowing unrelated commits."""
import json
import os
import re
import subprocess


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", path], text=True))


def check(repository, tested, read=api):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not re.fullmatch(r"[0-9a-f]{40}", tested):
        raise ValueError("Expected repository and tested commit")
    base = "repos/" + repository
    current = read(base + "/git/ref/heads/master")["object"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", current):
        raise ValueError("Invalid current commit")
    if current == tested:
        return current
    states = []
    for revision in (tested, current):
        entries = read(base + "/contents/tools?ref=" + revision)
        matches = [e["sha"] for e in entries if e["name"] == "ibkr-trader" and e["type"] == "dir"]
        workflow = read(base + "/contents/.github/workflows/rad-trader-ci.yml?ref=" + revision)["sha"]
        if len(matches) != 1 or not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in matches + [workflow]):
            raise ValueError("Project/workflow identity cannot be verified")
        states.append((matches[0], workflow))
    if states[0] != states[1]:
        raise RuntimeError("A newer Rad Trader source/workflow exists; run its tested deployment")
    return current


if __name__ == "__main__":
    check(os.environ["REPOSITORY"], os.environ["RELEASE_SHA"])
    print("Master contains the tested Rad Trader project and workflow")
