"""Test-gated deployment to the existing tagged free host, followed by external HTTPS acceptance."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import uuid
import sys
import oci
from management import connect,tagged
from oracle import TAGS,listing,ready
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.release import build
from external_acceptance import verify_external
from owner_delivery import encrypt_owner

def web_rules(network,nsg):
    existing=listing(network.list_network_security_group_security_rules,nsg.id)
    def valid(rule):
        opts=rule.tcp_options;ports=opts.destination_port_range if opts else None
        return (rule.direction=="INGRESS" and rule.protocol=="6" and rule.source=="0.0.0.0/0" and rule.source_type=="CIDR_BLOCK"
            and not rule.is_stateless and opts is not None and opts.source_port_range is None and ports is not None
            and ports.min==ports.max and ports.min in (80,443))
    if any(not valid(rule) for rule in existing):raise RuntimeError("Unexpected VPN public web security rule")
    if len(existing)!=len({r.tcp_options.destination_port_range.min for r in existing}):raise RuntimeError("Duplicate web security rules")
    for port in sorted({80,443}-{r.tcp_options.destination_port_range.min for r in existing}):
        network.add_network_security_group_security_rules(nsg.id,oci.core.models.AddNetworkSecurityGroupSecurityRulesDetails(security_rules=[
            oci.core.models.AddSecurityRuleDetails(direction="INGRESS",protocol="6",source="0.0.0.0/0",source_type="CIDR_BLOCK",is_stateless=False,
                description="VPN HTTPS portal" if port==443 else "VPN ACME HTTP validation",
                tcp_options=oci.core.models.TcpOptions(destination_port_range=oci.core.models.PortRange(min=port,max=port)))]))

def ensure_web(connection):
    n=connection.network;host=connection.host;v=connection.vnic
    nsg=tagged(listing(n.list_network_security_groups,compartment_id=host.compartment_id,vcn_id=connection.subnet.vcn_id),"vpn-web")
    if not nsg:
        nsg=n.create_network_security_group(oci.core.models.CreateNetworkSecurityGroupDetails(compartment_id=host.compartment_id,vcn_id=connection.subnet.vcn_id,
            display_name="vpn-web",freeform_tags=TAGS),opc_retry_token=str(uuid.uuid5(uuid.NAMESPACE_URL,v.id+"/vpn-web"))).data
    nsg=ready(n,n.get_network_security_group,nsg.id);web_rules(n,nsg)
    current=n.get_vnic(v.id).data
    if nsg.id not in (current.nsg_ids or []):n.update_vnic(v.id,oci.core.models.UpdateVnicDetails(nsg_ids=[*(current.nsg_ids or []),nsg.id]))

def main():
    revision=os.environ.get("GITHUB_SHA","")
    if not re.fullmatch("[0-9a-f]{40}",revision):raise RuntimeError("Exact tested revision required")
    root=Path(__file__).resolve().parents[1];qr=root/"node_modules/qrcode-generator/qrcode.js"
    if not qr.is_file() or json.loads((qr.parent/"package.json").read_text()).get("version")!="1.4.4":raise RuntimeError("Pinned QR dependency required")
    with tempfile.TemporaryDirectory(prefix="vpn-deploy-") as directory:
        archive=Path(directory)/"release.zip";release=build(root,archive,revision)
        with connect() as connection:
            address=str(ipaddress.IPv4Address(connection.vnic.public_ip))
            if address!="192.9.181.5":raise RuntimeError("VPN public IP changed; verify origin first")
            origin="https://vpn-"+address.replace(".","-")+".sslip.io"
            if address not in {r[4][0] for r in socket.getaddrinfo(origin[8:],443,type=socket.SOCK_STREAM)}:raise RuntimeError("Portal DNS differs from verified host")
            value=dict(revision=revision,archive_sha256=release["sha256"],qr_sha256=hashlib.sha256(qr.read_bytes()).hexdigest(),
                public_ip=address,origin=origin,admin_token=os.environ.get("VPN_ADMIN_TOKEN",""))
            destination="/tmp/vpn-incoming-"+revision
            connection.run("umask 077; mkdir -p "+destination+"; chmod 700 "+destination)
            try:
                files={"release.zip":archive.read_bytes(),"qrcode.js":qr.read_bytes(),"settings.json":json.dumps(value).encode(),
                    "install_portal.py":(root/"deploy/install_portal.py").read_bytes(),"release_verify.py":(root/"control/release.py").read_bytes()}
                for name,raw in files.items():connection.run("umask 077; cat > "+destination+"/"+name,input=raw)
                ensure_web(connection)
                result=json.loads(connection.run("sudo -n env DEBIAN_FRONTEND=noninteractive /usr/bin/python3 -B "+destination+"/install_portal.py "+destination,timeout=1200))
                if not result.get("installed") or result.get("revision")!=revision:raise RuntimeError("Existing-host installation did not pass")
                env=connection.run("sudo -n cat /etc/vpn/control.env").decode()
                token=next((line.partition("=")[2] for line in env.splitlines() if line.startswith("VPN_ADMIN_TOKEN=")),"")
                if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",token):raise RuntimeError("Administrator credential unavailable")
                encrypted=encrypt_owner(token,revision,origin,root/"deploy/owner-recipient.pem")
                print("VPN_OWNER_ENVELOPE_V1="+encrypted,flush=True)
                browser_env={**os.environ,"VPN_LIVE_ORIGIN":origin,"VPN_LIVE_ADMIN_TOKEN":token,"VPN_LIVE_REVISION":revision,"VPN_LIVE_PUBLIC_IP":address}
                test=subprocess.run(["node","tests/portal_live.cjs"],cwd=root,env=browser_env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=240)
                for line in test.stdout.decode(errors="replace").splitlines():
                    if re.fullmatch(r"PORTAL-HTTPS (chromium|webkit) passed",line):print(line,flush=True)
                if test.returncode:
                    detail=re.search(rb"VPN_PORTAL_CHECK_FAILED ([a-z0-9_-]{1,80}) (\{[^\n]+\})",test.stderr)
                    if detail:print("VPN_PORTAL_DIAGNOSTIC "+detail.group(1).decode()+" "+detail.group(2).decode(),flush=True)
                    raise RuntimeError("External HTTPS Playwright acceptance failed at "+(detail.group(1).decode() if detail else "unknown-checker-error"))
                outside=verify_external(connection,root,destination,token,revision,address) if os.environ.get("VPN_EXTERNAL_ACCEPTANCE")=="1" else None
                print(json.dumps(dict(external_gateway="passed" if outside else "not_requested",portal=origin,revision=revision,https_playwright="passed",gateway="available",
                    owner_secret_configured=bool(value["admin_token"]),new_vm=False,paid_resources=False)))
            finally:connection.run("sudo -n rm -rf -- "+destination)
if __name__=="__main__":main()
