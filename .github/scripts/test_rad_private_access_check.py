"""Private access diagnostics separate failure categories without printing host data."""
import types
import unittest
from unittest.mock import Mock, patch

from rad_private_access_check import REMOTE


class PrivateAccessTests(unittest.TestCase):
    def setUp(self):
        self.ns = {"__name__": "remote_test"}
        exec(compile(REMOTE, "remote_probe", "exec"), self.ns)
        self.stack = [
            patch.dict(self.ns, {"build_opener": Mock()}),
            patch.object(self.ns["subprocess"], "check_output",
                         return_value=b'[{"addr_info":[{"local":"10.250.251.1","prefixlen":32}]}]'),
            patch.object(self.ns["socket"], "create_connection"),
            patch.object(self.ns["ssl"], "create_default_context"),
            patch.object(self.ns["http"].client,
                         "HTTPResponse"),
        ]
        mocks = []
        for patcher in self.stack:
            mocks.append(patcher.start())
            self.addCleanup(patcher.stop)
        _, self.address, self.connection, self.tls, self.response = mocks
        self.ns["build_opener"].return_value.open.return_value = manager(types.SimpleNamespace(status=200))
        self.ssh = Mock()
        self.connection_context = Mock()
        self.connection_context.__enter__ = Mock(return_value=self.connection_context)
        self.connection_context.__exit__ = Mock(return_value=False)
        self.ssh.recv.return_value = b"SSH-2.0-test"
        self.connection.side_effect = lambda addr, **kw: manager(self.ssh) if addr[1] == 22 else self.connection_context
        self.tls.return_value.wrap_socket.return_value = manager(Mock())
        self.response.return_value.status = 401

    def test_checks_expected_certificate_hostname_and_guest_denial(self):
        self.assertEqual(self.ns["verify"]("example.test"), 0)
        self.assertEqual(self.tls.return_value.wrap_socket.call_args.kwargs["server_hostname"], "example.test")
        self.response.return_value.status = 200
        self.assertEqual(self.ns["verify"]("example.test"), 46)

    def test_distinguishes_alias_ssh_and_tls_failure(self):
        self.address.return_value = b"[]"
        self.assertEqual(self.ns["verify"]("example.test"), 42)
        self.address.return_value = b'[{"addr_info":[{"local":"10.250.251.1","prefixlen":32}]}]'
        self.ssh.recv.return_value = b"not an SSH greeting"
        self.assertEqual(self.ns["verify"]("example.test"), 43)
        self.ssh.recv.return_value = b"SSH-2.0-test"
        self.tls.return_value.wrap_socket.side_effect = self.ns["ssl"].SSLCertVerificationError()
        self.assertEqual(self.ns["verify"]("example.test"), 45)


    def test_distinguishes_address_scoped_https_listener_from_local_reject(self):
        self.connection.side_effect = [manager(self.ssh), ConnectionRefusedError()]
        self.address.side_effect = [self.address.return_value, "LISTEN 0 4096 192.0.2.1:443 0.0.0.0:*", ""]
        self.assertEqual(self.ns["verify"]("example.test"), 47)
        self.connection.side_effect = [manager(self.ssh), ConnectionRefusedError()]
        self.address.side_effect = [self.address.return_value, "LISTEN 0 4096 0.0.0.0:443 0.0.0.0:*", ""]
        self.assertEqual(self.ns["verify"]("example.test"), 56)
        self.connection.side_effect = [manager(self.ssh), ConnectionRefusedError()]
        self.address.side_effect = [self.address.return_value, "", ""]
        with patch.object(self.ns["subprocess"], "run", return_value=types.SimpleNamespace(returncode=3)):
            self.assertEqual(self.ns["verify"]("example.test"), 55)


    def test_gateway_listener_only_reports_mode(self):
        for value, expected in (
            ("LISTEN 0 5 127.0.0.1:4002 0.0.0.0:*", "paper_listener_only"),
            ("LISTEN 0 5 127.0.0.1:4001 0.0.0.0:*", "live_listener_only"),
            ("", "no_listener"),
        ):
            with self.subTest(expected=expected):
                self.address.return_value = value
                self.assertEqual(self.ns["gateway_listener_mode"](), expected)

    def test_ferry_uses_existing_tls_name_and_requires_its_own_page(self):
        self.connection.side_effect = [self.connection_context]
        self.response.return_value.status = 200
        self.response.return_value.read.return_value = b"<title>Ferry Express</title>"
        self.assertEqual(self.ns["verify_ferry"]("ferry.example.test"), 0)
        self.assertEqual(self.tls.return_value.wrap_socket.call_args.kwargs["server_hostname"], "ferry.example.test")
        self.connection.side_effect = [self.connection_context]
        self.response.return_value.read.return_value = b"<title>Other app</title>"
        self.assertEqual(self.ns["verify_ferry"]("ferry.example.test"), 59)


def manager(value):
    from contextlib import nullcontext
    return nullcontext(value)


if __name__ == "__main__":
    unittest.main()
