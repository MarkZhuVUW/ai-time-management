"""Validate public keys and render deterministic, non-secret cloud-init."""
import base64
import binascii
import json
from pathlib import Path

def peer_key(value):
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Invalid WireGuard public key") from None
    if len(decoded) != 32 or not any(decoded) or base64.b64encode(decoded).decode() != value:
        raise ValueError("Invalid WireGuard public key")
    return value

def admin_key(value):
    parts = value.split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519" or "\n" in value or "\r" in value:
        raise ValueError("Invalid Ed25519 SSH public key")
    try:
        raw = base64.b64decode(parts[1], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Invalid Ed25519 SSH public key") from None
    if len(raw) != 51 or raw[:19] != b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20":
        raise ValueError("Invalid Ed25519 SSH public key")
    return " ".join(parts[:2])

def render(peer):
    peer = peer_key(peer) if peer else None
    shell = Path(__file__).with_name("server.sh").read_text()
    return "#cloud-config\n" + json.dumps({
        "ssh_pwauth": False, "disable_root": True,
        "write_files": [
            {"path": "/usr/local/sbin/vpn-bootstrap", "owner": "root:root",
             "permissions": "0700", "content": shell},
            {"path": "/etc/ssh/sshd_config.d/80-vpn.conf", "permissions": "0644",
             "content": "PasswordAuthentication no\nPermitRootLogin no\nX11Forwarding no\n"}
        ],
        "runcmd": [["systemctl", "reload", "ssh"], ["/usr/local/sbin/vpn-bootstrap", peer or "UNENROLLED"]]
    }) + "\n"
