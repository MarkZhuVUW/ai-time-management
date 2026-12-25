"""Production package includes the complete, independently versioned PWA shell."""
import base64
import importlib.util
from contextlib import nullcontext
from unittest.mock import Mock
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("stage", Path(__file__).resolve().parents[1]/"scripts/stage.py")
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)

deploy_spec = importlib.util.spec_from_file_location("install", Path(__file__).resolve().parents[1]/"deploy/install.py")
install = importlib.util.module_from_spec(deploy_spec)
deploy_spec.loader.exec_module(install)

class StageTests(unittest.TestCase):
    def test_offline_shell_and_version(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(stage.urllib.request, "urlopen", side_effect=OSError("offline")), patch.dict(stage.os.environ, {"FERRY_REALTIME_URL": ""}):
            a,b,c=(Path(tmp)/name for name in ("a","b","c"))
            stage.stage(a)
            stage.stage(b)
            self.assertEqual((a/"sw.js").read_bytes(), (b/"sw.js").read_bytes())
            self.assertTrue((a/"pwa.mjs").is_file())
            names = {item.name for item in a.iterdir()}
            install.verify_site_assets(names)
            install.verify_site_assets(names | {"schedule.json"})
            for broken in [names - {"pwa.mjs"}, names - {"diagnostics.mjs"}, names | {"private.env"}]:
                with self.assertRaisesRegex(ValueError, "Unexpected Ferry staged assets"):
                    install.verify_site_assets(broken)
            worker=(a/"sw.js").read_text()
            self.assertRegex(worker,r"CACHE=PREFIX\+'[0-9a-f]{16}'")
            for item in re.search(r"const FILES=\[(.*?)\]",worker).group(1).split(","):
                self.assertTrue((a/item.strip("'")).exists(),item)
            with patch.dict(stage.os.environ, {"FERRY_REALTIME_URL": "https://example.test/live"}):
                stage.stage(c)
            self.assertNotEqual((a/"sw.js").read_bytes(), (c/"sw.js").read_bytes())

    def test_frontend_only_does_not_touch_runtime_or_fetch_new_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            release=root/"release"
            with patch.object(stage.urllib.request, "urlopen") as download:
                stage.stage(release, frontend_only=True)
                download.assert_not_called()
            self.assertFalse((release/"schedule.json").exists())
            files={p.name:base64.b64encode(p.read_bytes()).decode()
                   for p in release.iterdir() if p.name!="realtime-config.mjs"}
            install.verify_site_assets(files,frontend_only=True)
            for unexpected in ("realtime-config.mjs","schedule.json","proxy.py"):
                with self.assertRaisesRegex(ValueError,"Unexpected Ferry staged assets"):
                    install.verify_site_assets({**files,unexpected:""},frontend_only=True)
            service=root/"existing"
            site=service/"site"
            site.mkdir(parents=True)
            runtime={site/"realtime-config.mjs":b"existing config",
                     site/"schedule.json":b"existing schedule",
                     service/"proxy.py":b"existing proxy"}
            for p,data in runtime.items():
                p.write_bytes(data)
            script=install.render_remote({
                "host":"ferry-192-0-2-1.sslip.io","frontend_only":True,"files":files,
            })
            tls = Mock()
            tls.sendall = Mock()
            response = Mock(status=200)
            def body(_):
                requested = tls.sendall.call_args.args[0].split()[1].decode()
                return (release / (requested.lstrip("/") or "index.html")).read_bytes()
            response.read.side_effect = body
            with patch("pathlib.Path",side_effect=lambda p: service if p=="/opt/ferry-express" else Path(p)), \
                 patch.object(install.os,"geteuid",return_value=0), \
                 patch.object(install.subprocess,"run") as run, \
                 patch("socket.create_connection",return_value=nullcontext(Mock())) as connect, \
                 patch("ssl.create_default_context") as tls_factory, \
                 patch("http.client.HTTPResponse",return_value=response):
                tls_factory.return_value.wrap_socket.return_value = nullcontext(tls)
                with self.assertRaises(SystemExit) as done:
                    exec(compile(script,"remote_installer","exec"),{})
                self.assertEqual(done.exception.code,0)
                run.assert_not_called()
                self.assertTrue(all(call.args[0] == ("127.0.0.1",443) for call in connect.call_args_list))
                self.assertEqual(connect.call_count,6)
                self.assertEqual(tls_factory.return_value.wrap_socket.call_args.kwargs["server_hostname"],
                                 "ferry-192-0-2-1.sslip.io")
            for p,data in runtime.items():
                self.assertEqual(p.read_bytes(),data)
            for name in files:
                self.assertEqual((site/name).read_bytes(),(release/name).read_bytes())

if __name__ == "__main__":
    unittest.main()
