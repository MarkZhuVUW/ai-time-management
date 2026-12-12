"""Signed, read-only inventory of the existing VPN host. Never provision."""
import json
import os
from pathlib import Path
import sys

from oracle import configuration, inventory, owned, listing
import oci


def inspect(config):
    config,compartments,ads,instances,allowance=inventory(config)
    host=owned(instances,"vpn-free")
    result={"scope":"existing_vpn_host","resource_changes":False,
        "host_found":host is not None,"authenticated":True,
        "home_region":config["region"],"other_hosts_modified":False}
    if host is None:
        result["status"]="missing"
        return result
    compute=oci.core.ComputeClient(config,timeout=(10,30))
    network=oci.core.VirtualNetworkClient(config,timeout=(10,30))
    host=compute.get_instance(host.id).data
    image=compute.get_image(host.image_id).data
    vnics=[]
    for attachment in listing(compute.list_vnic_attachments,host.compartment_id,instance_id=host.id):
        if attachment.lifecycle_state!="ATTACHED":continue
        vnic=network.get_vnic(attachment.vnic_id).data
        subnet=network.get_subnet(vnic.subnet_id).data
        rules=[]
        for id in subnet.security_list_ids:
            security=network.get_security_list(id).data
            for rule in security.ingress_security_rules:
                options=rule.tcp_options if rule.protocol=="6" else rule.udp_options if rule.protocol=="17" else None
                ports=options.destination_port_range if options else None
                rules.append({"source":rule.source,"protocol":rule.protocol,
                    "ports":[ports.min,ports.max] if ports else None})
        vnics.append({"primary":vnic.is_primary,"private_ip":vnic.private_ip,
            "public_ip":vnic.public_ip,"subnet_ingress":rules,"nsg_count":len(vnic.nsg_ids or [])})
    agent=host.agent_config
    plugins=getattr(agent,"plugins_config",None) or []
    result.update({"status":host.lifecycle_state,"shape":host.shape,
        "os":image.operating_system,"os_version":image.operating_system_version,
        "admin_public_key_configured":bool((host.metadata or {}).get("ssh_authorized_keys")),
        "agent_plugins_desired":[{"name":p.name,"state":p.desired_state} for p in plugins],
        "vnics":vnics,"handshake_verified":False,"traffic_enforcement_verified":False,
        "source_revision":os.environ.get("GITHUB_SHA")})
    return result


def main():
    result=inspect(configuration())
    output=os.environ.get("VPN_INSPECTION_OUTPUT")
    if output:Path(output).write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result,indent=2))
    return 0 if result["host_found"] and result["status"]=="RUNNING" else 2


if __name__=="__main__":sys.exit(main())
