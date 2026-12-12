"""Enroll the existing pinned Oracle host into the owner-approved private network.

An SSH rule for this runner's /32 is attached only to the host VNIC, and removed
in finally plus the workflow cleanup step. App/broker ports are never opened.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

import oci
from oracle import configuration, listing, save_secret

STATE = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "rad-network-bootstrap-state.json"

REMOTE = r'''
import ipaddress, json, os, pathlib, shutil, subprocess, urllib.request
data = json.loads(__DATA__)
assert os.geteuid() == 0
def run(args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300).stdout
if not shutil.which("tailscale"):
    for source, target in [
        ("https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg", "/usr/share/keyrings/tailscale-archive-keyring.gpg"),
        ("https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list", "/etc/apt/sources.list.d/tailscale.list")]:
        urllib.request.urlretrieve(source, target)
        pathlib.Path(target).chmod(0o644)
    run(["apt-get", "update", "-qq"])
    run(["apt-get", "install", "-y", "--no-install-recommends", "tailscale"])
run(["systemctl", "enable", "--now", "tailscaled"])
status = json.loads(run(["tailscale", "status", "--json"]))
if status.get("BackendState") != "Running":
    key = pathlib.Path("/run/rad-trader-enroll.key")
    descriptor = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as stream: stream.write(data["key"])
    try:
        run(["tailscale", "up", "--auth-key=file:" + str(key), "--hostname=rad-trader",
             "--advertise-tags=tag:rad-server", "--ssh=false", "--accept-routes=false", "--accept-dns=false"])
    finally:
        key.unlink(missing_ok=True)
    status = json.loads(run(["tailscale", "status", "--json"]))
own = status.get("Self", {})
domain = own.get("DNSName", "").rstrip(".")
if status.get("BackendState") != "Running" or own.get("Tags") != ["tag:rad-server"]:
    raise RuntimeError("Private node is not running with the expected server tag")
if not domain.endswith("." + data["suffix"]) or domain.split(".")[0] != "rad-trader":
    raise RuntimeError("Private node does not belong to the expected tailnet")
addresses = [ip for ip in own.get("TailscaleIPs", []) if ipaddress.ip_address(ip).version == 4]
if len(addresses) != 1 or ipaddress.ip_address(addresses[0]) not in ipaddress.ip_network("100.64.0.0/10"):
    raise RuntimeError("Private address failed validation")
run(["tailscale", "serve", "--bg", "--https=443", "http://127.0.0.1:8787"])
print(json.dumps({"private_ip": addresses[0], "private_origin": "https://" + domain}))
'''


def runner_cidr(text):
    address = ipaddress.ip_address(text.strip())
    if address.version != 4 or not address.is_global:
        raise ValueError("Runner did not return a global IPv4 address")
    return str(address) + "/32"


def host_key_entry(address, key):
    ipaddress.ip_address(address)
    parts = key.strip().split()
    if len(parts) != 2 or parts[0] != "ssh-ed25519" or "\n" in key.strip():
        raise ValueError("Expected the previously verified Ed25519 public host key")
    return address + " " + " ".join(parts) + "\n"


def cleanup(config):
    if not STATE.exists():
        return
    state = json.loads(STATE.read_text())
    network = oci.core.VirtualNetworkClient(config, timeout=(10, 30))
    identifier = state["nsg"]
    nsg = network.get_network_security_group(identifier).data
    if nsg.freeform_tags.get("managed-by") != "rad-trader-bootstrap":
        raise RuntimeError("Refusing cleanup of an unrelated NSG")
    vnic = network.get_vnic(state["vnic"])
    remaining = [item for item in (vnic.data.nsg_ids or []) if item != identifier]
    if remaining != (vnic.data.nsg_ids or []):
        network.update_vnic(vnic.data.id, oci.core.models.UpdateVnicDetails(nsg_ids=remaining),
                            if_match=vnic.headers.get("etag"))
    network.delete_network_security_group(identifier)
    STATE.unlink()
    print(json.dumps({"temporary_ssh_ingress": "removed"}), flush=True)


def bootstrap(config):
    for name in ("RAD_OCI_INSTANCE_ID", "RAD_OCI_ADMIN_SSH_KEY", "RAD_OCI_HOST_PUBLIC_KEY",
                 "RAD_TS_SERVER_AUTHKEY", "RAD_TS_TAILNET_SUFFIX"):
        if not os.environ.get(name):
            raise RuntimeError("Missing encrypted bootstrap setting: " + name)
    cleanup(config)
    compute = oci.core.ComputeClient(config, timeout=(10, 30))
    network = oci.core.VirtualNetworkClient(config, timeout=(10, 30))
    host = compute.get_instance(os.environ["RAD_OCI_INSTANCE_ID"]).data
    if (host.compartment_id != config["tenancy"] or host.display_name != "rad-trader-free" or
            host.freeform_tags.get("managed-by") != "rad-trader-oracle" or host.lifecycle_state != "RUNNING"):
        raise RuntimeError("Existing Oracle host failed identity checks")
    attachments = listing(compute.list_vnic_attachments, config["tenancy"], instance_id=host.id)
    attachments = [a for a in attachments if a.lifecycle_state == "ATTACHED"]
    if len(attachments) != 1:
        raise RuntimeError("Existing host VNIC is not unique")
    vnic = network.get_vnic(attachments[0].vnic_id).data
    subnet = network.get_subnet(vnic.subnet_id).data
    if not vnic.public_ip:
        raise RuntimeError("Host has no bootstrap SSH address")
    known = host_key_entry(vnic.public_ip, os.environ["RAD_OCI_HOST_PUBLIC_KEY"])
    with urlopen("https://checkip.amazonaws.com", timeout=10) as response:
        source = runner_cidr(response.read(64).decode())
    nsg = network.create_network_security_group(oci.core.models.CreateNetworkSecurityGroupDetails(
        compartment_id=config["tenancy"], vcn_id=subnet.vcn_id, display_name="rad-trader-runner-bootstrap",
        freeform_tags={"managed-by": "rad-trader-bootstrap"})).data
    STATE.write_text(json.dumps({"nsg": nsg.id, "vnic": vnic.id}))
    STATE.chmod(0o600)
    try:
        network.add_network_security_group_security_rules(nsg.id, oci.core.models.AddNetworkSecurityGroupSecurityRulesDetails(
            security_rules=[oci.core.models.AddSecurityRuleDetails(
                direction="INGRESS", protocol="6", source=source, source_type="CIDR_BLOCK", is_stateless=False,
                tcp_options=oci.core.models.TcpOptions(destination_port_range=oci.core.models.PortRange(min=22, max=22)),
                description="Temporary single-runner SSH bootstrap")]))
        current = network.get_vnic(vnic.id)
        network.update_vnic(vnic.id, oci.core.models.UpdateVnicDetails(nsg_ids=(current.data.nsg_ids or []) + [nsg.id]),
                            if_match=current.headers.get("etag"))
        with tempfile.TemporaryDirectory() as folder:
            private = Path(folder) / "operator"
            private.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].strip() + "\n")
            private.chmod(0o600)
            hosts = Path(folder) / "known_hosts"
            hosts.write_text(known)
            payload = {"key": os.environ["RAD_TS_SERVER_AUTHKEY"], "suffix": os.environ["RAD_TS_TAILNET_SUFFIX"]}
            script = REMOTE.replace("__DATA__", repr(json.dumps(payload)))
            command = ["ssh", "-i", str(private), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                       "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(hosts),
                       "-o", "ConnectTimeout=15", "ubuntu@" + vnic.public_ip, "sudo -n python3 -"]
            # Never automatically retry a remote command, host-key rejection or
            # ambiguous remote mutation. Reconcile actual node state on a later run.
            result = subprocess.run(command, input=script.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
            if result.returncode:
                diagnostic = result.stderr.decode(errors="replace").replace(payload["key"], "[redacted]")
                diagnostic = re.sub(r"tskey-[A-Za-z0-9_-]+", "[redacted]", diagnostic)
                diagnostic = diagnostic.replace(vnic.public_ip, "[host]")
                print(json.dumps({"ssh_exit_status": result.returncode, "diagnostic": diagnostic[-600:]}), flush=True)
                raise RuntimeError("Pinned host enrollment failed; no SSH trust or network bypass was attempted")
            enrolled = json.loads(result.stdout.decode())
            private_ip = enrolled["private_ip"]
            if ipaddress.ip_address(private_ip) not in ipaddress.ip_network("100.64.0.0/10"):
                raise RuntimeError("Enrolled address is not a tailnet IPv4 address")
            origin = enrolled["private_origin"]
            expected = "https://rad-trader." + os.environ["RAD_TS_TAILNET_SUFFIX"]
            if origin != expected:
                raise RuntimeError("Private HTTPS identity mismatch")
            save_secret("RAD_DEPLOY_HOST", private_ip)
            save_secret("RAD_DEPLOY_KNOWN_HOSTS", host_key_entry(private_ip, os.environ["RAD_OCI_HOST_PUBLIC_KEY"]))
            save_secret("RAD_PRIVATE_ORIGIN", origin)
            print(json.dumps({"host_enrollment": "verified", "private_origin": origin,
                              "application_deployed": False}), flush=True)
    finally:
        cleanup(config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["bootstrap", "cleanup"])
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    config = configuration()
    try:
        (cleanup if args.action == "cleanup" else bootstrap)(config)
    except oci.exceptions.ServiceError as error:
        print(json.dumps({"result": "oci_request_failed", "status": error.status, "code": error.code}))
        return 1
    except (ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        print(json.dumps({"result": "bootstrap_failed", "reason": str(error) if isinstance(error, RuntimeError)
                          else type(error).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
