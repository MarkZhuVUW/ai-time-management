"""Bounded, idempotent Always Free portfolio. No paid fallback or account upgrade."""
import argparse
import configparser
import json
import os
from pathlib import Path
import re
import secrets
import string
import subprocess
import sys
import time
import uuid

import oci

TAGS = {"managed-by": "oracle-free-portfolio", "purpose": "shared-infrastructure"}
DEAD = {"DELETED", "TERMINATED", "DELETING", "TERMINATING"}
RESULTS = []
PENDING = []
PASSWORDS = {}


def listed(call, *args, **kwargs):
    data = oci.pagination.list_call_get_all_results(call, *args, **kwargs).data
    return list(data.items) if hasattr(data, "items") and not isinstance(data, dict) else list(data)


def active(resources):
    return [r for r in resources if getattr(r, "lifecycle_state", "ACTIVE") not in DEAD]


def owned(resources, name):
    matches = [r for r in active(resources)
               if getattr(r, "display_name", getattr(r, "name", None)) == name
               and all((getattr(r, "freeform_tags", None) or {}).get(k) == v for k, v in TAGS.items())]
    if len(matches) > 1:
        raise RuntimeError("Ambiguous owned resource; no mutation performed")
    return matches[0] if matches else None


def bounded_count(resources, limit):
    if len(active(resources)) >= limit:
        raise RuntimeError("Tenancy free-resource count already occupied")


def record(service, outcome, **fields):
    result = {"service": service, "outcome": outcome, **fields}
    RESULTS.append(result)
    print(json.dumps(result), flush=True)


def section(service, operation):
    try:
        operation()
    except oci.exceptions.ServiceError as error:
        message = str(error.message)
        for value in PASSWORDS.values():
            message = message.replace(value, "[password redacted]")
        message = re.sub(r"ocid1[.][A-Za-z0-9_.-]+", "[ocid redacted]", message)
        record(service, "request_rejected", status=error.status, code=error.code,
               operation=getattr(error, "operation_name", None), message=message[:500])
    except (RuntimeError, ValueError, KeyError, AttributeError, subprocess.SubprocessError) as error:
        # Do not serialize SDK exceptions, request bodies, config or credentials.
        record(service, "setup_blocked", reason=str(error) if isinstance(error, RuntimeError) else type(error).__name__)


def save_secret(name, value):
    subprocess.run(["gh", "secret", "set", name, "--repo", os.environ["GITHUB_REPOSITORY"]],
                   input=value.encode(), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def password(name, require_symbol=False):
    if name in PASSWORDS:
        value = PASSWORDS[name]
    else:
        value = os.environ.get(name)
    if not value:
        names = subprocess.check_output(["gh", "api", "repos/" + os.environ["GITHUB_REPOSITORY"] +
                                         "/actions/secrets", "--paginate", "--jq", ".secrets[].name"], text=True).splitlines()
        if name in names:
            raise RuntimeError("Existing database password not available; refusing credential rotation")
        value = "Aa9!" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(24))
        save_secret(name, value)
    # Used only while creating a new MySQL system, after confirming none exists.
    # Correct the previously rejected, unused generated credential, never a live DB password.
    if require_symbol and value.isalnum():
        value = value[:27] + "!"
        save_secret(name, value)
    PASSWORDS[name] = value
    return value


def autonomous_details(compartment, vcn, workload, secret_name):
    if workload not in ("OLTP", "DW"):
        raise ValueError("Unsupported free workload")
    return oci.database.models.CreateAutonomousDatabaseDetails(
        compartment_id=compartment, db_name="FREEATP" if workload == "OLTP" else "FREEADW",
        display_name="shared-free-atp" if workload == "OLTP" else "shared-free-adw",
        db_workload=workload, is_free_tier=True, cpu_core_count=1, data_storage_size_in_gbs=20,
        admin_password=password(secret_name), is_auto_scaling_enabled=False,
        is_auto_scaling_for_storage_enabled=False, is_dedicated=False,
        is_mtls_connection_required=True, freeform_tags=TAGS)


def mysql_details(compartment, subnet, ad, configuration):
    return oci.mysql.models.CreateDbSystemDetails(
        compartment_id=compartment, display_name="shared-mysql-free", shape_name="MySQL.Free",
        availability_domain=ad, configuration_id=configuration, subnet_id=subnet,
        admin_username="freeadmin", admin_password=password("OCI_FREE_MYSQL_ADMIN_PASSWORD", require_symbol=True),
        data_storage_size_in_gbs=50, is_highly_available=False, database_management="DISABLED",
        hostname_label="mysql-free", freeform_tags=TAGS)


def load_balancer_details(compartment, subnet):
    return oci.load_balancer.models.CreateLoadBalancerDetails(
        compartment_id=compartment, display_name="shared-lb-free", shape_name="flexible", is_private=True,
        shape_details=oci.load_balancer.models.ShapeDetails(minimum_bandwidth_in_mbps=10,
                                                           maximum_bandwidth_in_mbps=10),
        subnet_ids=[subnet], listeners={}, backend_sets={}, freeform_tags=TAGS)


class Portfolio:
    def __init__(self, config, apply):
        self.config, self.apply = config, apply
        self.root = config["tenancy"]
        self.identity = oci.identity.IdentityClient(config, timeout=(10, 30))
        subscriptions = listed(self.identity.list_region_subscriptions, self.root)
        home = [r.region_name for r in subscriptions if r.is_home_region]
        if home != [config["region"]]:
            raise RuntimeError("Refusing resources outside the authenticated home region")
        self.compartments = [self.root] + [c.id for c in listed(
            self.identity.list_compartments, self.root, access_level="ACCESSIBLE", compartment_id_in_subtree=True)
            if c.lifecycle_state == "ACTIVE"]
        self.ads = listed(self.identity.list_availability_domains, self.root)
        self.network = oci.core.VirtualNetworkClient(config, timeout=(10, 30))
        vcns = listed(self.network.list_vcns, self.root)
        matches = [v for v in vcns if v.display_name == "rad-trader-vcn" and
                   v.freeform_tags.get("managed-by") == "rad-trader-oracle" and v.lifecycle_state == "AVAILABLE"]
        if len(matches) != 1:
            raise RuntimeError("Existing private VCN cannot be identified uniquely")
        self.vcn = matches[0]
        subnets = listed(self.network.list_subnets, self.root, vcn_id=self.vcn.id)
        matching = [s for s in subnets if s.display_name == "rad-trader-subnet" and s.lifecycle_state == "AVAILABLE"]
        if len(matching) != 1:
            raise RuntimeError("Existing subnet cannot be identified uniquely")
        self.source_subnet = matching[0]
        self.subnet = self.private_subnet()

    def all(self, call, **kwargs):
        result = []
        for compartment in self.compartments:
            result += listed(call, compartment, **kwargs)
        return active(result)

    def private_subnet(self):
        subnet = owned(listed(self.network.list_subnets, self.root, vcn_id=self.vcn.id), "shared-free-private")
        if not subnet and self.apply:
            # Reuse the source's empty-ingress security list; do not modify host networking.
            for sid in self.source_subnet.security_list_ids:
                if self.network.get_security_list(sid).data.ingress_security_rules:
                    raise RuntimeError("Source network allows ingress; private resource creation refused")
            subnet = self.network.create_subnet(oci.core.models.CreateSubnetDetails(
                compartment_id=self.root, vcn_id=self.vcn.id, display_name="shared-free-private",
                cidr_block="10.73.2.0/24", dns_label="sharedfree", prohibit_public_ip_on_vnic=True,
                security_list_ids=self.source_subnet.security_list_ids,
                route_table_id=self.source_subnet.route_table_id, freeform_tags=TAGS)).data
            subnet = oci.wait_until(self.network, self.network.get_subnet(subnet.id),
                                    "lifecycle_state", "AVAILABLE", max_wait_seconds=120).data
        if subnet:
            # Inventory must not endorse an existing subnet after security drift.
            # Verify the actual settings, not just its historic ownership tags.
            if subnet.prohibit_public_ip_on_vnic is not True:
                raise RuntimeError("Private subnet public-IP prohibition not confirmed")
            if not isinstance(subnet.security_list_ids, list):
                raise RuntimeError("Private subnet security lists not verified")
            for sid in subnet.security_list_ids:
                if self.network.get_security_list(sid).data.ingress_security_rules != []:
                    raise RuntimeError("Private subnet ingress isolation not confirmed")
        return subnet

    def autonomous(self):
        client = oci.database.DatabaseClient(self.config, timeout=(10, 60))
        existing = self.all(client.list_autonomous_databases)
        record("autonomous", "inventory", existing_free=sum(d.is_free_tier is True for d in existing))
        for workload, secret_name in [("OLTP", "OCI_FREE_ATP_ADMIN_PASSWORD"), ("DW", "OCI_FREE_ADW_ADMIN_PASSWORD")]:
            name = "shared-free-atp" if workload == "OLTP" else "shared-free-adw"
            resource = owned(existing, name)
            if resource and resource.is_free_tier is not True:
                raise RuntimeError("Owned database is not explicitly Always Free")
            if not resource and self.apply:
                bounded_count([d for d in existing if d.is_free_tier is True], 2)
                details = autonomous_details(self.root, self.vcn.id, workload, secret_name)
                resource = client.create_autonomous_database(details,
                    opc_retry_token=str(uuid.uuid5(uuid.NAMESPACE_URL, self.root + name)),
                    retry_strategy=oci.retry.NoneRetryStrategy()).data
                if resource.is_free_tier is not True:
                    raise RuntimeError("Oracle did not confirm the requested free database flag")
                existing.append(resource)
            if resource:
                record(name, resource.lifecycle_state, free=True, storage_gb=20)
                PENDING.append((name, client.get_autonomous_database, resource.id, {"AVAILABLE"}))

    def mysql(self):
        client = oci.mysql.DbSystemClient(self.config, timeout=(10, 60))
        existing = self.all(client.list_db_systems)
        resource = owned(existing, "shared-mysql-free")
        if not resource and self.apply:
            bounded_count([d for d in existing if d.shape_name == "MySQL.Free"], 1)
            catalogue = oci.mysql.MysqlaasClient(self.config, timeout=(10, 30))
            shapes = listed(catalogue.list_shapes, self.root, name="MySQL.Free", is_supported_for=["DBSYSTEM"])
            if not shapes:
                raise RuntimeError("MySQL.Free is not offered in this tenancy/home region")
            configs = listed(catalogue.list_configurations, self.root, shape_name="MySQL.Free", type=["DEFAULT"])
            if not configs or not self.subnet:
                raise RuntimeError("Free MySQL configuration/private subnet unavailable")
            resource = client.create_db_system(mysql_details(self.root, self.subnet.id, self.ads[0].name, configs[0].id),
                                               retry_strategy=oci.retry.NoneRetryStrategy()).data
        if resource:
            # Check both inventory and the creation response before reporting readiness.
            if resource.shape_name != "MySQL.Free":
                raise RuntimeError("MySQL free shape not confirmed")
            record("mysql", resource.lifecycle_state, shape=resource.shape_name, storage_gb=50)
            PENDING.append(("mysql", client.get_db_system, resource.id, {"ACTIVE"}))
        else:
            record("mysql", "inventory", existing_free=sum(d.shape_name == "MySQL.Free" for d in existing))

    def object_storage(self):
        client = oci.object_storage.ObjectStorageClient(self.config, timeout=(10, 30))
        namespace = client.get_namespace().data
        existing = []
        for compartment in self.compartments:
            existing += listed(client.list_buckets, namespace, compartment)
        found = [b for b in existing if b.name == "shared-free-private-backups"]
        if len(found) > 1:
            raise RuntimeError("Ambiguous object bucket")
        bucket = client.get_bucket(namespace, found[0].name).data if found else None
        if not bucket and self.apply:
            bucket = client.create_bucket(namespace, oci.object_storage.models.CreateBucketDetails(
                compartment_id=self.root, name="shared-free-private-backups", public_access_type="NoPublicAccess",
                storage_tier="Standard", versioning="Disabled", freeform_tags=TAGS)).data
        if bucket:
            # A matching name alone does not prove ownership.
            if owned([bucket], "shared-free-private-backups") is None:
                raise RuntimeError("Object bucket ownership not confirmed")
            if bucket.public_access_type != "NoPublicAccess":
                raise RuntimeError("Existing bucket is unexpectedly public")
            record("object_storage", "ready", public=False, objects_uploaded_by_this_run=0,
                   note="Empty bucket; account storage/request allowances are shared, no payload uploaded")
        else:
            record("object_storage", "inventory", buckets=len(existing))

    def vault(self):
        client = oci.key_management.KmsVaultClient(self.config, timeout=(10, 60))
        existing = self.all(client.list_vaults)
        vault = owned(existing, "shared-free-vault")
        if not vault and self.apply:
            vault = client.create_vault(oci.key_management.models.CreateVaultDetails(
                compartment_id=self.root, display_name="shared-free-vault", vault_type="DEFAULT", freeform_tags=TAGS)).data
            vault = oci.wait_until(client, client.get_vault(vault.id), "lifecycle_state", "ACTIVE", max_wait_seconds=300).data
        if not vault:
            record("vault", "inventory", shared_vaults=sum(v.vault_type == "DEFAULT" for v in existing))
            return
        if vault.vault_type != "DEFAULT":
            raise RuntimeError("Refusing a virtual private/dedicated vault")
        management = oci.key_management.KmsManagementClient(self.config, service_endpoint=vault.management_endpoint,
                                                          timeout=(10, 30))
        key = owned(listed(management.list_keys, self.root), "shared-free-software-key")
        if not key and self.apply:
            key = management.create_key(oci.key_management.models.CreateKeyDetails(
                compartment_id=self.root, display_name="shared-free-software-key", protection_mode="SOFTWARE",
                key_shape=oci.key_management.models.KeyShape(algorithm="AES", length=32), freeform_tags=TAGS)).data
        if key and key.protection_mode != "SOFTWARE":
            raise RuntimeError("Vault key software protection mode not confirmed")
        record("vault", vault.lifecycle_state, type=vault.vault_type,
               software_key_state=key.lifecycle_state if key else "not_created")

    def load_balancers(self):
        client = oci.load_balancer.LoadBalancerClient(self.config, timeout=(10, 60))
        existing = self.all(client.list_load_balancers)
        lb = owned(existing, "shared-lb-free")
        if not lb and self.apply:
            bounded_count(existing, 1)
            response = client.create_load_balancer(load_balancer_details(self.root, self.subnet.id),
                                                  retry_strategy=oci.retry.NoneRetryStrategy())
            request = client.get_work_request(response.headers["opc-work-request-id"]).data
            lb = client.get_load_balancer(request.load_balancer_id).data
        if lb:
            if not lb.is_private or lb.shape_name != "flexible" or \
                    (lb.shape_details.minimum_bandwidth_in_mbps, lb.shape_details.maximum_bandwidth_in_mbps) != (10, 10):
                raise RuntimeError("Load balancer free/private bounds were not confirmed")
            record("load_balancer", lb.lifecycle_state, private=True, min_mbps=10, max_mbps=10)
            PENDING.append(("load_balancer", client.get_load_balancer, lb.id, {"ACTIVE"}))
        else:
            record("load_balancer", "inventory", count=len(existing))
        client = oci.network_load_balancer.NetworkLoadBalancerClient(self.config, timeout=(10, 60))
        existing = self.all(client.list_network_load_balancers)
        nlb = owned(existing, "shared-nlb-free")
        if not nlb and self.apply:
            bounded_count(existing, 1)
            nlb = client.create_network_load_balancer(oci.network_load_balancer.models.CreateNetworkLoadBalancerDetails(
                compartment_id=self.root, display_name="shared-nlb-free", subnet_id=self.subnet.id,
                is_private=True, listeners={}, backend_sets={}, freeform_tags=TAGS),
                retry_strategy=oci.retry.NoneRetryStrategy()).data
        if nlb:
            if not nlb.is_private:
                raise RuntimeError("Network load balancer is unexpectedly public")
            record("network_load_balancer", nlb.lifecycle_state, private=True)
            PENDING.append(("network_load_balancer", client.get_network_load_balancer, nlb.id, {"ACTIVE"}))
        else:
            record("network_load_balancer", "inventory", count=len(existing))

    def apm(self):
        client = oci.apm_control_plane.ApmDomainClient(self.config, timeout=(10, 30))
        existing = self.all(client.list_apm_domains)
        domain = owned(existing, "shared-observability-free")
        if not domain and self.apply:
            bounded_count([d for d in existing if d.is_free_tier is True], 1)
            client.create_apm_domain(oci.apm_control_plane.models.CreateApmDomainDetails(
                compartment_id=self.root, display_name="shared-observability-free", is_free_tier=True, freeform_tags=TAGS),
                retry_strategy=oci.retry.NoneRetryStrategy())
            domains = listed(client.list_apm_domains, self.root, display_name="shared-observability-free")
            domain = owned(domains, "shared-observability-free")
        if domain:
            if domain.is_free_tier is not True:
                raise RuntimeError("APM free-tier flag not confirmed")
            record("apm", domain.lifecycle_state, free=True)
            PENDING.append(("apm", client.get_apm_domain, domain.id, {"ACTIVE"}))
        else:
            record("apm", "inventory", free_domains=sum(d.is_free_tier is True for d in existing))

    def backup(self):
        client = oci.core.BlockstorageClient(self.config, timeout=(10, 30))
        backups = self.all(client.list_boot_volume_backups) + self.all(client.list_volume_backups)
        backup = owned(backups, "rad-free-initial-os-backup")
        if not backup and self.apply:
            bounded_count(backups, 5)
            compute = oci.core.ComputeClient(self.config, timeout=(10, 30))
            hosts = listed(compute.list_instances, self.root)
            hosts = [h for h in active(hosts) if h.display_name == "rad-trader-free" and
                     h.freeform_tags.get("managed-by") == "rad-trader-oracle"]
            if len(hosts) != 1:
                raise RuntimeError("Cannot identify the existing Rad Trader host")
            attachments = listed(compute.list_boot_volume_attachments, hosts[0].availability_domain,
                                 self.root, instance_id=hosts[0].id)
            attachments = [a for a in attachments if a.lifecycle_state == "ATTACHED"]
            if len(attachments) != 1:
                raise RuntimeError("Cannot identify the existing boot volume")
            backup = client.create_boot_volume_backup(oci.core.models.CreateBootVolumeBackupDetails(
                boot_volume_id=attachments[0].boot_volume_id, display_name="rad-free-initial-os-backup",
                type="INCREMENTAL", freeform_tags=TAGS), retry_strategy=oci.retry.NoneRetryStrategy()).data
        if backup:
            record("boot_backup", backup.lifecycle_state)
            PENDING.append(("boot_backup", client.get_boot_volume_backup, backup.id, {"AVAILABLE"}))
        else:
            record("boot_backup", "inventory", count=len(backups))

    def finish(self):
        deadline = time.monotonic() + 14 * 60
        pending = list(PENDING)
        PENDING.clear()
        while pending and time.monotonic() < deadline:
            remaining = []
            for name, getter, identifier, done in pending:
                try:
                    resource = getter(identifier).data
                    state = resource.lifecycle_state
                    if state in done:
                        record(name, "verified_ready", state=state)
                        if name == "mysql":
                            section("heatwave", lambda: self.heatwave(resource))
                    elif state in ("FAILED", "FAULTY", "UNAVAILABLE") or state in DEAD:
                        record(name, "failed", state=state)
                    else:
                        remaining.append((name, getter, identifier, done))
                except oci.exceptions.ServiceError as error:
                    record(name, "verification_rejected", status=error.status, code=error.code)
            # A ready MySQL system can enqueue its HeatWave cluster. Poll that
            # follow-up under the same deadline instead of a separate short SDK
            # waiter that can abort the whole status report during provisioning.
            pending = remaining + list(PENDING)
            PENDING.clear()
            if pending:
                print(json.dumps({"awaiting_services": [p[0] for p in pending]}), flush=True)
                time.sleep(30)
        for name, _, _, _ in pending:
            record(name, "still_provisioning", note="Do not duplicate; rerun inventory to reconcile")

    def heatwave(self, mysql):
        if mysql.shape_name != "MySQL.Free":
            raise RuntimeError("HeatWave requires verified MySQL.Free")
        client = oci.mysql.DbSystemClient(self.config, timeout=(10, 30))
        try:
            # The attachment flag may lag while a cluster is CREATING. Always
            # inspect the cluster first so a retry cannot request a duplicate.
            cluster = client.get_heat_wave_cluster(mysql.id).data
        except oci.exceptions.ServiceError as error:
            if error.status != 404 or mysql.is_heat_wave_cluster_attached:
                raise
            cluster = None
        if cluster is None and self.apply:
            cluster = client.add_heat_wave_cluster(mysql.id, oci.mysql.models.AddHeatWaveClusterDetails(
                shape_name="HeatWave.Free", cluster_size=1, is_lakehouse_enabled=False),
                retry_strategy=oci.retry.NoneRetryStrategy()).data
        elif cluster is None:
            record("heatwave", "not_created")
            return
        if cluster.shape_name != "HeatWave.Free" or cluster.cluster_size != 1:
            raise RuntimeError("HeatWave free bounds not confirmed")
        record("heatwave", cluster.lifecycle_state, shape="HeatWave.Free", nodes=1)
        PENDING.append(("heatwave", client.get_heat_wave_cluster, mysql.id, {"ACTIVE"}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["inventory", "apply"])
    args = parser.parse_args()
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(os.environ["RAD_OCI_CONFIG"])
    values = {k: config["DEFAULT"][k].strip() for k in ("user", "tenancy", "region", "fingerprint")}
    values["key_content"] = os.environ["RAD_OCI_API_KEY"].strip() + "\n"
    oci.config.validate_config(values)
    portfolio = Portfolio(values, args.action == "apply")
    for name in ("autonomous", "mysql", "object_storage", "vault", "load_balancers", "apm", "backup"):
        section(name, getattr(portfolio, name))
    record("nosql", "not_provisioned", reason="Official Always Free service is Phoenix-only; home region is Sydney")
    record("other_allowances", "already_entitled", note="No separate application; no dummy resources or usage generated")
    portfolio.finish()
    Path("oracle-free-status.json").write_text(json.dumps(RESULTS, indent=2) + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write("## Always Free resource results\n\n| Service | Result |\n|---|---|\n")
            latest = {r["service"]: r for r in RESULTS}
            for name, result in latest.items():
                stream.write(f"| {name} | {result['outcome']} |\n")
            stream.write("\nNo upgrade or paid fallback. This workflow does not deploy or enable trading in Rad Trader.\n")
    return int(any(r["outcome"] in ("request_rejected", "setup_blocked", "verification_rejected", "failed",
                                   "still_provisioning") for r in RESULTS))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except oci.exceptions.ServiceError as error:
        print(json.dumps({"result": "setup_rejected", "status": error.status, "code": error.code}))
        sys.exit(1)
