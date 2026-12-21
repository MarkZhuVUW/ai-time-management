"""Classify changes since the last successful verified master workflow."""
import json
import os
import re
import subprocess

PROJECT = "tools/ibkr-trader/"
WORKFLOW = ".github/workflows/rad-trader-ci.yml"


def classify(paths):
    frontend = backend = shared = release = controller = bridge = False
    for path in paths:
        if path == WORKFLOW:
            shared = release = True
            continue
        if not path.startswith(PROJECT):
            continue
        name = path[len(PROJECT):]
        if name.startswith("deploy/gateway-login/src/"):
            bridge = True
        if name in {"deploy/activate_broker_only.py", "deploy/tenant_supervisor.py", "deploy/bootstrap_tenants.py"}:
            controller = True
        if name in {"README.md", "PROGRESS.md", "ROADMAP.md", "TRADING_STRATEGIES_ROADMAP.md", "AGENTS.md", "deploy/README.md", ".gitignore"}:
            continue
        if name.startswith("site/"):
            frontend = release = True
        elif name.startswith("rad/"):
            backend = release = True
            if name == "rad/gateway_login.py":
                shared = True
        elif name == "package.json" or name.endswith(".test.mjs") or name in {
            "tests/browser.py", "tests/native_login_browser.py", "tests/gateway_browser.py", "tests/history_browser.py", "tests/tenant_browser.py"
        }:
            frontend = True
        elif name.startswith("tests/") and name not in {"tests/fakes.py", "tests/live_gateway.py"}:
            backend = True
        else:
            # Deployment, Java bridge, dependencies and unknown files fail closed.
            shared = release = True
    if shared:
        frontend = backend = True
    return {"frontend": frontend, "backend": backend, "shared": shared,
            "verify": frontend or backend, "release": release, "controller": controller, "bridge": bridge}


def full():
    return classify([WORKFLOW])


def git(*args):
    return subprocess.check_output(["git", *args])


def baseline(event, ref, repository, data):
    if event == "pull_request":
        return data["pull_request"]["base"]["sha"]
    if ref != "refs/heads/master":
        return data.get("before", "")
    runs = json.loads(subprocess.check_output([
        "gh", "api", "--method", "GET",
        f"repos/{repository}/actions/workflows/rad-trader-ci.yml/runs",
        "-f", "branch=master", "-f", "status=success", "-f", "per_page=30"
    ], text=True))["workflow_runs"]
    eligible = [run for run in runs if run["event"] in {"push", "schedule", "workflow_dispatch"}
                and run["head_branch"] == "master" and run["conclusion"] == "success"]
    return max(eligible, key=lambda run: run["run_number"])["head_sha"] if eligible else ""


def detect(event, ref, repository, data):
    if event == "workflow_dispatch":
        return full()
    try:
        base = baseline(event, ref, repository, data)
        if not re.fullmatch(r"[0-9a-f]{40}", base) or base == "0" * 40:
            return full()
        subprocess.run(["git", "fetch", "--no-tags", "--depth=1", "origin", base],
                       check=True, stdout=subprocess.DEVNULL)
        paths = git("diff", "--name-only", "-z", "--no-renames", base, "HEAD",
                    "--", PROJECT, WORKFLOW).decode().split("\0")
        return classify(filter(None, paths))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return full()


if __name__ == "__main__":
    with open(os.environ["GITHUB_EVENT_PATH"]) as stream:
        data = json.load(stream)
    scope = detect(os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REF"],
                   os.environ["GITHUB_REPOSITORY"], data)
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for name, value in scope.items():
            print(f"{name}={str(value).lower()}", file=stream)
    print(json.dumps(scope, sort_keys=True))
