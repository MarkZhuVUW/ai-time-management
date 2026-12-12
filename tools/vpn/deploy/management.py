"""Authenticated access to the existing VPN host through free OCI Bastion.

No VM creation, public SSH, paid network gateway, credential rotation or other-host changes.
Target SSH host identity is pinned from signed OCI serial-console evidence.
"""
from contextlib import contextmanager
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
import urllib.request
import uuid

import oci
from oracle import configuration,inventory,owned,listing,ready,TAGS,FREE_SHAPES
from bootstrap import admin_key


def host_key(console):
    if not isinstance(console,str):console=console.decode("utf-8",errors="replace")
    blocks=re.findall(r"-----BEGIN SSH HOST KEY KEYS-----(.*?)-----END SSH HOST KEY KEYS-----",console,re.S)
    keys=set()
    for block in blocks:
        for match in re.findall(r"ssh-ed25519 [A-Za-z0-9+/=]+",block):
            keys.add(admin_key(match))
    if len(keys)!=1:raise RuntimeError("Cannot independently verify exactly one VPN SSH host key")
    return next(iter(keys))


def tagged(resources,name,attribute="display_name"):
    active=[r for r in resources if getattr(r,attribute,None)==name and r.lifecycle_state not in ("DELETED","DELETING","TERMINATED","TERMINATING")]
    if any(not all((r.freeform_tags or {}).get(k)==v for k,v in TAGS.items()) for r in active) or len(active)>1:
        raise RuntimeError("VPN management resource ownership collision")
    return active[0] if active else None


def wait_bastion(client,getter,id):
    return oci.wait_until(client,getter(id),"lifecycle_state","ACTIVE",max_interval_seconds=10,max_wait_seconds=300).data


def caller_ip():
    with urllib.request.urlopen("https://api.ipify.org",timeout=15) as response:
        value=response.read(64).decode().strip()
    address=ipaddress.IPv4Address(value)
    if not address.is_global:raise RuntimeError("Cannot verify a global IPv4 for the current runner")
    return str(address)


def ensure_bastion_subnet(network,host,subnet):
    vcn=network.get_vcn(subnet.vcn_id).data
    if not all((vcn.freeform_tags or {}).get(k)==v for k,v in TAGS.items()):
        raise RuntimeError("VPN VCN ownership not verified")
    services=[s for s in listing(network.list_services) if re.fullmatch(r"all-[a-z0-9-]+-services-in-oracle-services-network",s.cidr_block)]
    if len(services)!=1:raise RuntimeError("Cannot identify the regional Oracle services network")
    service=services[0]
    gateway=tagged(listing(network.list_service_gateways,host.compartment_id,vcn_id=vcn.id),"vpn-service-gateway")
    if not gateway:
        gateway=network.create_service_gateway(oci.core.models.CreateServiceGatewayDetails(
            compartment_id=host.compartment_id,vcn_id=vcn.id,display_name="vpn-service-gateway",freeform_tags=TAGS,
            services=[oci.core.models.ServiceIdRequestDetails(service_id=service.id)]),
            opc_retry_token=str(uuid.uuid5(uuid.NAMESPACE_URL,vcn.id+"/vpn-service-gateway"))).data
    gateway=ready(network,network.get_service_gateway,gateway.id)
    # OCI forbids an All-Services SGW route together with an IGW default route.
    # Bastion gets a dedicated private subnet; the VPN public subnet is untouched.
    route=tagged(listing(network.list_route_tables,host.compartment_id,vcn_id=vcn.id),"vpn-bastion-routes")
    if not route:
        route=network.create_route_table(oci.core.models.CreateRouteTableDetails(compartment_id=host.compartment_id,vcn_id=vcn.id,
            display_name="vpn-bastion-routes",freeform_tags=TAGS,route_rules=[oci.core.models.RouteRule(
                destination=service.cidr_block,destination_type="SERVICE_CIDR_BLOCK",network_entity_id=gateway.id)])).data
    route=ready(network,network.get_route_table,route.id)
    if len(route.route_rules)!=1 or route.route_rules[0].destination_type!="SERVICE_CIDR_BLOCK" or route.route_rules[0].destination!=service.cidr_block or route.route_rules[0].network_entity_id!=gateway.id:
        raise RuntimeError("Conflicting private VPN management route")
    security=tagged(listing(network.list_security_lists,host.compartment_id,vcn_id=vcn.id),"vpn-bastion-security")
    if not security:
        security=network.create_security_list(oci.core.models.CreateSecurityListDetails(compartment_id=host.compartment_id,vcn_id=vcn.id,
            display_name="vpn-bastion-security",freeform_tags=TAGS,ingress_security_rules=[],
            egress_security_rules=[oci.core.models.EgressSecurityRule(destination="0.0.0.0/0",destination_type="CIDR_BLOCK",protocol="all",is_stateless=False)])).data
    security=ready(network,network.get_security_list,security.id)
    if security.ingress_security_rules:raise RuntimeError("Unexpected management-subnet ingress")
    subnets=listing(network.list_subnets,host.compartment_id,vcn_id=vcn.id)
    target=tagged(subnets,"vpn-bastion-subnet")
    cidr=ipaddress.IPv4Network("10.74.2.0/28")
    if not target:
        if any(s.lifecycle_state not in ("TERMINATED","TERMINATING") and ipaddress.IPv4Network(s.cidr_block).overlaps(cidr) for s in subnets):
            raise RuntimeError("VPN management subnet CIDR collision")
        target=network.create_subnet(oci.core.models.CreateSubnetDetails(compartment_id=host.compartment_id,vcn_id=vcn.id,
            display_name="vpn-bastion-subnet",freeform_tags=TAGS,cidr_block=str(cidr),route_table_id=route.id,
            security_list_ids=[security.id],prohibit_public_ip_on_vnic=True,dns_label="vpnbastion")).data
    target=ready(network,network.get_subnet,target.id)
    if target.route_table_id!=route.id or set(target.security_list_ids)!={security.id} or not target.prohibit_public_ip_on_vnic or target.cidr_block!=str(cidr):
        raise RuntimeError("Private management subnet configuration mismatch")
    return target


class Connection:
    def __init__(self,args):self.args=args
    def run(self,command,input=None,timeout=60):
        result=subprocess.run([*self.args,command],input=input,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
        if result.returncode:
            detail=result.stderr.decode(errors="replace")[-400:]
            raise RuntimeError("VPN management command failed: "+detail)
        return result.stdout


@contextmanager
def connect():
    config,compartments,ads,instances,report=inventory(configuration())
    host=owned(instances,"vpn-free")
    if not host or host.lifecycle_state!="RUNNING" or host.shape not in FREE_SHAPES or host.compartment_id!=config["tenancy"]:
        raise RuntimeError("Existing running free VPN host identity not verified")
    compute=oci.core.ComputeClient(config,timeout=(10,30));network=oci.core.VirtualNetworkClient(config,timeout=(10,30))
    bastions=oci.bastion.BastionClient(config,timeout=(10,30))
    attachments=[a for a in listing(compute.list_vnic_attachments,host.compartment_id,instance_id=host.id) if a.lifecycle_state=="ATTACHED"]
    if len(attachments)!=1:raise RuntimeError("Expected exactly one VPN VNIC")
    vnic=network.get_vnic(attachments[0].vnic_id).data;subnet=network.get_subnet(vnic.subnet_id).data
    ipaddress.IPv4Address(vnic.private_ip)
    private=os.environ.get("VPN_OCI_ADMIN_SSH_KEY","")
    if not private:raise RuntimeError("Existing VPN administrator SSH secret is unavailable; no rotation attempted")
    session=None;rule_ids=[];tunnel=None;nsg=None
    with tempfile.TemporaryDirectory(prefix="vpn-management-") as temp:
        work=Path(temp);os.chmod(work,0o700)
        key=work/"admin";key.write_text(private.rstrip()+"\n");key.chmod(0o600)
        public=admin_key(subprocess.check_output(["ssh-keygen","-y","-f",str(key)],text=True).strip())
        authorized={admin_key(line) for line in (host.metadata or {}).get("ssh_authorized_keys","").splitlines() if line.strip()}
        if public not in authorized:raise RuntimeError("Existing VPN SSH secret does not match authenticated host metadata")
        history=compute.capture_console_history(oci.core.models.CaptureConsoleHistoryDetails(instance_id=host.id,
            display_name="vpn-management-host-identity",freeform_tags=TAGS)).data
        try:
            ready(compute,compute.get_console_history,history.id,"SUCCEEDED")
            trusted=host_key(compute.get_console_history_content(history.id,offset=0,length=1048576).data)
        finally:compute.delete_console_history(history.id)
        known=work/"known_hosts";known.write_text("vpn-existing "+trusted+"\n");known.chmod(0o600)
        administration_subnet=ensure_bastion_subnet(network,host,subnet)
        source=caller_ip()+"/32"
        bastion=tagged(listing(bastions.list_bastions,host.compartment_id),"vpnMvpBastion","name")
        if bastion and bastion.target_subnet_id!=administration_subnet.id:raise RuntimeError("VPN bastion belongs to a different subnet")
        if not bastion:
            bastion=bastions.create_bastion(oci.bastion.models.CreateBastionDetails(name="vpnMvpBastion",bastion_type="STANDARD",
                compartment_id=host.compartment_id,target_subnet_id=administration_subnet.id,client_cidr_block_allow_list=[source],
                max_session_ttl_in_seconds=1800,freeform_tags=TAGS),opc_retry_token=str(uuid.uuid5(uuid.NAMESPACE_URL,administration_subnet.id+"/vpn-bastion"))).data
        bastion=wait_bastion(bastions,bastions.get_bastion,bastion.id)
        if bastion.client_cidr_block_allow_list!=[source]:
            bastions.update_bastion(bastion.id,oci.bastion.models.UpdateBastionDetails(client_cidr_block_allow_list=[source],max_session_ttl_in_seconds=1800))
            bastion=wait_bastion(bastions,bastions.get_bastion,bastion.id)
        source_private=ipaddress.IPv4Address(bastion.private_endpoint_ip_address)
        if source_private not in ipaddress.IPv4Network(administration_subnet.cidr_block):raise RuntimeError("Bastion endpoint outside private management subnet")
        nsg=tagged(listing(network.list_network_security_groups,compartment_id=host.compartment_id,vcn_id=subnet.vcn_id),"vpn-management")
        if not nsg:
            nsg=network.create_network_security_group(oci.core.models.CreateNetworkSecurityGroupDetails(compartment_id=host.compartment_id,
                vcn_id=subnet.vcn_id,display_name="vpn-management",freeform_tags=TAGS)).data
        nsg=ready(network,network.get_network_security_group,nsg.id)
        if nsg.id not in (vnic.nsg_ids or []):network.update_vnic(vnic.id,oci.core.models.UpdateVnicDetails(nsg_ids=[*(vnic.nsg_ids or []),nsg.id]))
        try:
            added=network.add_network_security_group_security_rules(nsg.id,oci.core.models.AddNetworkSecurityGroupSecurityRulesDetails(
                security_rules=[oci.core.models.AddSecurityRuleDetails(direction="INGRESS",protocol="6",source=str(source_private)+"/32",source_type="CIDR_BLOCK",
                    is_stateless=False,description="vpn transient bastion SSH",tcp_options=oci.core.models.TcpOptions(destination_port_range=oci.core.models.PortRange(min=22,max=22)))])).data
            rule_ids=[r.id for r in added.security_rules]
            ephemeral=work/"session";subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(ephemeral)],check=True)
            session=bastions.create_session(oci.bastion.models.CreateSessionDetails(bastion_id=bastion.id,display_name="vpn-ci-management",session_ttl_in_seconds=1800,
                key_details=oci.bastion.models.PublicKeyDetails(public_key_content=ephemeral.with_suffix(".pub").read_text().strip()),
                target_resource_details=oci.bastion.models.CreatePortForwardingSessionTargetResourceDetails(target_resource_id=host.id,
                    target_resource_private_ip_address=vnic.private_ip,target_resource_port=22))).data
            session=wait_bastion(bastions,bastions.get_session,session.id)
            with socket.socket() as probe:probe.bind(("127.0.0.1",0));port=probe.getsockname()[1]
            region=config["region"]
            if not re.fullmatch(r"[a-z]+-[a-z]+-[0-9]+",region):raise RuntimeError("Unexpected OCI region")
            jump="host.bastion."+region+".oci.oraclecloud.com"
            errors=(work/"tunnel.log").open("wb")
            tunnel=subprocess.Popen(["ssh","-N","-i",str(ephemeral),"-o","IdentitiesOnly=yes","-o","ForwardAgent=no",
                "-o","StrictHostKeyChecking=accept-new","-o","UserKnownHostsFile="+str(work/"bastion_hosts"),
                "-o","ExitOnForwardFailure=yes","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=2",
                "-L",f"127.0.0.1:{port}:{vnic.private_ip}:22",session.id+"@"+jump],stdout=subprocess.DEVNULL,stderr=errors)
            args=["ssh","-T","-p",str(port),"-i",str(key),"-o","IdentitiesOnly=yes","-o","ForwardAgent=no",
                "-o","BatchMode=yes","-o","ConnectTimeout=15","-o","StrictHostKeyChecking=yes","-o","HostKeyAlias=vpn-existing",
                "-o","UserKnownHostsFile="+str(known),"ubuntu@127.0.0.1"]
            connection=Connection(args)
            connection.host=host;connection.network=network;connection.vnic=vnic;connection.subnet=subnet
            for attempt in range(12):
                if tunnel.poll() is not None:raise RuntimeError("OCI bastion SSH forwarding exited")
                try:connection.run("true",timeout=20);break
                except (RuntimeError,subprocess.TimeoutExpired):
                    if attempt==11:raise
                    time.sleep(5)
            yield connection
        finally:
            if tunnel:
                tunnel.terminate()
                try:tunnel.wait(timeout=5)
                except subprocess.TimeoutExpired:tunnel.kill();tunnel.wait(timeout=5)
            try:
                if session:bastions.delete_session(session.id)
            finally:
                if rule_ids:network.remove_network_security_group_security_rules(nsg.id,oci.core.models.RemoveNetworkSecurityGroupSecurityRulesDetails(security_rule_ids=rule_ids))


def main():
    with connect() as connection:
        output=connection.run("set -eu; test \"$(id -un)\" = ubuntu; sudo -n true; sudo wg show wg0 public-key; sudo systemctl is-active wg-quick@wg0",timeout=30).decode().splitlines()
        if len(output)!=2 or output[1]!="active":raise RuntimeError("Existing WireGuard management probe failed")
        result={"authenticated_management":True,"host_identity":"signed OCI console key",
            "wireguard_active":True,"server_public_key":output[0],"public_ssh_opened":False,
            "peer_changes":False,"other_hosts_modified":False}
        print(json.dumps(result))


if __name__=="__main__":main()
