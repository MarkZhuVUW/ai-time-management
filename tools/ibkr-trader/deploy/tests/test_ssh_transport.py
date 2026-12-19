import importlib.util
import ipaddress
import os
from pathlib import Path
import stat
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("ssh_transport", Path(__file__).parents[1] / "ssh_transport.py")
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)


class TransportTests(unittest.TestCase):
    def test_direct_private_transport_remains_supported(self):
        self.assertEqual(transport.private_target("100.64.0.2"), ("100.64.0.2", None))
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(transport.proxy_options(folder, "100.64.0.2", None, "key", "known"), [])
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_jump_requires_both_private_address_boundaries(self):
        for host in ("10.0.0.2", "172.16.4.5", "192.168.1.3"):
            self.assertEqual(transport.private_target(host, "100.64.0.2"), (host, "100.64.0.2"))
        for host, jump in (("8.8.8.8", "100.64.0.2"), ("127.0.0.1", "100.64.0.2"),
                           ("169.254.169.254", "100.64.0.2"), ("100.64.0.3", "100.64.0.2"),
                           ("10.0.0.2", "8.8.8.8"), ("10.0.0.2", "10.0.0.3"),
                           ("10.0.0.2", "-oProxyCommand=evil"), ("10.0.0.2\nHost *", "100.64.0.2"),
                           ("::1", "100.64.0.2"), ("10.0.0.2", "100.128.0.1")):
            with self.subTest(host=host, jump=jump), self.assertRaises(ValueError):
                transport.private_target(host, jump)
        with self.assertRaises(ValueError):
            transport.private_target("10.0.0.2")

    def test_proxy_config_separates_operator_and_ingress_keys_and_pins_both(self):
        with tempfile.TemporaryDirectory(prefix="rad ssh ") as folder:
            root = Path(folder)
            args = transport.proxy_options(root, "10.0.0.2", "100.64.0.2",
                                           root / "operator", root / "known", "synthetic forced key")
            self.assertEqual(args, ["-F", str(root / "ssh-config")])
            content = (root / "ssh-config").read_text()
            gateway, target = content.split("Host 10.0.0.2\n")
            self.assertIn("User rad-jump", gateway)
            self.assertIn('IdentityFile "' + str(root / "jump-key") + '"', gateway)
            self.assertNotIn(str(root / "operator"), gateway)
            self.assertIn("ProxyJump rad-ci-ingress", target)
            self.assertIn(str(root / "operator"), target)
            self.assertEqual(content.count("StrictHostKeyChecking yes"), 2)
            self.assertEqual(content.count("UserKnownHostsFile"), 2)
            self.assertNotIn("ProxyCommand", content)
            self.assertNotIn("synthetic forced key", content)
            self.assertEqual((root / "jump-key").read_text(), "synthetic forced key\n")
            for name in ("jump-key", "ssh-config"):
                self.assertEqual(stat.S_IMODE((root / name).stat().st_mode), 0o600)

    def test_refuses_missing_key_and_existing_key_or_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(ValueError):
                transport.proxy_options(root, "10.0.0.2", "100.64.0.2", "operator", "known")
            (root / "jump-key").write_text("existing")
            with self.assertRaises(ValueError):
                transport.proxy_options(root, "10.0.0.2", "100.64.0.2", "operator", "known", "new")
            self.assertEqual((root / "jump-key").read_text(), "existing")

    def test_paths_cannot_inject_ssh_tokens_or_directives(self):
        for value in ("bad\nHost *", "bad\rHost *", "bad\x00path", "bad%h"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                transport.quoted_path(value)


if __name__ == "__main__":
    unittest.main()
