"""Production package includes the complete, independently versioned PWA shell."""
import importlib.util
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
            for broken in [names - {"pwa.mjs"}, names | {"private.env"}]:
                with self.assertRaisesRegex(ValueError, "Unexpected Ferry staged assets"):
                    install.verify_site_assets(broken)
            worker=(a/"sw.js").read_text()
            self.assertRegex(worker,r"CACHE=PREFIX\+'[0-9a-f]{16}'")
            for item in re.search(r"const FILES=\[(.*?)\]",worker).group(1).split(","):
                self.assertTrue((a/item.strip("'")).exists(),item)
            with patch.dict(stage.os.environ, {"FERRY_REALTIME_URL": "https://example.test/live"}):
                stage.stage(c)
            self.assertNotEqual((a/"sw.js").read_bytes(), (c/"sw.js").read_bytes())

if __name__ == "__main__":
    unittest.main()
