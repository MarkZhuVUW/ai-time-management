"""Verify reset boundaries without contacting or changing any host."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from rad_private_https_relay import REMOTE


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ns = {"__name__": "relay_test"}
        exec(compile(REMOTE, "relay", "exec"), self.ns)
        self.guest, self.run = Mock(return_value=True), Mock()
        self.ns.update(ROOT=self.root, PREFERRED_EXEC=("/usr/bin/true",),
                       guest_is_protected=self.guest, run=self.run)
        p = patch.object(self.ns["socket"], "create_connection", side_effect=ConnectionRefusedError())
        p.start()
        self.addCleanup(p.stop)
        self.config = {"upstream": "10.20.1.2", "tls_name": "existing.example.test"}

    def test_pins_listener_to_alias_and_leaves_auth_and_upstream_certificate_intact(self):
        self.assertEqual(self.ns["main"](self.config), 0)
        self.assertIn("ListenStream=10.250.251.1:443", (self.root/"rad-private-https.socket").read_text())
        self.assertIn("10.20.1.2:443", (self.root/"rad-private-https.service").read_text())
        self.assertEqual([args.args for args in self.guest.call_args_list],
                         [("10.20.1.2", "existing.example.test"), ("10.250.251.1", "existing.example.test")])
        self.assertFalse(any("caddy" in " ".join(call.args) for call in self.run.call_args_list))

    def test_does_not_touch_host_if_upstream_is_unprotected(self):
        self.guest.return_value = False
        self.assertEqual(self.ns["main"](self.config), 63)
        self.run.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_removes_only_its_own_files_if_private_check_fails(self):
        original = self.root/"existing.service"
        original.write_text("untouched")
        self.guest.side_effect = [True, False]
        self.assertEqual(self.ns["main"](self.config), 65)
        self.assertEqual(list(self.root.iterdir()), [original])
        self.assertEqual(original.read_text(), "untouched")

    def test_never_overwrites_existing_nonmatching_unit(self):
        original = self.root/"rad-private-https.socket"
        original.write_text("untouched")
        self.assertEqual(self.ns["main"](self.config), 64)
        self.run.assert_not_called()
        self.assertEqual(original.read_text(), "untouched")
