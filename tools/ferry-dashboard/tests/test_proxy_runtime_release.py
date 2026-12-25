"""Offline fault injection for the existing Ferry-only runtime release."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

spec=importlib.util.spec_from_file_location("proxy_runtime_release",Path(__file__).resolve().parents[1]/"deploy"/"proxy_runtime_release.py")
runtime=importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.source=self.root/"proxy.py"
        self.source.write_bytes(b"VERSION=1\n")
        self.drop=self.root/"service.d"/"10-private-diagnostics.conf"
        self.other=self.root/"untouched"
        self.other.write_text("must stay")
        self.service=Mock()
        self.health=Mock()
        self.diag=Mock()

    def apply(self):
        return runtime.apply_release(b"VERSION=2\n",self.source,self.drop,self.service,self.health,self.diag,clock=lambda:100)

    def test_only_proxy_and_fixed_drop_in_and_idempotent(self):
        self.assertEqual(self.apply(),"verified")
        self.assertEqual(self.source.read_bytes(),b"VERSION=2\n")
        self.assertEqual(self.drop.read_bytes(),runtime.DROP_IN)
        self.assertEqual(self.other.read_text(),"must stay")
        self.service.restart.assert_called_once()
        self.diag.assert_called_once_with(100)
        self.assertEqual(self.apply(),"unchanged")
        self.service.restart.assert_called_once()
        self.diag.assert_called_with(None)

    def test_health_failure_restores_exact_previous_files(self):
        self.health.side_effect=[None,*[RuntimeError("not ready")]*5,None]
        with patch.object(runtime.time,"sleep"),self.assertRaisesRegex(RuntimeError,"previous runtime restored"):
            self.apply()
        self.assertEqual(self.source.read_bytes(),b"VERSION=1\n")
        self.assertFalse(self.drop.exists())
        self.assertEqual(self.service.restart.call_count,2)
        self.assertEqual(self.other.read_text(),"must stay")

    def test_diag_failure_restores_previous_override(self):
        self.drop.parent.mkdir()
        self.drop.write_bytes(runtime.DROP_IN)
        self.diag.side_effect=RuntimeError("not private")
        with patch.object(runtime.time,"sleep"),self.assertRaisesRegex(RuntimeError,"previous runtime restored"):
            self.apply()
        self.assertEqual(self.source.read_bytes(),b"VERSION=1\n")
        self.assertEqual(self.drop.read_bytes(),runtime.DROP_IN)

    def test_failed_existing_health_and_unexpected_override_make_no_changes(self):
        self.health.side_effect=RuntimeError("baseline unavailable")
        with self.assertRaisesRegex(RuntimeError,"baseline unavailable"):
            self.apply()
        self.service.restart.assert_not_called()
        self.assertFalse(self.drop.exists())
        self.drop.parent.mkdir()
        self.drop.write_text("unrelated configuration")
        with self.assertRaisesRegex(RuntimeError,"override differs"):
            self.apply()
        self.assertEqual(self.drop.read_text(),"unrelated configuration")
        self.assertEqual(self.source.read_bytes(),b"VERSION=1\n")
        self.service.restart.assert_not_called()

    def test_service_contract_no_other_unit_commands(self):
        p=runtime.FerryService()
        values={"FragmentPath":"/etc/systemd/system/ferry-express.service","ActiveState":"active",
                "DynamicUser":"yes","ProtectSystem":"strict","ExecStart":"{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 /opt/ferry-express/proxy.py ; }",
                "StateDirectory":""}
        with patch.object(p,"property",side_effect=values.__getitem__):
            p.preflight()
            values["StateDirectory"]="different"
            with self.assertRaisesRegex(RuntimeError,"Other state directory"):
                p.preflight()
        with patch.object(runtime.subprocess,"run") as run:
            p.restart()
            self.assertEqual([c.args[0] for c in run.call_args_list],[
                ["systemctl","daemon-reload"],["systemctl","restart","ferry-express.service"]])

    def test_private_log_acceptance_rejects_missing_or_stale_startup(self):
        from datetime import datetime,timezone
        import json
        state=self.root/"state"
        state.mkdir(mode=0o700)
        stamp=datetime.now(timezone.utc)
        log=state/(stamp.date().isoformat()+".jsonl")
        log.write_text(json.dumps({"event":"startup","component":"ferry_proxy","at":stamp.isoformat()})+"\n")
        runtime.verify_private_log(state,stamp.timestamp())
        with self.assertRaisesRegex(RuntimeError,"Fresh diagnostic"):
            runtime.verify_private_log(state,stamp.timestamp()+100)
        state.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError,"Private diagnostic directory"):
            runtime.verify_private_log(state)


if __name__=="__main__":
    unittest.main()
