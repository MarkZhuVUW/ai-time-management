"""Root-only disposable CI loopback proxy: TLS stays end-to-end over forced SSH."""
import json
import os
from pathlib import Path
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading

# Invoke with Python -I and import only the reviewed adjacent helper.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ssh_transport import private_target, proxy_options


def ssh_command(root, payload):
    host, jump = private_target(payload["host"], payload.get("jump"))
    key, known = root/"deploy", root/"known_hosts"
    for path, value in ((key,payload["key"]),(known,payload["known"])):
        path.write_text(value.rstrip()+"\n");path.chmod(0o600)
    options = proxy_options(root,host,jump,key,known,payload["key"])
    return ["/usr/bin/ssh",*options,"-T","-i",str(key),
            "-o","BatchMode=yes","-o","IdentitiesOnly=yes",
            "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),
            "-o","ConnectTimeout=15","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=2",
            "rad-check@"+host,"rad-https-check"]


class Proxy(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, command, address=("127.0.0.1",443)):
        self.command = command
        self.slots = threading.BoundedSemaphore(12)
        self.children = set()
        self.lock = threading.Lock()
        super().__init__(address, Handler)

    def server_close(self):
        with self.lock:
            for child in list(self.children):
                child.terminate()
        super().server_close()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.slots.acquire(blocking=False):
            return
        try:
            with subprocess.Popen(self.server.command, stdin=self.request, stdout=self.request,
                                  stderr=subprocess.DEVNULL) as child:
                with self.server.lock:
                    self.server.children.add(child)
                try:
                    child.wait(timeout=180)
                except subprocess.TimeoutExpired:
                    child.kill()
                finally:
                    with self.server.lock:
                        self.server.children.discard(child)
        finally:
            self.server.slots.release()


def main():
    if os.geteuid() != 0:
        raise PermissionError("Run only on the disposable CI runner")
    payload = json.load(sys.stdin)
    # SSH private key files remain inside a root-owned mode-0700 temporary
    # directory. The unprivileged browser receives neither key nor operator env.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with tempfile.TemporaryDirectory(prefix="rad-ci-https-") as folder:
        with Proxy(ssh_command(Path(folder),payload)) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
