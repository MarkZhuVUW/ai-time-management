"""Trust checks for deployment; actual installation remains an independent master-only gate."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"))
from install_portal import settings,gateway_header,caddy,CONTROL_UNIT
from deploy_portal import web_rules
class PortalDeploymentTests(unittest.TestCase):
    def base(self):
        return dict(revision="a"*40,archive_sha256="b"*64,qr_sha256="c"*64,public_ip="8.8.8.8",origin="https://vpn-8-8-8-8.sslip.io",admin_token="")
    def test_deployment_identity_rejects_private_hosts_untrusted_origins_and_secret_injection(self):
        self.assertEqual(settings(self.base()),self.base())
        for edit in ({"public_ip":"10.1.2.3"},{"origin":"http://vpn-8-8-8-8.sslip.io"},{"origin":"https://attacker.example"},{"revision":"../wrong"},{"admin_token":"validlooking\nVPN_GATEWAY_ENABLED=0"},{"admin_token":None}):
            with self.subTest(edit=edit),self.assertRaises(ValueError):settings({**self.base(),**edit})
    def test_adoption_preserves_identity_removes_stale_peers_and_customer_ssh_access(self):
        original="[Interface]\nPrivateKey = synthetic-private\nPostUp = iptables -I INPUT 1 -i %i -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT; iptables -I INPUT 1 -p udp --dport 51820 -j ACCEPT\nPostDown = iptables -D INPUT -i %i -s 10.66.0.2/32 -p tcp --dport 22 -j ACCEPT; iptables -D INPUT -p udp --dport 51820 -j ACCEPT\n\n[Peer]\nPublicKey = synthetic-peer\n"
        header=gateway_header(original)
        self.assertIn("PrivateKey = synthetic-private",header);self.assertIn("--dport 51820",header)
        self.assertNotIn("[Peer]",header);self.assertNotIn("--dport 22",header);self.assertEqual(gateway_header(header),header)
        self.assertIn("User=vpn",CONTROL_UNIT);self.assertIn("ExecStopPost=+",CONTROL_UNIT)
        self.assertIn("reverse_proxy 127.0.0.1:8787",caddy(self.base()["origin"]))
    def test_web_nsg_refuses_ssh_and_preserves_only_http_https(self):
        network=MagicMock();nsg=SimpleNamespace(id="owned-web")
        def row(port):
            return SimpleNamespace(direction="INGRESS",protocol="6",source="0.0.0.0/0",source_type="CIDR_BLOCK",is_stateless=False,
                tcp_options=SimpleNamespace(source_port_range=None,destination_port_range=SimpleNamespace(min=port,max=port)))
        with patch("deploy_portal.listing",return_value=[row(22)]),self.assertRaises(RuntimeError):web_rules(network,nsg)
        network.add_network_security_group_security_rules.assert_not_called()
        with patch("deploy_portal.listing",return_value=[row(80),row(443)]):web_rules(network,nsg)
        network.add_network_security_group_security_rules.assert_not_called()
        with patch("deploy_portal.listing",return_value=[row(80)]):web_rules(network,nsg)
        rules=network.add_network_security_group_security_rules.call_args.args[1].security_rules
        self.assertEqual([r.tcp_options.destination_port_range.min for r in rules],[443])
if __name__=="__main__":unittest.main()
