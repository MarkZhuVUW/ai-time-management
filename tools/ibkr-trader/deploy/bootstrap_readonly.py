"""Install a private read-only Gateway and an authenticated public HTTPS front door."""
import base64
import configparser
import hashlib
import io
import ipaddress
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile
from urllib.request import Request, urlopen, build_opener, HTTPCookieProcessor
from urllib.error import HTTPError, URLError

ROOT_FILES = {"setup_readonly_host.py", "install_ibapi.py", "install_novnc.py", "receiver.py"}
GATEWAY_PATH = "/gateway/vnc.html?autoconnect=1&resize=scale&path=gateway/websockify"
REMOTE = r'''
import base64,json,pathlib,subprocess,sys,tempfile
data=json.loads(__DATA__)
with tempfile.TemporaryDirectory(prefix="rad-readonly-setup-") as folder:
    root=pathlib.Path(folder)
    if set(data["files"])!={"setup_readonly_host.py","install_ibapi.py","install_novnc.py","receiver.py"}:raise RuntimeError("Unexpected root files")
    for name,value in data.pop("files").items():
        (root/name).write_bytes(base64.b64decode(value,validate=True))
    agent=base64.b64decode(data.pop("agent"),validate=True)
    if len(agent)>200000:raise RuntimeError("Native bridge exceeds limit")
    (root/"gateway-agent.jar").write_bytes(agent)
    result=subprocess.run(["python3",str(root/"setup_readonly_host.py")],input=json.dumps(data).encode(),
                          stdout=sys.stdout,stderr=subprocess.PIPE,timeout=1500)
    if result.returncode:
        # No installer or broker config is emitted. Host helpers redact argv.
        error=result.stderr.decode(errors="replace")[-1200:]
        if data.get("password"):error=error.replace(data["password"],"[password redacted]")
        raise RuntimeError(error)
    print(json.dumps({"host_setup_complete":True}),flush=True)
'''


def payload():
    if os.environ.get("RAD_DEPLOY_JUMP_HOST"):
        raise ValueError("ARM runtime uses the reviewed migration setup; shared-host bootstrap is disabled")
    if not re.fullmatch(r"[0-9a-f]{40}", os.environ["RELEASE_SHA"]):
        raise ValueError("Expected tested release SHA")
    host = os.environ["RAD_DEPLOY_HOST"]
    if ipaddress.ip_address(host) not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("Operator SSH must use the pinned private host")
    public = str(ipaddress.IPv4Address(os.environ["RAD_OCI_PUBLIC_HOST"]))
    if not ipaddress.ip_address(public).is_global:
        raise ValueError("Expected the existing public IPv4")
    origin = "https://rad-trader." + public.replace(".", "-") + ".sslip.io"
    password = os.environ.get("RAD_VIEW_PASSWORD") or None
    if password and any(c in password for c in "\r\n\x00"):
        raise ValueError("Website password must be a single line without null characters")
    agent = Path(os.environ["RAD_GATEWAY_AGENT_JAR"]).read_bytes()
    if not 0 < len(agent) <= 200000:
        raise ValueError("Native login artifact size invalid")
    with zipfile.ZipFile(io.BytesIO(agent)) as archive:
        manifest = archive.read("META-INF/MANIFEST.MF").decode("ascii").replace("\r", "")
        if ("Rad-Source-Revision: " + os.environ["RELEASE_SHA"]) not in manifest or "rad/gateway/LoginAgent.class" not in archive.namelist():
            raise ValueError("Expected same-run tested native bridge")
    return {"host": host, "public": public, "origin": origin, "revision": os.environ["RELEASE_SHA"],
            "agent": base64.b64encode(agent).decode(), "agent_sha256": hashlib.sha256(agent).hexdigest(),
            "password": password, "files": {name: base64.b64encode(Path(__file__).with_name(name).read_bytes()).decode()
                                            for name in ROOT_FILES}}


def web_rule_ports(rules):
    existing = set()
    for rule in rules:
        tcp = rule.tcp_options
        if (rule.direction != "INGRESS" or rule.source != "0.0.0.0/0" or rule.protocol != "6" or
                tcp is None or tcp.destination_port_range is None or
                tcp.destination_port_range.min != tcp.destination_port_range.max or tcp.destination_port_range.min not in (80, 443)):
            raise RuntimeError("Unexpected existing public network rule")
        existing.add(tcp.destination_port_range.min)
    return existing


def open_web_ports():
    import oci
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(os.environ["RAD_OCI_CONFIG"])
    values = {k:config["DEFAULT"][k].strip() for k in ("user","tenancy","region","fingerprint")}
    values["key_content"] = os.environ["RAD_OCI_API_KEY"].strip()+"\n"
    compute, network = oci.core.ComputeClient(values), oci.core.VirtualNetworkClient(values)
    instance = compute.get_instance(os.environ["RAD_OCI_INSTANCE_ID"]).data
    if (instance.freeform_tags or {}).get("managed-by") != "rad-trader-oracle" or instance.lifecycle_state != "RUNNING":
        raise RuntimeError("Existing managed host identity not confirmed")
    attachments = oci.pagination.list_call_get_all_results(compute.list_vnic_attachments,
        instance.compartment_id,instance_id=instance.id).data
    attached = [a for a in attachments if a.lifecycle_state=="ATTACHED"]
    if len(attached)!=1:raise RuntimeError("Expected one host VNIC")
    vnic = network.get_vnic(attached[0].vnic_id).data
    if vnic.public_ip != os.environ["RAD_OCI_PUBLIC_HOST"]:raise RuntimeError("Public address changed")
    subnet = network.get_subnet(vnic.subnet_id).data
    groups = oci.pagination.list_call_get_all_results(network.list_network_security_groups,
        compartment_id=instance.compartment_id,vcn_id=subnet.vcn_id).data
    ours = [g for g in groups if g.display_name=="rad-trader-readonly-web" and
            (g.freeform_tags or {}).get("managed-by")=="rad-trader-oracle"]
    if len(ours)>1:raise RuntimeError("Ambiguous web security group")
    group = ours[0] if ours else network.create_network_security_group(oci.core.models.CreateNetworkSecurityGroupDetails(
        compartment_id=instance.compartment_id,vcn_id=subnet.vcn_id,display_name="rad-trader-readonly-web",
        freeform_tags={"managed-by":"rad-trader-oracle","purpose":"authenticated-read-only-web"})).data
    rules = network.list_network_security_group_security_rules(group.id).data
    existing = web_rule_ports(rules)
    if existing != {80,443}:
        network.add_network_security_group_security_rules(group.id,oci.core.models.AddNetworkSecurityGroupSecurityRulesDetails(
            security_rules=[oci.core.models.AddSecurityRuleDetails(direction="INGRESS",protocol="6",source="0.0.0.0/0",
                source_type="CIDR_BLOCK",is_stateless=False,tcp_options=oci.core.models.TcpOptions(
                    destination_port_range=oci.core.models.PortRange(min=port,max=port))) for port in sorted({80,443}-existing)]))
    network.update_vnic(vnic.id,oci.core.models.UpdateVnicDetails(nsg_ids=sorted(set(vnic.nsg_ids or [])|{group.id})))


def verify_website_login(origin, password):
    """Verify the saved credential through HTTPS without exposing it or a session."""
    client = build_opener(HTTPCookieProcessor())
    headers = {"Origin": origin, "Content-Type": "application/json"}
    csrf = None
    try:
        login = json.load(client.open(Request(origin + "/api/login",
            data=json.dumps({"password": password}).encode(), headers=headers), timeout=15))
        csrf = login.get("csrf")
        if not isinstance(csrf, str) or not csrf:
            raise RuntimeError("Website login did not establish a session")
        session = json.load(client.open(origin + "/api/session", timeout=15))
        if session.get("csrf") != csrf:
            raise RuntimeError("Website session verification failed")
        gui = client.open(origin + GATEWAY_PATH, timeout=15).read(150000)
        if b"noVNC" not in gui or b'id="native-text"' not in gui:
            raise RuntimeError("Authenticated Gateway GUI was not served")
        for path,marker in (("/gateway/input.js",b"sendText"), ("/gateway/core/rfb.js",b"export default class RFB")):
            if marker not in client.open(origin + path, timeout=15).read(500000):
                raise RuntimeError("Authenticated Gateway input assets were not served")
        return True
    except HTTPError:
        raise RuntimeError("Saved website credential or authenticated Gateway verification failed") from None
    finally:
        if csrf:
            client.open(Request(origin + "/api/logout", data=b"{}",
                headers={**headers, "X-CSRF-Token": csrf}), timeout=15).close()


def main():
    data=payload()
    with tempfile.TemporaryDirectory() as folder:
        key,known=Path(folder)/"operator",Path(folder)/"known_hosts"
        key.write_text(os.environ["RAD_OCI_ADMIN_SSH_KEY"].rstrip()+"\n");key.chmod(0o600)
        known.write_text(os.environ["RAD_DEPLOY_KNOWN_HOSTS"])
        command=["ssh","-i",str(key),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
            "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(known),"-o","ConnectTimeout=15",
            "ubuntu@"+data["host"],"sudo -n python3 -"]
        response=subprocess.run(command,input=REMOTE.replace("__DATA__",repr(json.dumps(data))).encode(),
            stdout=None,stderr=subprocess.PIPE,timeout=1600)
        if response.returncode:
            diagnostic=response.stderr.decode(errors="replace")[-1600:]
            if data["password"]:diagnostic=diagnostic.replace(data["password"],"[password redacted]")
            print(json.dumps({"readonly_setup_failed":True,"diagnostic":diagnostic}));return 1
    # Open only the authenticated web front door after the host verified read-only code.
    open_web_ports()
    deadline=time.monotonic()+300
    while time.monotonic()<deadline:
        try:
            health=json.load(urlopen(data["origin"]+"/health",timeout=15))
            if health.get("read_only") is not True:raise RuntimeError("Public endpoint is not the read-only viewer")
            for path in ("/api/dashboard","/gateway/vnc.html",GATEWAY_PATH,"/gateway/websockify",
                         "/gateway/input.js","/gateway/input.css","/gateway/input-model.js","/gateway/core/rfb.js"):
                try:urlopen(Request(data["origin"]+path,headers={"Tailscale-User-Login":"forged@example.com"}),timeout=15)
                except HTTPError as error:
                    if error.code==401:continue
                raise RuntimeError("Private data or Gateway GUI accessible without website login")
            login_verified = verify_website_login(data["origin"],data["password"]) if data["password"] else False
            print(json.dumps({"public_origin":data["origin"],"verified_https":True,"unauthenticated_data_denied":True,
                "unauthenticated_gateway_denied":True,"read_only":True,"broker_login_required":True,
                "website_password_set":bool(data["password"]),"website_login_verified":login_verified,
                "authenticated_gateway_verified":login_verified,"native_gateway_input_assets_verified":login_verified}))
            return 0
        except (URLError,TimeoutError,OSError):
            time.sleep(10)
    raise RuntimeError("Public certificate or HTTPS did not become ready; no insecure fallback")


if __name__=="__main__":
    raise SystemExit(main())

