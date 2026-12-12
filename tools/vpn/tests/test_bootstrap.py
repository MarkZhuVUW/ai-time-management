import base64
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from bootstrap import peer_key, admin_key, render

KEY = base64.b64encode(bytes(range(32))).decode()
SSH = "ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))).decode()

class BootstrapTest(unittest.TestCase):
    def test_valid_peer(self):
        self.assertEqual(peer_key(KEY), KEY)
    def test_bad_peer(self):
        for value in ("", "invalid", KEY+"\n", KEY+";id", base64.b64encode(bytes(32)).decode(), "A"*40):
            with self.subTest(value=value), self.assertRaises(ValueError):
                peer_key(value)
    def test_valid_admin(self):
        self.assertEqual(admin_key(SSH+" owner"), SSH)
    def test_invalid_admin(self):
        for value in ("", "ssh-rsa AAA", "ssh-ed25519 AAAA", SSH+"\nother"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                admin_key(value)
    def test_cloud_init(self):
        result = render(KEY)
        obj = json.loads(result.split("\n", 1)[1])
        self.assertFalse(obj["ssh_pwauth"])
        self.assertTrue(obj["disable_root"])
        self.assertEqual(obj["runcmd"][1], ["/usr/local/sbin/vpn-bootstrap", KEY])
        shell = obj["write_files"][0]["content"]
        for value in ("169.254.0.0/16", "10.0.0.0/8", "wg genkey", "chmod 0600", "VPN_READY_PUBLIC_KEY"):
            self.assertIn(value, shell)
    def test_reject_injection(self):
        with self.assertRaises(ValueError):
            render(KEY+"; touch /tmp/untrusted")

    def test_unenrolled_host(self):
        obj = json.loads(render(None).split("\n", 1)[1])
        self.assertEqual(obj["runcmd"][1], ["/usr/local/sbin/vpn-bootstrap", "UNENROLLED"])
