import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

folder = Path(__file__).parents[1]
sys.path.insert(0, str(folder))
spec = importlib.util.spec_from_file_location("host_bootstrap", folder / "bootstrap_host.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class HostBootstrapTests(unittest.TestCase):
    def test_runner_scope_cannot_expand_beyond_global_ipv4(self):
        self.assertEqual(module.runner_cidr("8.8.8.8\n"), "8.8.8.8/32")
        for invalid in ("127.0.0.1", "10.0.0.1", "0.0.0.0/0", "::1", "8.8.8.8\n0.0.0.0/0"):
            with self.assertRaises(ValueError): module.runner_cidr(invalid)

    def test_pinned_key_cannot_inject_an_additional_host(self):
        self.assertEqual(module.host_key_entry("100.64.0.1", "ssh-ed25519 AAAA"),
                         "100.64.0.1 ssh-ed25519 AAAA\n")
        for invalid in ("ssh-rsa AAAA", "ssh-ed25519 AAAA\nother ssh-ed25519 BBBB", "ssh-ed25519"):
            with self.assertRaises(ValueError): module.host_key_entry("100.64.0.1", invalid)

    def test_cleanup_preserves_other_rules_and_refuses_unowned_nsg(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps({"nsg": "temporary", "vnic": "host-vnic"}))
            client = Mock()
            client.get_network_security_group.return_value.data = SimpleNamespace(freeform_tags={})
            with patch.object(module, "STATE", path), \
                    patch.object(module.oci.core, "VirtualNetworkClient", return_value=client):
                with self.assertRaises(RuntimeError): module.cleanup({})
                client.delete_network_security_group.assert_not_called()
                client.get_network_security_group.return_value.data.freeform_tags = {"managed-by": "rad-trader-bootstrap"}
                client.get_vnic.return_value = SimpleNamespace(
                    data=SimpleNamespace(id="host-vnic", nsg_ids=["other-user-nsg", "temporary"]), headers={"etag": "current"})
                module.cleanup({})
                args, kwargs = client.update_vnic.call_args
                self.assertEqual(args[1].nsg_ids, ["other-user-nsg"])
                self.assertEqual(kwargs["if_match"], "current")
                client.delete_network_security_group.assert_called_once_with("temporary")
                self.assertFalse(path.exists())
