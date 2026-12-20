import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))
spec = importlib.util.spec_from_file_location('rad_cloudflared_bootstrap', DEPLOY / 'bootstrap_cloudflared.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def settings():
    token = base64.b64encode(json.dumps({'a': 'synthetic-account', 't': 'synthetic-tunnel',
                                         's': 'synthetic-test-only'}).encode()).decode()
    return {'RELEASE_SHA': 'a'*40, 'RAD_DEPLOY_HOST': '10.0.1.5', 'RAD_DEPLOY_JUMP_HOST': '100.64.1.5',
            'RAD_CF_TUNNEL_TOKEN': token, 'RAD_OCI_ADMIN_SSH_KEY': 'not-a-real-key',
            'RAD_DEPLOY_KNOWN_HOSTS': 'not-a-real-host-key', 'RAD_DEPLOY_SSH_KEY': 'not-a-real-jump-key'}


class CloudflaredBootstrapTests(unittest.TestCase):
    def setUp(self):
        downloader = patch.object(module, "download_connector", return_value=b"synthetic-connector")
        downloader.start()
        self.addCleanup(downloader.stop)

    def test_valid_target_and_token(self):
        data = module.payload(settings())
        self.assertEqual(data['host'], '10.0.1.5')
        self.assertEqual(data['jump'], '100.64.1.5')
        self.assertEqual(data['token'], settings()['RAD_CF_TUNNEL_TOKEN'])

    def test_rejects_untrusted_targets_and_malformed_values(self):
        for key, value in [('RAD_DEPLOY_HOST', '203.0.113.1'), ('RAD_DEPLOY_JUMP_HOST', '203.0.113.1'),
                           ('RELEASE_SHA', 'wrong'), ('RAD_CF_TUNNEL_TOKEN', 'x; unsafe'),
                           ('RAD_CF_TUNNEL_TOKEN', settings()['RAD_CF_TUNNEL_TOKEN']+'\n')]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    module.payload({**settings(), key: value})

    def test_remote_script_never_passes_token_in_command_arguments(self):
        with patch.dict(os.environ, settings(), clear=True), patch.object(module.subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'', b'')
            module.main()
        args, kwargs = run.call_args
        self.assertTrue('StrictHostKeyChecking=yes' in args[0])
        self.assertEqual(args[0][-1], 'sudo -n python3 -')
        token = settings()['RAD_CF_TUNNEL_TOKEN']
        self.assertNotIn(token, ' '.join(args[0]))
        self.assertIn(token, kwargs['input'].decode())
        compile(kwargs['input'].decode(), 'remote-connector', 'exec')
        self.assertIn(base64.b64encode(b'synthetic-connector').decode(), kwargs['input'].decode())
        self.assertIn(module.CONNECTOR_SHA256, kwargs['input'].decode())
        self.assertIn('LoadCredential=tunnel-token:/etc/rad-cloudflared/token', module.REMOTE)
        self.assertIn('--token-file %d/tunnel-token', module.REMOTE)
        self.assertIn('--metrics 127.0.0.1:49312', module.REMOTE)

    def test_failure_does_not_emit_remote_diagnostics(self):
        with patch.dict(os.environ, settings(), clear=True), patch.object(module.subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 1, b'', b'diagnostic-not-for-public-logs')
            with self.assertRaisesRegex(SystemExit, '^Private connector setup failed$'):
                module.main()

    def test_remote_stage_status_is_preserved_without_diagnostic_text(self):
        for remote_code, public_code in [(255, 24), *[(n, n) for n in range(30, 40)]]:
            with self.subTest(remote_code=remote_code), patch.dict(os.environ, settings(), clear=True), patch.object(module.subprocess, 'run') as run:
                run.return_value = subprocess.CompletedProcess([], remote_code, b'private stdout', b'private stderr')
                with self.assertRaises(SystemExit) as error:
                    module.main()
                self.assertEqual(error.exception.code, public_code)

    def test_remote_preflight_failure_emits_only_a_stage_code(self):
        from unittest.mock import patch as mock_patch
        script = module.REMOTE.replace('__DATA__', repr(json.dumps({'revision': 'a'*40, 'token': 'private-test-token'})))
        with mock_patch('os.geteuid', return_value=1000):
            with self.assertRaises(SystemExit) as error:
                exec(compile(script, 'remote-connector', 'exec'), {})
        self.assertEqual(error.exception.code, 30)


class ConnectorIntegrityTests(unittest.TestCase):
    def test_download_accepts_only_pinned_checksum(self):
        payload = b"synthetic-connector"
        with patch.object(module, "urlopen") as fetch, patch.object(
            module, "CONNECTOR_SHA256", hashlib.sha256(payload).hexdigest()
        ):
            fetch.return_value.__enter__.return_value.read.return_value = payload
            self.assertEqual(module.download_connector(), payload)
            fetch.assert_called_once_with(module.CONNECTOR_URL, timeout=120)
            fetch.return_value.__enter__.return_value.read.return_value = b"tampered"
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                module.download_connector()

    def test_remote_rejects_tampered_binary_before_installation(self):
        # Load definitions without running the privileged entry point.
        namespace = {}
        exec(module.REMOTE.split("\ntry:\n    setup(", 1)[0], namespace)
        with patch("platform.machine", return_value="aarch64"), patch.dict(
            namespace, {"protected_write": unittest.mock.Mock()}
        ):
            with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                namespace["install_vendor_connector"]({
                    "connector": base64.b64encode(b"tampered").decode(),
                    "connector_sha256": hashlib.sha256(b"expected").hexdigest(),
                })
            namespace["protected_write"].assert_not_called()

    def test_remote_rejects_non_arm_server(self):
        namespace = {}
        exec(module.REMOTE.split("\ntry:\n    setup(", 1)[0], namespace)
        with patch("platform.machine", return_value="x86_64"):
            with self.assertRaisesRegex(RuntimeError, "ARM64"):
                namespace["install_vendor_connector"]({})


class PrivateAddressTests(unittest.TestCase):
    def setUp(self):
        self.remote = {}
        exec(module.REMOTE.split("\ntry:\n    setup(", 1)[0], self.remote)
        self.helper = {"__name__": "test_address"}
        exec(self.remote["ADDRESS_HELPER"], self.helper)
        self.verify = self.helper["verify_conflict"]

    def test_unrelated_interfaces_and_default_route_are_safe(self):
        self.verify([{"ifname": "eth0", "addr_info": [
            {"family": "inet", "local": "10.0.1.5", "prefixlen": 24}
        ]}], [{"dst": "default"}, {"dst": "10.0.1.0/24", "dev": "eth0"}])

    def test_existing_subnet_or_exact_alias_is_rejected(self):
        for ip, prefix in [("10.250.251.2", 24), ("10.250.251.1", 32)]:
            with self.subTest(ip=ip), self.assertRaisesRegex(RuntimeError, "overlaps"):
                self.verify([{"ifname": "eth0", "addr_info": [
                    {"family": "inet", "local": ip, "prefixlen": prefix}
                ]}], [])
        with self.assertRaisesRegex(RuntimeError, "overlaps"):
            self.verify([], [{"dst": "10.250.0.0/16", "dev": "other"}])

    def test_only_verified_owned_loopback_alias_can_be_reused(self):
        interfaces = [{"ifname": "lo", "addr_info": [
            {"family": "inet", "local": "10.250.251.1", "prefixlen": 32}
        ]}]
        routes = [{"dst": "10.250.251.1", "dev": "lo", "type": "local"}]
        self.verify(interfaces, routes, owned=True)
        with self.assertRaisesRegex(RuntimeError, "overlaps"):
            self.verify(interfaces, routes)
        with self.assertRaisesRegex(RuntimeError, "overlaps"):
            self.verify(interfaces, routes + [{"dst": "10.250.251.0/24", "dev": "other"}], owned=True)

    def test_firewall_only_allows_alias_ports_and_established_loopback_replies(self):
        calls = []
        def run(*args):
            calls.append(args)
            return b"[]" if "-j" in args else b""
        with patch.dict(self.helper, {"run": run}), patch("subprocess.run") as process:
            process.side_effect = [
                subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0),
                subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0),
                subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0),
            ]
            self.helper["main"]()
            inserts = [call.args[0] for call in process.call_args_list if "-I" in call.args[0]]
            self.assertEqual(len(inserts), 3)
            self.assertTrue(all("10.250.251.1/32" in args for args in inserts))
            self.assertIn("DROP", inserts[0])
            self.assertIn("22,443", inserts[1])
            self.assertIn("ESTABLISHED,RELATED", inserts[2])
            self.assertTrue(all("lo" in args for args in inserts[1:]))
            self.assertEqual(calls[-1], ("/usr/sbin/ip", "address", "add", "10.250.251.1/32", "dev", "lo"))

    def test_private_address_failure_codes_stay_redacted(self):
        for code in (40, 41, 42):
            with self.subTest(code=code), patch.dict(os.environ, settings(), clear=True), patch.object(
                module, "download_connector", return_value=b"synthetic"
            ), patch.object(module.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], code, b"private stdout", b"private stderr")
                with self.assertRaises(SystemExit) as error:
                    module.main()
                self.assertEqual(error.exception.code, code)


if __name__ == '__main__':
    unittest.main()
