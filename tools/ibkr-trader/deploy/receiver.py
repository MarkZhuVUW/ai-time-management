#!/usr/bin/python3
"""Root-owned, forced SSH receiver. Only the service user executes release code."""
import ast
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

BASE = Path("/opt/rad-trader")
LIMIT = 8 * 1024 * 1024
HEALTH_ORIGIN = "http://127.0.0.1:8787"
STATIC = {"site/index.html", "site/app.js", "site/model.js", "site/style.css",
          "site/icon.svg", "site/manifest.webmanifest"}
OPTIONAL_STATIC = {"site/gateway.html", "site/gateway.js", "site/gateway.css", "site/gateway-input.js"}


class DeploymentError(Exception):
    pass


def unpack(raw):
    if len(raw) > LIMIT:
        raise DeploymentError("Archive exceeds size limit")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
            expanded = compressed.read(LIMIT + 1)
        if len(expanded) > LIMIT:
            raise DeploymentError("Expanded archive exceeds size limit")
        files = {}
        with tarfile.open(fileobj=io.BytesIO(expanded), mode="r:") as archive:
            for member in archive:
                name = member.name
                allowed = (name == "release.json" or name in STATIC | OPTIONAL_STATIC or
                           re.fullmatch(r"rad/[a-z_]+[.]py", name))
                if (not allowed or not member.isfile() or member.issparse() or
                        name in files or len(files) >= 64 or member.size > LIMIT):
                    raise DeploymentError("Invalid release member")
                files[name] = archive.extractfile(member).read()
        manifest = json.loads(files.pop("release.json"))
        revision = manifest["revision"]
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise DeploymentError("Invalid revision")
        if not (STATIC | {"rad/__init__.py", "rad/server.py"}) <= files.keys():
            raise DeploymentError("Incomplete runtime")
        # Gateway login assets are all-or-none (old rollback releases have
        # none): a partial set would deploy a broken IBKR login page.
        gateway = OPTIONAL_STATIC & files.keys()
        if gateway and gateway != OPTIONAL_STATIC:
            raise DeploymentError("Incomplete gateway assets")
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        if hashes != manifest["files"]:
            raise DeploymentError("Release checksum mismatch")
        for name, data in files.items():
            if name.endswith(".py"):
                ast.parse(data, filename=name)
        return revision, files, manifest
    except DeploymentError:
        raise
    except (OSError, EOFError, ValueError, KeyError, TypeError, SyntaxError, tarfile.TarError):
        raise DeploymentError("Malformed release") from None


def switch(target, name="current"):
    temporary = BASE / (name + ".next")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    os.replace(temporary, BASE / name)


def restart():
    subprocess.run(["/usr/bin/systemctl", "restart", "rad-trader.service"],
                   check=True, timeout=45, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def live_static_supported():
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(HEALTH_ORIGIN + "/health", timeout=2) as response:
            info = json.loads(response.read(4096))
        return info.get("service") == "rad-trader" and info.get("live_static") is True
    except (OSError, ValueError):
        return False


def same_backend(old, files):
    if not old:
        return False
    try:
        existing = {p.relative_to(old).as_posix(): p.read_bytes() for p in (old / "rad").glob("*.py")}
        incoming = {name: data for name, data in files.items() if name.startswith("rad/")}
        return existing == incoming and bool(incoming)
    except OSError:
        return False


def healthy(files):
    # Disable proxy environment inheritance for the loopback health check.
    opener = build_opener(ProxyHandler({}))
    # Verify every public static asset, including CSS-only releases.
    expected = {"/" if name == "site/index.html" else "/" + name.removeprefix("site/"):
                hashlib.sha256(data).hexdigest() for name, data in files.items() if name in STATIC | OPTIONAL_STATIC}
    for _ in range(20):
        try:
            with opener.open(HEALTH_ORIGIN + "/health", timeout=2) as response:
                info = json.loads(response.read(4096))
            actual = {}
            for path in expected:
                with opener.open(HEALTH_ORIGIN + path, timeout=2) as response:
                    actual[path] = hashlib.sha256(response.read(LIMIT)).hexdigest()
            if info.get("service") == "rad-trader" and actual == expected:
                subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", "rad-trader.service"],
                               check=True, timeout=5)
                return True
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    return False


def deploy(raw):
    revision, files, manifest = unpack(raw)
    releases = BASE / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    old = (BASE / "current").resolve(strict=True) if (BASE / "current").is_symlink() else None
    if old and (old.parent != releases.resolve() or not old.is_dir()):
        raise DeploymentError("Current release is outside the release directory")
    destination = releases / revision
    if destination.is_symlink():
        raise DeploymentError("Release directory cannot be a symlink")
    if destination.exists():
        # A rerun may restart the same immutable release, but never replace it.
        expected = {**files, "release.json": json.dumps(manifest, sort_keys=True).encode()}
        actual_names = {p.relative_to(destination).as_posix()
                        for p in destination.rglob("*") if p.is_file()}
        if actual_names != expected.keys() or any(
                (destination / name).is_symlink() or
                (destination / name).read_bytes() != data for name, data in expected.items()):
            raise DeploymentError("Existing release differs from artifact")
    else:
        stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=releases))
        try:
            for name, data in files.items():
                target = stage / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(data)
                target.chmod(0o644)
            (stage / "release.json").write_text(json.dumps(manifest, sort_keys=True))
            (stage / "release.json").chmod(0o644)
            stage.chmod(0o755)
            for directory in (stage / "rad", stage / "site"):
                directory.chmod(0o755)
            os.replace(stage, destination)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    if old and old != destination:
        switch(old, "previous")
    restart_required = not (same_backend(old, files) and live_static_supported())
    activated = False
    try:
        switch(destination)
        activated = True
        if restart_required:
            restart()
        if not healthy(files):
            raise DeploymentError("Health check failed")
    except (Exception, KeyboardInterrupt):
        if activated:
            if old:
                switch(old)
                try:
                    if restart_required:
                        restart()
                except Exception:
                    print("ROLLBACK RESTART FAILED: operator action required", file=sys.stderr)
            else:
                (BASE / "current").unlink(missing_ok=True)
                subprocess.run(["/usr/bin/systemctl", "stop", "rad-trader.service"],
                               timeout=30, check=False, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            print("Deployment failed; restored previous release pointer", file=sys.stderr)
        raise DeploymentError("Release activation failed") from None
    print("Deployed " + revision + (" (backend restarted)" if restart_required else " (static-only, backend preserved)"))


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise DeploymentError("Receiver requires root and no arguments")
    if not Path("/etc/rad-trader.env").is_file() or not Path("/var/lib/rad-trader/config.json").is_file():
        raise DeploymentError("Private host configuration is missing")
    def interrupted(*_):
        raise DeploymentError("Deployment interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    # Independent of GitHub concurrency; also excludes manual deployments.
    with open("/run/lock/rad-trader-deploy.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy(sys.stdin.buffer.read(LIMIT + 1))


if __name__ == "__main__":
    try:
        main()
    except (DeploymentError, OSError, subprocess.SubprocessError):
        print("Rad Trader deployment failed; inspect private host status", file=sys.stderr)
        sys.exit(1)

