import importlib.util
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch, Mock
import sys

ROOT=Path(__file__).parent

def import_file(name,filename):
    spec=importlib.util.spec_from_file_location(name,ROOT/filename)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def check(value,message):
    if not value:raise RuntimeError(message)

class FixtureRuntime:
    def __init__(self,*args):
        self.root=Path(args[0]);self.installation=self.root
        self.env={"HOME":str(self.root/"home"),"DISPLAY":":1","XAUTHORITY":"/tmp/test-display","UNRELATED":"private"}
        self.closed=False;self.started=False
    def close(self):self.closed=True

with patch.dict(sys.modules,{"paper_credentialed_browser":types.SimpleNamespace(
        LocalRuntime=FixtureRuntime,check=check,port_closed=lambda p: True,stage=lambda s:None,run_browser=lambda *a,**kw:None)}):
    candidate=import_file("candidate","rad-paper-service-diagnostic.py")
timer=import_file("timer","rad-paper-timer-layout.py")

class CandidateTests(unittest.TestCase):
    def runtime(self,root):
        # Construct only the fixture. Hosted VM/credential checks independently
        # tested below, without any service or broker.
        runtime=object.__new__(candidate.IsolatedServiceRuntime)
        FixtureRuntime.__init__(runtime,root)
        runtime.unit="rad-paper-handoff-fixture";runtime.unit_started=False;runtime.layout_reported=False;runtime.timed=False
        return runtime
    def test_refuses_nonhosted_and_credential_environment(self):
        with patch.dict(candidate.os.environ,{},clear=True):
            with self.assertRaises(RuntimeError):
                candidate.IsolatedServiceRuntime("/tmp")
        with patch.dict(candidate.os.environ,{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted",
                    "RAD_PAPER_ACCEPTANCE_CREDENTIALS":"fake"},clear=True),patch.object(candidate.Path,"read_text",return_value="systemd\n"):
            with self.assertRaisesRegex(RuntimeError,"credential"):
                candidate.IsolatedServiceRuntime("/tmp")
    def test_candidate_only_explicit_environment_and_own_unit(self):
        with tempfile.TemporaryDirectory() as d:
            rt=self.runtime(d)
            with patch.object(candidate,"run",side_effect=["","cgroup","control-group","always","active"]) as run,patch.object(candidate.subprocess,"Popen"):
                rt.call("prepare","primary")
                cmd=run.call_args_list[0].args
                self.assertIn("--property=ExitType=cgroup",cmd)
                self.assertIn("--property=KillMode=control-group",cmd)
                self.assertIn("--property=Restart=always",cmd)
                self.assertIn("--unit=rad-paper-handoff-fixture",cmd)
                self.assertEqual(sum(x.startswith("--setenv=") for x in cmd),4)
                self.assertIn("--setenv=TZ=UTC",cmd)
                self.assertNotIn("private",str(cmd))
                rt.call("ensure","primary")
                with self.assertRaises(RuntimeError):rt.call("prepare","primary")
                with self.assertRaises(ValueError):rt.call("prepare","live")
    def test_close_own_unit_and_parent_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            rt=self.runtime(d);rt.unit_started=True
            with patch.object(candidate,"run") as call,patch.object(candidate.time,"sleep"),patch.object(rt,"stopped",return_value=True):
                rt.close()
                call.assert_called_once_with("sudo","systemctl","stop","rad-paper-handoff-fixture")
                self.assertTrue(rt.closed)
    def test_timer_layout_validates_only_fixed_counts(self):
        with tempfile.TemporaryDirectory() as d:
            rt=self.runtime(d)
            path=rt.root/"home"/".rad-paper-timer-layout";path.parent.mkdir();path.write_text("1,2,3,0")
            with patch("builtins.print") as output:
                rt.report_layout();rt.report_layout()
                self.assertEqual(output.call_count,1)
                self.assertIn('"date_spinners": 1',output.call_args.args[0])
            rt.layout_reported=False;path.write_text("private data")
            with self.assertRaises(RuntimeError):rt.report_layout()
    def test_operator_zone_marker_rejects_raw_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as d:
            rt=self.runtime(d)
            path=rt.root/"home"/".rad-paper-operator-zone";path.parent.mkdir()
            for category in ("operator_matches_jvm","operator_differs_jvm","zone_unidentified"):
                path.write_text(category);rt.operator_reported=False
                with patch("builtins.print") as output:
                    rt.report_operator_zone();rt.report_operator_zone()
                    self.assertEqual(output.call_count,1);self.assertIn(category,output.call_args.args[0])
            for invalid in ("arbitrary zone value","x"*65):
                path.write_text(invalid);rt.operator_reported=False
                with patch("builtins.print") as output,self.assertRaises(RuntimeError):
                    rt.report_operator_zone();output.assert_not_called()
    def test_timer_instrumentation_exact_anchor_and_paper_guard(self):
        base="before\n"+timer.ANCHOR+"\nafter"
        out=timer.instrument(base)
        self.assertIn("lastSubmitPaper && account.matches",out)
        self.assertIn("sessionSettingsTitle(config,account)",out)
        self.assertIn("StandardOpenOption.CREATE_NEW",out)
        self.assertEqual(out.count(timer.ANCHOR),1)
        for broken in ("",base+base):
            with self.assertRaises(ValueError):timer.instrument(broken)


# The timed bridge opt-in is a test-only flag; the normal fixture remains intact.
class TimerOptInTests(unittest.TestCase):
    def test_timed_instrumentation_keeps_paper_guard_and_requires_exact_anchors(self):
        base=timer.FIELD_ANCHOR+"\n"+timer.ANCHOR+"\n"+timer.SET_ANCHOR+"\n"+timer.LOGIN_ANCHOR
        output=timer.instrument(base,timed=True)
        self.assertIn('Boolean.getBoolean("rad.paper.timer.test") && lastSubmitPaper',output)
        self.assertIn('timerFields.size()!=1',output)
        self.assertIn('.rad-paper-timer-verified',output)
        self.assertIn('LocalTime.now(testPaperOperatorZone)',output)
        self.assertIn('Boolean.getBoolean("rad.paper.timer.test") && paper',output)
        self.assertIn('testPaperMode(visibleComponents(window))',output)
        self.assertLess(output.index('testOperatorZone(window,components)'),output.index(timer.LOGIN_ANCHOR))
        with self.assertRaises(ValueError):timer.instrument(base.replace(timer.LOGIN_ANCHOR,""),timed=True)
        with self.assertRaises(ValueError):timer.instrument(timer.ANCHOR,timed=True)

class TimedRecoveryTests(unittest.TestCase):
    def test_one_login_then_same_verified_paper_identity_after_listener_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            rt=types.SimpleNamespace(root=Path(d),unit="rad-paper-handoff-fixture",timed=True)
            marker=rt.root/"home"/".rad-paper-timer-verified";marker.parent.mkdir();marker.write_text("verified_utc")
            (marker.parent/".rad-paper-operator-zone").write_text("operator_differs_jvm")
            paper_reads=iter([True,False,True])
            rt.listener=lambda port: next(paper_reads) if port==4002 else False
            rt.paper_listener_owner=lambda: None
            broker=Mock();broker.history_identity.return_value="DU123";broker.snapshot.return_value={"authenticated":True}
            target=types.SimpleNamespace(engine=types.SimpleNamespace(broker=broker))
            with patch.dict(sys.modules,{"rad.account_identity":types.SimpleNamespace(paper_account_id=lambda a:a.startswith("DU"))}),patch.object(candidate,"ORIGINAL_BROWSER") as original,patch.object(candidate,"run",return_value="0"),patch.object(candidate.time,"sleep"):
                candidate.timed_browser("http://127.0.0.1","owner","fixture",rt,[target])
                original.assert_called_once()
                broker.snapshot.assert_called_once()
    def test_owner_change_in_same_unit_detects_restart_without_sampling_port_gap(self):
        with tempfile.TemporaryDirectory() as d:
            rt=types.SimpleNamespace(root=Path(d),unit="rad-paper-handoff-fixture",timed=True)
            marker=rt.root/"home"/".rad-paper-timer-verified";marker.parent.mkdir();marker.write_text("verified_utc")
            (marker.parent/".rad-paper-operator-zone").write_text("operator_differs_jvm")
            rt.listener=lambda port:port==4002
            rt.paper_listener_owner=Mock(side_effect=[("2","100"),("3","200")])
            broker=Mock();broker.history_identity.return_value="DU123";broker.snapshot.return_value={"authenticated":True}
            target=types.SimpleNamespace(engine=types.SimpleNamespace(broker=broker))
            with patch.dict(sys.modules,{"rad.account_identity":types.SimpleNamespace(paper_account_id=lambda a:a.startswith("DU"))}),patch.object(candidate,"ORIGINAL_BROWSER") as original,patch.object(candidate,"run",return_value="0"),patch.object(candidate.time,"sleep"):
                candidate.timed_browser("http://127.0.0.1","owner","fixture",rt,[target])
                original.assert_called_once();broker.snapshot.assert_called_once()
    def test_refuses_unverified_timer_before_probe(self):
        with tempfile.TemporaryDirectory() as d:
            rt=types.SimpleNamespace(root=Path(d),unit="rad-paper-handoff-fixture",timed=True,listener=Mock())
            with patch.dict(sys.modules,{"rad.account_identity":types.SimpleNamespace(paper_account_id=lambda a:True)}),patch.object(candidate,"ORIGINAL_BROWSER"):
                with self.assertRaisesRegex(RuntimeError,"Operator timezone not verified"):
                    candidate.timed_browser("http://127.0.0.1","owner","fixture",rt,[])
                rt.listener.assert_not_called()

if __name__=="__main__":unittest.main()
