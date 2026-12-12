"""Management trust boundaries; actual access is a separate OCI acceptance job."""
import base64
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"))
from management import host_key,tagged,ensure_bastion_subnet
from oracle import TAGS

def key(offset=0):
    return "ssh-ed25519 "+base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"+bytes(range(offset,offset+32))).decode()

class ManagementTrustTests(unittest.TestCase):
    def test_bastion_uses_private_route_and_never_modifies_public_host_route(self):
        def item(name,id,**attrs):return SimpleNamespace(display_name=name,id=id,freeform_tags=TAGS,lifecycle_state="AVAILABLE",**attrs)
        service=SimpleNamespace(id="service",cidr_block="all-syd-services-in-oracle-services-network")
        gateway=item("vpn-service-gateway","sgw")
        rule=SimpleNamespace(destination_type="SERVICE_CIDR_BLOCK",destination=service.cidr_block,network_entity_id="sgw")
        route=item("vpn-bastion-routes","private-route",route_rules=[rule])
        security=item("vpn-bastion-security","private-security",ingress_security_rules=[])
        target=item("vpn-bastion-subnet","private-subnet",route_table_id=route.id,security_list_ids=[security.id],prohibit_public_ip_on_vnic=True,cidr_block="10.74.2.0/28")
        host=SimpleNamespace(compartment_id="tenant");public=SimpleNamespace(vcn_id="vcn",route_table_id="original-public-igw-route")
        network=MagicMock();network.get_vcn.return_value.data=SimpleNamespace(id="vcn",freeform_tags=TAGS)
        network.list_services.return_value=[service];network.list_service_gateways.return_value=[gateway]
        network.list_route_tables.return_value=[route];network.list_security_lists.return_value=[security];network.list_subnets.return_value=[target]
        resources={r.id:r for r in (gateway,route,security,target)}
        with patch("management.listing",side_effect=lambda call,*args,**kwargs:call(*args,**kwargs)),patch("management.ready",side_effect=lambda client,getter,id:resources[id]):
            self.assertIs(ensure_bastion_subnet(network,host,public),target)
        network.update_route_table.assert_not_called();network.update_subnet.assert_not_called();network.create_subnet.assert_not_called()
    def test_only_console_host_key_block_is_trusted(self):
        text="authorized_keys="+key(1)+"\n-----BEGIN SSH HOST KEY KEYS-----\n"+key()+" root@vpn\n-----END SSH HOST KEY KEYS-----"
        self.assertEqual(host_key(text.encode()),key())
        with self.assertRaises(RuntimeError):host_key("authorized_keys="+key())
    def test_missing_malformed_and_ambiguous_host_keys_reject(self):
        for value in ("",key(),"-----BEGIN SSH HOST KEY KEYS-----\n"+key()+"\n"+key(1)+"\n-----END SSH HOST KEY KEYS-----"):
            with self.subTest(value=value),self.assertRaises(RuntimeError):host_key(value)
    def test_unowned_or_ambiguous_management_resources_reject(self):
        def row(tags=TAGS,state="AVAILABLE"):return SimpleNamespace(display_name="vpn-management",freeform_tags=tags,lifecycle_state=state)
        owned=row();self.assertIs(tagged([owned],"vpn-management"),owned)
        self.assertIsNone(tagged([row(state="TERMINATED")],"vpn-management"))
        for rows in ([row({})],[row(),row()]):
            with self.assertRaises(RuntimeError):tagged(rows,"vpn-management")

if __name__=="__main__":unittest.main()
