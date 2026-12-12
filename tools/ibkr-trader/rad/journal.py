"""Minimal durable submission fence. Broker orders/fills remain the sole ledger."""
import copy
import json
import os
from pathlib import Path
import tempfile
from .risk import Rejected


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.data = {"halted": True, "requests": {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
            if not isinstance(self.data.get("requests"), dict) or type(self.data.get("halted")) is not bool:
                raise Rejected("恢复文件损坏，禁止启动")
        # A restart ALWAYS halts. A pending submission is never silently replayed.
        self.data["halted"] = True
        self.save(self.data)

    def save(self, data):
        data = copy.deepcopy(data)
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".pending-")
        try:
            with os.fdopen(fd, "w") as output:
                json.dump(data, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(name, self.path)
            directory = os.open(self.path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            self.data = data
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def halt(self, value=True):
        data = copy.deepcopy(self.data)
        data["halted"] = value
        self.save(data)

    def put(self, key, value):
        data = copy.deepcopy(self.data)
        data["requests"][key] = value
        self.save(data)

    def unresolved(self):
        return any(x["state"] in ("pending", "unknown", "warning") or
                   (x["state"] == "accepted" and not x.get("reconciled")) for x in self.data["requests"].values())
