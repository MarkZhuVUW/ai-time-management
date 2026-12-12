"""Opt-in external acceptance for an initial, completely unused real gateway."""
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile

def verify_external(connection,root,destination,token,revision,address):
    if not re.fullmatch("[a-f0-9]{40}",revision):raise RuntimeError("Exact acceptance revision required")
    lease=secrets.token_hex(16)
    server=connection.run("sudo -n /usr/bin/wg show wg0 public-key").decode().strip()
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}=",server):raise RuntimeError("Gateway identity unavailable")
    connection.run("umask 077; cat > "+destination+"/external_server.py",input=(root/"deploy/external_server.py").read_bytes())
    root_command="sudo -n /usr/bin/python3 -B "+destination+"/external_server.py "
    forward=None
    with tempfile.TemporaryFile() as forwarding_log:
        try:
            prepared=json.loads(connection.run(root_command+"prepare --revision "+revision+" --lease "+lease,timeout=90))
            if not prepared.get("prepared"):raise RuntimeError("Empty-gateway staging refused")
            with socket.socket() as test:test.bind(("127.0.0.1",8788))
            forward=subprocess.Popen([*connection.args[:-1],"-N","-o","ExitOnForwardFailure=yes","-o","ServerAliveInterval=15",
                "-L","127.0.0.1:8788:127.0.0.1:8788",connection.args[-1]],stdout=subprocess.DEVNULL,stderr=forwarding_log)
            env={**os.environ,"VPN_LIVE_ADMIN_TOKEN":token,"VPN_LIVE_REVISION":revision,"VPN_LIVE_PUBLIC_IP":address,
                "VPN_LIVE_SERVER_KEY":server,"PLAYWRIGHT_BROWSERS_PATH":os.environ.get("PLAYWRIGHT_BROWSERS_PATH",str(Path.home()/".cache/ms-playwright"))}
            result=subprocess.run(["node","tests/external_gateway.cjs"],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=150)
            if result.returncode:
                failed=re.search(rb"VPN_OUTSIDE_CHECK_FAILED ([a-z0-9_-]{1,80})",result.stderr)
                raise RuntimeError("Actual external connected-browser acceptance failed at "+(failed.group(1).decode() if failed else "unknown-checker-error"))
            evidence=json.loads((root/"test-results/external-gateway.json").read_text())
            if evidence.get("revision")!=revision or evidence.get("verified_egress")!=address or [(r.get("id"),r.get("status")) for r in evidence.get("results",[])]!=[("OUTSIDE-01","passed"),("OUTSIDE-02","passed"),("OUTSIDE-03","passed")]:
                raise RuntimeError("External acceptance report incomplete")
            connection.run("sudo -n sh -c 'umask 077; cat > /etc/vpn/external-acceptance-result.json'",input=json.dumps(evidence).encode())
        finally:
            if forward:
                forward.terminate()
                try:forward.wait(timeout=5)
                except subprocess.TimeoutExpired:forward.kill();forward.wait(timeout=5)
            cleaned=json.loads(connection.run(root_command+"cleanup --revision "+revision+" --lease "+lease,timeout=90))
            if cleaned.get("cleaned") and not cleaned.get("production_resumed"):raise RuntimeError("Production gateway did not resume after acceptance")
    return evidence
