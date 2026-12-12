import importlib.util
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch
import subprocess

DEPLOY = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location("rad_deploy_" + name, DEPLOY / (name + ".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


receiver, package = module("receiver"), module("package")
SHA, OLD = "a" * 40, "b" * 40


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        (self.source / "rad").mkdir(parents=True)
        (self.source / "site").mkdir()
        (self.source / "rad/__init__.py").write_text("")
        (self.source / "rad/server.py").write_text("raise RuntimeError('must never execute as root')")
        for name in package.STATIC:
            (self.source / "site" / name).write_text("new-" + name)
        (self.source / "private").mkdir()
        (self.source / "private/secret.json").write_text("DO NOT SHIP")
        (self.source / "rad/ignored.env").write_text("DO NOT SHIP")
        self.output = self.root / "release.tar.gz"
        package.build(self.source, SHA, self.output)
        self.raw = self.output.read_bytes()
        self.base = self.root / "installed"
        self.base.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(receiver, "BASE", self.base).start()

    def change_archive(self, name, content=b"unexpected", link=None):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as target:
            with tarfile.open(fileobj=io.BytesIO(self.raw), mode="r:gz") as source:
                for member in source:
                    target.addfile(member, source.extractfile(member))
            extra = tarfile.TarInfo(name)
            extra.size = len(content)
            if link:
                extra.type, extra.linkname, extra.size = tarfile.SYMTYPE, link, 0
            target.addfile(extra, None if link else io.BytesIO(content))
        return output.getvalue()

    def old_release(self):
        old = self.base / "releases" / OLD
        old.mkdir(parents=True)
        (self.base / "current").symlink_to(old)
        return old

    def test_package_roundtrip_excludes_secrets_and_tests(self):
        for name in ("engine.py", "journal.py"):
            (self.source / "rad" / name).write_text("raise RuntimeError('retired trading code')")
        output = self.source.parent / "readonly-test.tar.gz"
        package.build(self.source, SHA, output)
        self.raw = output.read_bytes()
        revision, files, manifest = receiver.unpack(self.raw)
        self.assertEqual(revision, SHA)
        self.assertNotIn("private/secret.json", files)
        self.assertNotIn("rad/ignored.env", files)
        self.assertNotIn("rad/engine.py", files)
        self.assertNotIn("rad/journal.py", files)
        self.assertEqual(set(manifest["files"]), set(files))

    def test_rejects_traversal_links_duplicates_and_unexpected_files(self):
        for name, link in [("../secret", None), ("rad/server.py", None),
                           ("site/symlink", "/etc/passwd"), ("site/app.js", "/etc/passwd"),
                           ("private/config.json", None), ("rad/evil.env", None)]:
            with self.subTest(name=name, link=link):
                with self.assertRaises(receiver.DeploymentError):
                    receiver.deploy(self.change_archive(name, link=link))
        self.assertEqual(list(self.base.iterdir()), [])

    def test_phone_viewer_assets_are_reviewed_and_old_releases_remain_valid(self):
        names = {Path(name).name for name in receiver.OPTIONAL_STATIC}
        with patch.object(package, 'STATIC', package.STATIC - names):
            package.build(self.source, SHA, self.output)
        receiver.unpack(self.output.read_bytes())
        for name in names:
            (self.source / 'site' / name).write_text('synthetic viewer asset')
        with patch.object(package, 'STATIC', package.STATIC | names):
            package.build(self.source, SHA, self.output)
        _, files, _ = receiver.unpack(self.output.read_bytes())
        self.assertTrue(receiver.OPTIONAL_STATIC <= files.keys())
        with self.assertRaises(receiver.DeploymentError):
            receiver.unpack(self.change_archive('site/unreviewed.html'))

    def test_rejects_checksum_mismatch(self):
        (self.source / "rad/extra.py").write_text("pass")
        raw = self.change_archive("rad/extra.py", b"pass")
        with self.assertRaises(receiver.DeploymentError):
            receiver.deploy(raw)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_rejects_compressed_bomb_and_invalid_tar(self):
        import gzip
        for raw in (b"not gzip", gzip.compress(b"x" * (receiver.LIMIT + 1))):
            with self.assertRaises(receiver.DeploymentError):
                receiver.deploy(raw)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_rejects_invalid_revision_and_source_symlinks(self):
        with self.assertRaises(ValueError):
            package.build(self.source, "../etc", self.output)
        (self.source / "rad/server.py").unlink()
        (self.source / "rad/server.py").symlink_to(self.source / "rad/__init__.py")
        with self.assertRaises(ValueError):
            package.build(self.source, SHA, self.output)

    def test_success_and_idempotent_rerun_preserve_runtime_state(self):
        old = self.old_release()
        state = self.base / "submission-fence.json"
        state.write_text('{"pending":"must-survive"}')
        with patch.object(receiver, "restart") as restart, patch.object(receiver, "healthy", return_value=True):
            receiver.deploy(self.raw)
            receiver.deploy(self.raw)
        self.assertEqual(restart.call_count, 2)
        self.assertEqual((self.base / "current").resolve().name, SHA)
        self.assertEqual((self.base / "previous").resolve(), old)
        self.assertEqual(state.read_text(), '{"pending":"must-survive"}')
        self.assertEqual((self.base / "current/rad/server.py").read_bytes(),
                         (self.source / "rad/server.py").read_bytes())

    def test_static_only_release_preserves_running_backend(self):
        with patch.object(receiver, "restart") as restart, patch.object(receiver, "healthy", return_value=True), patch.object(receiver, "live_static_supported", return_value=True):
            receiver.deploy(self.raw)
            restart.assert_called_once()
            restart.reset_mock()
            (self.source / "site/style.css").write_text("new css")
            package.build(self.source, OLD, self.output)
            receiver.deploy(self.output.read_bytes())
            restart.assert_not_called()
            self.assertEqual((self.base / "current/site/style.css").read_text(), "new css")

    def test_static_only_health_failure_rolls_back_without_restart(self):
        with patch.object(receiver, "restart") as restart, patch.object(receiver, "healthy", side_effect=[True, False]), patch.object(receiver, "live_static_supported", return_value=True):
            receiver.deploy(self.raw)
            restart.reset_mock()
            (self.source / "site/style.css").write_text("bad css")
            package.build(self.source, OLD, self.output)
            with self.assertRaises(receiver.DeploymentError):
                receiver.deploy(self.output.read_bytes())
            restart.assert_not_called()
            self.assertEqual((self.base / "current").resolve().name, SHA)

    def test_backend_change_still_restarts(self):
        with patch.object(receiver, "restart") as restart, patch.object(receiver, "healthy", return_value=True), patch.object(receiver, "live_static_supported", return_value=True):
            receiver.deploy(self.raw)
            restart.reset_mock()
            (self.source / "rad/server.py").write_text("pass")
            package.build(self.source, OLD, self.output)
            receiver.deploy(self.output.read_bytes())
            restart.assert_called_once()

    def test_failed_health_rolls_back_without_replacing_fence(self):
        old = self.old_release()
        state = self.base / "submission-fence.json"
        state.write_text("newest broker request")
        with patch.object(receiver, "restart") as restart, patch.object(receiver, "healthy", return_value=False):
            with self.assertRaises(receiver.DeploymentError):
                receiver.deploy(self.raw)
        self.assertEqual(restart.call_count, 2)
        self.assertEqual((self.base / "current").resolve(), old)
        self.assertEqual(state.read_text(), "newest broker request")

    def test_restart_failure_rolls_back(self):
        old = self.old_release()
        with patch.object(receiver, "restart", side_effect=[subprocess.CalledProcessError(1, "systemctl"), None]):
            with self.assertRaises(receiver.DeploymentError):
                receiver.deploy(self.raw)
        self.assertEqual((self.base / "current").resolve(), old)

    def test_first_release_failure_stops_service_and_removes_pointer(self):
        with patch.object(receiver, "restart"), patch.object(receiver, "healthy", return_value=False), patch.object(receiver.subprocess, "run") as run:
            with self.assertRaises(receiver.DeploymentError):
                receiver.deploy(self.raw)
        self.assertFalse((self.base / "current").exists())
        self.assertIn("stop", run.call_args.args[0])

    def test_existing_release_tampering_is_not_overwritten(self):
        with patch.object(receiver, "restart"), patch.object(receiver, "healthy", return_value=True):
            receiver.deploy(self.raw)
            (self.base / "current/rad/server.py").write_text("tampered")
            with self.assertRaises(receiver.DeploymentError):
                receiver.deploy(self.raw)
        self.assertEqual((self.base / "current/rad/server.py").read_text(), "tampered")

    def test_ci_transport_pins_host_key_streams_archive_and_cleans_key(self):
        import os
        tools = self.root / "bin"
        tools.mkdir()
        log, payload = self.root / "ssh-log", self.root / "ssh-stdin"
        fake = tools / "ssh"
        fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$SSH_TEST_LOG"\ncat > "$SSH_TEST_PAYLOAD"\n')
        fake.chmod(0o755)
        environment = dict(os.environ, PATH=str(tools)+":"+os.environ["PATH"],
                           RAD_DEPLOY_HOST="100.64.0.10", RAD_DEPLOY_SSH_KEY="synthetic key",
                           RAD_DEPLOY_KNOWN_HOSTS="synthetic known host", SSH_TEST_LOG=str(log),
                           SSH_TEST_PAYLOAD=str(payload))
        result = subprocess.run(["bash", str(DEPLOY / "ci.sh"), str(self.output)],
                                env=environment, capture_output=True, check=True)
        args = log.read_text().splitlines()
        self.assertIn("StrictHostKeyChecking=yes", args)
        self.assertIn("BatchMode=yes", args)
        self.assertEqual(args[-1], "rad-deploy@100.64.0.10")
        self.assertEqual(payload.read_bytes(), self.raw)
        self.assertFalse(Path(args[args.index("-i")+1]).exists())
        self.assertNotIn(b"synthetic key", result.stdout+result.stderr)
        environment["RAD_DEPLOY_HOST"] = "-oProxyCommand=evil"
        result = subprocess.run(["bash", str(DEPLOY / "ci.sh"), str(self.output)],
                                env=environment, capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_real_http_health_requires_matching_static_release(self):
        asset = [b"old app"]
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"service":"rad-trader"}).encode()
                                 if self.path == "/health" else asset[0])
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(receiver, "HEALTH_ORIGIN", "http://127.0.0.1:" + str(server.server_port)), patch.object(receiver.time, "sleep"), patch.object(receiver.subprocess, "run"):
                self.assertFalse(receiver.healthy({"site/app.js": b"new app"}))
                asset[0] = b"new app"
                self.assertTrue(receiver.healthy({"site/app.js": b"new app"}))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()

