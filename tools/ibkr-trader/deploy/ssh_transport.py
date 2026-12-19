"""Pinned SSH through the existing Rad ingress; no broker or public ports."""
import ipaddress
import os
from pathlib import Path
import sys

TAILNET = ipaddress.ip_network("100.64.0.0/10")
PRIVATE_V4 = tuple(ipaddress.ip_network(value) for value in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def private_target(host, jump=None):
    target = ipaddress.IPv4Address(host)
    if jump:
        gateway = ipaddress.IPv4Address(jump)
        if gateway not in TAILNET or not any(target in network for network in PRIVATE_V4):
            raise ValueError("Expected private ARM target and pinned tailnet ingress")
        if target == gateway:
            raise ValueError("Target and ingress must differ")
        return str(target), str(gateway)
    if target not in TAILNET:
        raise ValueError("Expected pinned private host")
    return str(target), None


def quoted_path(path):
    text = str(Path(path).resolve())
    if any(character in text for character in "\r\n\x00%"):
        raise ValueError("Invalid SSH configuration path")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def proxy_options(folder, host, jump, operator, known, deploy_key=None):
    """The ingress key can forward only to the selected ARM SSH listener.

    The target operator key is never used to authenticate the ingress account.
    Known-host entries for both servers remain mandatory.
    """
    host, jump = private_target(host, jump)
    if jump is None:
        return []
    if deploy_key is None:
        raise ValueError("A separate forced-deploy key is required for ingress")
    folder = Path(folder)
    key = folder / "jump-key"
    if key.exists() or key.is_symlink():
        raise ValueError("Refuse existing ingress key file")
    descriptor = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(deploy_key.rstrip() + "\n")
    config = folder / "ssh-config"
    if config.exists() or config.is_symlink():
        raise ValueError("Refuse existing SSH config")
    text = (
        "Host rad-ci-ingress\n"
        "  HostName " + jump + "\n"
        "  User rad-jump\n"
        "  IdentityFile " + quoted_path(key) + "\n"
        "  IdentitiesOnly yes\n"
        "  BatchMode yes\n"
        "  StrictHostKeyChecking yes\n"
        "  UserKnownHostsFile " + quoted_path(known) + "\n"
        "  ConnectTimeout 15\n"
        "Host " + host + "\n"
        "  ProxyJump rad-ci-ingress\n"
        "  IdentityFile " + quoted_path(operator) + "\n"
        "  IdentitiesOnly yes\n"
        "  BatchMode yes\n"
        "  StrictHostKeyChecking yes\n"
        "  UserKnownHostsFile " + quoted_path(known) + "\n"
    )
    descriptor = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(text)
    return ["-F", str(config)]


def write_ci_proxy(folder):
    root = Path(folder)
    proxy_options(root, os.environ["RAD_DEPLOY_HOST"], os.environ["RAD_DEPLOY_JUMP_HOST"],
                  root / "key", root / "known_hosts", os.environ["RAD_DEPLOY_SSH_KEY"])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Pass the private temporary SSH directory")
    write_ci_proxy(sys.argv[1])
