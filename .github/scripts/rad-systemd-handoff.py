"""Synthetic systemd restart hand-off regression; never starts a broker."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import time
import uuid

def child(root):
    (root / "child_started").touch()
    time.sleep(3)
    (root / "child_survived").touch()
    time.sleep(15)

def parent(root):
    with (root / "launches").open("a") as log:
        log.write("launch\n")
    # Only the first invocation forks a replacement; subsequent fresh starts
    # deliberately do not restore prior state.
    if len((root / "launches").read_text().splitlines()) == 1:
        subprocess.Popen([sys.executable, __file__, "child", str(root)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if (root / "child_started").exists():
                return
            time.sleep(.1)
        raise RuntimeError("Synthetic child never became ready")
    time.sleep(20)

def call(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=20).stdout.strip()

def probe(root, exit_type):
    case = root / exit_type
    case.mkdir()
    unit = "rad-handoff-test-" + uuid.uuid4().hex
    # The job is an ephemeral GitHub hosted VM, not an Oracle or broker host.
    # Only this newly generated test unit is started, stopped, and inspected.
    try:
        call("sudo", "systemd-run", "--unit=" + unit,
             "--property=Type=simple", "--property=ExitType=" + exit_type,
             "--property=KillMode=control-group", "--property=Restart=always",
             "--property=RestartSec=1s", "--property=RuntimeMaxSec=25s",
             "--property=User=" + pwd.getpwuid(os.getuid()).pw_name,
             sys.executable, str(Path(__file__).resolve()), "parent", str(case))
        for _ in range(50):
            if (case / "child_started").exists():
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Synthetic start not observed")
        # Observe after the expected hand-off and old policy's restart delay.
        time.sleep(5)
        launches = len((case / "launches").read_text().splitlines())
        survives = (case / "child_survived").exists()
        assert call("systemctl", "show", "--property=ActiveState", "--value", unit) == "active"
        assert (launches, survives) == ((2, False) if exit_type == "main" else (1, True))
        print(json.dumps({"synthetic_exit_type": exit_type, "launches": launches,
                          "replacement_survived": survives}), flush=True)
    finally:
        call("sudo", "systemctl", "stop", unit)
        # Explicit stop must not trigger automatic restarts.
        time.sleep(2)
        state = subprocess.run(["systemctl", "is-active", unit], capture_output=True,
                               text=True, timeout=5)
        assert state.stdout.strip() in {"inactive", "unknown"} and state.returncode != 0

def main():
    if len(sys.argv) == 3 and sys.argv[1] in {"parent", "child"}:
        (parent if sys.argv[1] == "parent" else child)(Path(sys.argv[2]))
        return
    assert len(sys.argv) == 1
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert Path("/proc/1/comm").read_text().strip() == "systemd"
    version = int(call("systemctl", "--version").split()[1])
    assert version >= 250
    with tempfile.TemporaryDirectory(prefix="rad-synthetic-", dir=os.environ["RUNNER_TEMP"]) as folder:
        probe(Path(folder), "main")
        probe(Path(folder), "cgroup")
    print("SYNTHETIC_SYSTEMD_HANDOFF_PASS", flush=True)

if __name__ == "__main__":
    main()
