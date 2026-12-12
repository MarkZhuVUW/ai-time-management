"""Owner-authorized OCI free-host setup. Credentials stay in Actions Secrets.

Inventory is read-only; provisioning admits only conservative Always Free sizes.
"""
import argparse
import base64
import configparser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

import oci


FREE_SHAPES = {"VM.Standard.A1.Flex", "VM.Standard.E2.1.Micro"}
PROJECT = "rad-trader"
TAGS = {"managed-by": "rad-trader-oracle", "project": PROJECT}


def configuration():
    parsed = configparser.ConfigParser(interpolation=None)
    parsed.read_string(os.environ["RAD_OCI_CONFIG"])
    config = {name: parsed["DEFAULT"][name].strip()
              for name in ("user", "tenancy", "fingerprint", "region")}
    config["key_content"] = os.environ["RAD_OCI_API_KEY"].strip() + "\n"
    oci.config.validate_config(config)
    return config


def listing(call, *args, **kwargs):
    return oci.pagination.list_call_get_all_results(call, *args, **kwargs).data


def inventory(config):
    configured_region = config["region"]
    identity = oci.identity.IdentityClient(config, timeout=(10, 30))
    # These signed requests prove registration against the configured principal.
    user = identity.get_user(config["user"]).data
    subscriptions = listing(identity.list_region_subscriptions, config["tenancy"])
    home = [r.region_name for r in subscriptions if r.is_home_region]
    if len(home) != 1:
        raise RuntimeError("Cannot determine exactly one authenticated home region")
    config = dict(config, region=home[0])
    identity = oci.identity.IdentityClient(config, timeout=(10, 30))
    compartments = [config["tenancy"]] + [c.id for c in listing(
        identity.list_compartments, config["tenancy"], access_level="ACCESSIBLE",
        compartment_id_in_subtree=True) if c.lifecycle_state == "ACTIVE"]
    ads = listing(identity.list_availability_domains, config["tenancy"])
    compute = oci.core.ComputeClient(config, timeout=(10, 30))
    storage = oci.core.BlockstorageClient(config, timeout=(10, 30))
    network = oci.core.VirtualNetworkClient(config, timeout=(10, 30))
    limits = oci.limits.LimitsClient(config, timeout=(10, 30))
    instances, boots, volumes, vcns = [], [], [], []
    for compartment in compartments:
        instances += listing(compute.list_instances, compartment)
        volumes += listing(storage.list_volumes, compartment_id=compartment)
        vcns += listing(network.list_vcns, compartment)
        for ad in ads:
            boots += listing(storage.list_boot_volumes,
                             compartment_id=compartment, availability_domain=ad.name)
    instances = [i for i in instances if i.lifecycle_state != "TERMINATED"]
    boots = [v for v in boots if v.lifecycle_state != "TERMINATED"]
    volumes = [v for v in volumes if v.lifecycle_state != "TERMINATED"]
    shapes = listing(compute.list_shapes, config["tenancy"])
    values = listing(limits.list_limit_values, config["tenancy"], "compute")
    quotas = []
    for value in values:
        if not (value.name.startswith("standard-a1-") or "e2-micro" in value.name
                or value.name == "vm-standard-e2-1-micro-count"):
            continue
        kwargs = {"availability_domain": value.availability_domain} if value.availability_domain else {}
        availability = limits.get_resource_availability(
            "compute", value.name, config["tenancy"], **kwargs).data
        quotas.append({"name": value.name, "scope": value.scope_type,
                       "availability_domain": value.availability_domain,
                       "limit": value.value, "used": availability.used,
                       "available": availability.available})
    report = {
        "authentication": "verified", "principal_state": user.lifecycle_state,
        "home_region": home[0], "configured_region_matches_home": home[0] == configured_region,
        "subscribed_regions": [r.region_name for r in subscriptions],
        "compartments_scanned": len(compartments),
        "availability_domains": [ad.name for ad in ads],
        "instances": [{"name": i.display_name, "shape": i.shape, "state": i.lifecycle_state,
                       "ocpus": i.shape_config.ocpus if i.shape_config else None,
                       "memory_gb": i.shape_config.memory_in_gbs if i.shape_config else None}
                      for i in instances],
        "boot_volume_gb": sum(v.size_in_gbs for v in boots),
        "block_volume_gb": sum(v.size_in_gbs for v in volumes),
        "vcns": [{"name": v.display_name, "state": v.lifecycle_state} for v in vcns],
        "candidate_shapes": [{"shape": s.shape, "billing_type": s.billing_type,
                              "quota_names": s.quota_names} for s in shapes if s.shape in FREE_SHAPES],
        "compute_limits": quotas,
    }
    print(json.dumps(report, indent=2))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as stream:
            stream.write("## Oracle API authorization verified\n\n")
            stream.write(f"Home region: `{home[0]}`. Existing instances: {len(instances)}. "
                         f"Boot/block storage: {report['boot_volume_gb'] + report['block_volume_gb']} GB.\n\n")
            stream.write("Read-only inventory completed. No resource created and no broker order sent.\n")
    return config, compartments, ads, instances, report


def free_candidates(report):
    """Service quotas can exceed the free allowance; never treat them as pricing."""
    if not report["configured_region_matches_home"]:
        raise RuntimeError("Configured region is not the authenticated home region")
    if report["boot_volume_gb"] + report["block_volume_gb"] + 50 > 200:
        raise RuntimeError("A new 50 GB boot disk would exceed the free storage allowance")
    shapes = {s["shape"]: s for s in report["candidate_shapes"]}
    running = report["instances"]  # Stopped instances still reserve their free allowance.
    arm = [i for i in running if i["shape"] == "VM.Standard.A1.Flex"]
    micros = [i for i in running if i["shape"] == "VM.Standard.E2.1.Micro"]
    choices = []
    arm_shape = shapes.get("VM.Standard.A1.Flex", {})
    # Current free-only allowance: 2 OCPU / 12 GB in total. Use half for this app.
    if (arm_shape.get("billing_type") in ("ALWAYS_FREE", "LIMITED_FREE")
            and all(i["ocpus"] is not None and i["memory_gb"] is not None for i in arm)
            and sum(i["ocpus"] for i in arm) + 1 <= 2
            and sum(i["memory_gb"] for i in arm) + 6 <= 12):
        choices.append(("VM.Standard.A1.Flex", 1, 6))
    if (shapes.get("VM.Standard.E2.1.Micro", {}).get("billing_type") == "ALWAYS_FREE"
            and len(micros) < 2):
        choices.append(("VM.Standard.E2.1.Micro", None, None))
    if not choices:
        raise RuntimeError("No verified free compute allowance remains")
    return choices


def owned(resources, name):
    matches = [r for r in resources if r.display_name == name
               and all(r.freeform_tags.get(k) == v for k, v in TAGS.items())
               and r.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    if len(matches) > 1:
        raise RuntimeError("Ambiguous managed resource; refusing duplicate creation")
    return matches[0] if matches else None


def ready(client, getter, resource_id, state="AVAILABLE"):
    return oci.wait_until(client, getter(resource_id), "lifecycle_state", state,
                          max_interval_seconds=10, max_wait_seconds=300).data


def save_secret(name, value):
    repo = os.environ["GITHUB_REPOSITORY"]
    subprocess.run(["gh", "secret", "set", name, "--repo", repo],
                   input=value.encode(), check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def verify_host(compute, host):
    """Trust the signed OCI serial capture, never an unauthenticated SSH scan."""
    history = compute.capture_console_history(oci.core.models.CaptureConsoleHistoryDetails(
        instance_id=host.id, display_name="rad-trader-boot-verification", freeform_tags=TAGS)).data
    try:
        ready(compute, compute.get_console_history, history.id, "SUCCEEDED")
        text = compute.get_console_history_content(history.id, offset=0, length=1048576).data
        if not isinstance(text, str):
            text = text.decode("utf-8", errors="replace")
        # Only public host keys are extracted; never publish the serial log.
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text.replace("\r", ""))
        keys = set(re.findall(r"\b(ssh-ed25519 [A-Za-z0-9+/=]+)", text))
        fingerprints = {match for line in text.splitlines() if "ed25519" in line.lower()
                        for match in re.findall(r"SHA256:[A-Za-z0-9+/]+", line)}
        print(json.dumps({"console_bytes": len(text), "public_ed25519_keys": len(keys),
                          "public_ed25519_fingerprints": len(fingerprints),
                          "boot_marker_present": "Rad Trader infrastructure OS prepared" in text,
                          "cloud_init_present": "cloud-init" in text.lower()}))
        if len(keys) != 1:
            if len(keys) == 0 and len(fingerprints) == 1 and "Rad Trader infrastructure OS prepared" in text:
                # Some platform images publish fingerprints instead of full host keys.
                # Bootstrap must compare a presented SSH key with this trusted digest.
                save_secret("RAD_OCI_HOST_FINGERPRINT", next(iter(fingerprints)))
                print(json.dumps({"os_preparation": "verified", "host_key_source": "signed_oci_console_fingerprint",
                                  "host_ed25519_fingerprint": next(iter(fingerprints)), "service_deployed": False}))
                return
            raise RuntimeError("Cannot verify exactly one Ed25519 host key from signed OCI console history")
        if "Rad Trader infrastructure OS prepared" not in text:
            raise RuntimeError("Host OS preparation is not confirmed in console history yet")
        key = next(iter(keys))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "host.pub"
            path.write_text(key + "\n")
            fingerprint = subprocess.check_output(["ssh-keygen", "-lf", str(path)], text=True).split()[1]
        save_secret("RAD_OCI_HOST_PUBLIC_KEY", key)
        print(json.dumps({"os_preparation": "verified", "host_key_source": "signed_oci_console_history",
                          "host_ed25519_fingerprint": fingerprint, "service_deployed": False}))
    finally:
        compute.delete_console_history(history.id)


def provision(config):
    config, compartments, ads, instances, report = inventory(config)
    compute = oci.core.ComputeClient(config, timeout=(10, 60))
    network = oci.core.VirtualNetworkClient(config, timeout=(10, 60))
    managed = owned(instances, "rad-trader-free")
    if managed:
        if managed.shape not in FREE_SHAPES or managed.compartment_id != config["tenancy"]:
            raise RuntimeError("Existing managed host failed identity checks")
        save_secret("RAD_OCI_INSTANCE_ID", managed.id)
        print(json.dumps({"host": "existing", "state": managed.lifecycle_state,
                          "shape": managed.shape, "service_deployed": False}))
        if managed.lifecycle_state != "RUNNING":
            raise RuntimeError("Managed host is not RUNNING")
        verify_host(compute, managed)
        return
    choices = free_candidates(report)  # All cost checks precede network/compute mutation.
    public_key_file = Path(os.environ["RAD_OCI_ADMIN_PUBLIC_KEY_FILE"])
    public_key = public_key_file.read_text().strip()
    if not public_key.startswith("ssh-ed25519 ") or "\n" in public_key:
        raise RuntimeError("Missing dedicated infrastructure SSH public key")
    tenant = config["tenancy"]
    vcn = owned(listing(network.list_vcns, tenant), "rad-trader-vcn")
    if not vcn:
        # VCNs are free. No NAT, load balancer, paid DNS or database is created.
        vcn = network.create_vcn(oci.core.models.CreateVcnDetails(
            compartment_id=tenant, display_name="rad-trader-vcn", cidr_block="10.73.0.0/16",
            dns_label="radtrader", freeform_tags=TAGS)).data
    vcn = ready(network, network.get_vcn, vcn.id)
    gateways = listing(network.list_internet_gateways, tenant, vcn_id=vcn.id)
    gateway = owned(gateways, "rad-trader-egress")
    if not gateway:
        gateway = network.create_internet_gateway(oci.core.models.CreateInternetGatewayDetails(
            compartment_id=tenant, vcn_id=vcn.id, display_name="rad-trader-egress",
            is_enabled=True, freeform_tags=TAGS)).data
    gateway = ready(network, network.get_internet_gateway, gateway.id)
    routes = owned(listing(network.list_route_tables, tenant, vcn_id=vcn.id), "rad-trader-routes")
    if not routes:
        routes = network.create_route_table(oci.core.models.CreateRouteTableDetails(
            compartment_id=tenant, vcn_id=vcn.id, display_name="rad-trader-routes", freeform_tags=TAGS,
            route_rules=[oci.core.models.RouteRule(destination="0.0.0.0/0", destination_type="CIDR_BLOCK",
                                                  network_entity_id=gateway.id)])).data
    security = owned(listing(network.list_security_lists, tenant, vcn_id=vcn.id), "rad-trader-private")
    if not security:
        security = network.create_security_list(oci.core.models.CreateSecurityListDetails(
            compartment_id=tenant, vcn_id=vcn.id, display_name="rad-trader-private", freeform_tags=TAGS,
            ingress_security_rules=[],
            egress_security_rules=[oci.core.models.EgressSecurityRule(
                destination="0.0.0.0/0", destination_type="CIDR_BLOCK", protocol="all",
                is_stateless=False)])).data
    if security.ingress_security_rules:
        raise RuntimeError("Managed network unexpectedly allows inbound connections")
    subnet = owned(listing(network.list_subnets, tenant, vcn_id=vcn.id), "rad-trader-subnet")
    if not subnet:
        subnet = network.create_subnet(oci.core.models.CreateSubnetDetails(
            compartment_id=tenant, vcn_id=vcn.id, display_name="rad-trader-subnet",
            cidr_block="10.73.1.0/24", dns_label="private", route_table_id=routes.id,
            security_list_ids=[security.id], prohibit_public_ip_on_vnic=False,
            freeform_tags=TAGS)).data
    subnet = ready(network, network.get_subnet, subnet.id)
    cloud_init = """#cloud-config
ssh_pwauth: false
disable_root: true
write_files:
  - path: /etc/ssh/sshd_config.d/80-rad-trader.conf
    owner: root:root
    permissions: '0644'
    content: |
      PasswordAuthentication no
      PermitRootLogin no
      X11Forwarding no
runcmd:
  - [systemctl, reload, ssh]
final_message: 'Rad Trader infrastructure OS prepared; broker and app are not yet configured.'
"""
    host = None
    for shape, ocpus, memory in choices:
        images = listing(compute.list_images, tenant, operating_system="Canonical Ubuntu",
                         operating_system_version="24.04", shape=shape, sort_by="TIMECREATED", sort_order="DESC")
        images = [i for i in images if i.lifecycle_state == "AVAILABLE" and i.compartment_id is None
                  and "Minimal" not in i.display_name]
        if not images:
            print(json.dumps({"shape": shape, "result": "no_verified_platform_image"}))
            continue
        for ad in ads:
            details = oci.core.models.LaunchInstanceDetails(
                compartment_id=tenant, availability_domain=ad.name, display_name="rad-trader-free",
                shape=shape, freeform_tags=TAGS,
                create_vnic_details=oci.core.models.CreateVnicDetails(
                    subnet_id=subnet.id, assign_public_ip=True, hostname_label="rad-trader"),
                source_details=oci.core.models.InstanceSourceViaImageDetails(
                    source_type="image", image_id=images[0].id,
                    boot_volume_size_in_gbs=50, boot_volume_vpus_per_gb=10),
                metadata={"ssh_authorized_keys": public_key,
                          "user_data": base64.b64encode(cloud_init.encode()).decode()},
                instance_options=oci.core.models.InstanceOptions(are_legacy_imds_endpoints_disabled=True))
            if ocpus is not None:
                details.shape_config = oci.core.models.LaunchInstanceShapeConfigDetails(
                    ocpus=ocpus, memory_in_gbs=memory)
            token = str(uuid.uuid5(uuid.NAMESPACE_URL, tenant + PROJECT + shape + ad.name))
            try:
                host = compute.launch_instance(details, opc_retry_token=token,
                                               retry_strategy=oci.retry.NoneRetryStrategy()).data
            except oci.exceptions.ServiceError as error:
                if error.status == 500 and "out of host capacity" in error.message.lower():
                    print(json.dumps({"shape": shape, "result": "out_of_host_capacity"}))
                    continue
                raise  # An ambiguous failure must never create a second host.
            break
        if host:
            break
    if not host:
        raise RuntimeError("No free host capacity; no paid fallback attempted")
    # Persist identity immediately, including if waiting on the OS later fails.
    save_secret("RAD_OCI_INSTANCE_ID", host.id)
    host = ready(compute, compute.get_instance, host.id, "RUNNING")
    attachments = listing(compute.list_vnic_attachments, tenant, instance_id=host.id)
    addresses = [network.get_vnic(a.vnic_id).data.public_ip for a in attachments
                 if a.lifecycle_state == "ATTACHED"]
    if len(addresses) != 1 or not addresses[0]:
        raise RuntimeError("Cannot verify single host address")
    save_secret("RAD_OCI_PUBLIC_HOST", addresses[0])
    print(json.dumps({"host": "created", "state": host.lifecycle_state, "shape": host.shape,
                      "ocpus": host.shape_config.ocpus, "memory_gb": host.shape_config.memory_in_gbs,
                      "boot_gb": 50, "public_ingress_rules": 0, "service_deployed": False}))
    verify_host(compute, host)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(f"\n## Free host created\n\nShape: `{host.shape}`. Boot disk: 50 GB. State: `{host.lifecycle_state}`. "
                         "No public inbound rules. Host identity saved in encrypted Secrets. "
                         "Private-network authorization and runtime/broker configuration still pending; application is not deployed.\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["inventory", "provision"])
    args = parser.parse_args()
    try:
        config = configuration()
        (inventory if args.action == "inventory" else provision)(config)
    except oci.exceptions.ServiceError as error:
        # SDK exception strings include request metadata; never dump the exception.
        print(json.dumps({"result": "oci_request_failed", "status": error.status,
                          "code": error.code}), file=sys.stderr)
        return 1
    except (KeyError, ValueError, RuntimeError, subprocess.SubprocessError, oci.exceptions.InvalidConfig) as error:
        print("Oracle setup failed: " + str(error) if isinstance(error, RuntimeError)
              else "Oracle setup failed: " + type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
