import unittest
from unittest.mock import Mock
from rad_paper_release import REMOTE

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.ns = {"__name__":"test"}
        exec(REMOTE,self.ns)
        self.ns["os"] = Mock()
        self.ns["os"].geteuid.return_value=0
        self.ns["CONFIG"] = Mock()
        self.ns["CONFIG"].read_text.return_value='{"resident_gateway":true,"tenant_slots":[{"name":"primary","port":4001}]}'
        self.ns["STATE"]=Mock()
        self.ns["command"]=Mock()
    def scenario(self, ident, ports):
        self.ns["identity"]=Mock(side_effect=ident)
        self.ns["ports"]=Mock(side_effect=ports)
        return self.ns["release_existing"]
    def test_paper_release_verified(self):
        self.scenario(["DU111","DU111","DU111",None],[{"4002"},{"4002"},set(),set()])()
        calls = self.ns["command"].call_args_list
        self.assertEqual([x.args[1:3] for x in calls], [("is-active","--quiet"),("stop","rad-trader.service"),("-u","rad-trader"),("start","rad-trader.service"),("is-active","--quiet")])
        self.ns["STATE"].unlink.assert_called_once()
    def test_live_untouched(self):
        self.scenario(["U111"],[{"4001"}])()
        self.ns["command"].assert_not_called()
    def test_empty_untouched(self):
        self.scenario([None],[set()])()
        self.ns["command"].assert_not_called()
    def test_ambiguous_or_both_never_release(self):
        for identity,ports in [("DU111",{"4001","4002"}),("U111",{"4002"}),(None,{"4002"}),("DU111",set())]:
            with self.subTest(identity=identity,ports=ports):
                with self.assertRaises(RuntimeError): self.scenario([identity],[ports])()
                self.ns["command"].assert_not_called()
    def test_changed_mode_after_web_stop_restarts_without_release(self):
        with self.assertRaises(RuntimeError):
            self.scenario(["DU111","U111"],[{"4002"}])()
        self.assertEqual([x.args[1] for x in self.ns["command"].call_args_list], ["is-active","stop","start"])
        self.ns["STATE"].unlink.assert_not_called()
    def test_native_failure_restarts_without_removing_state(self):
        f=self.scenario(["DU111","DU111"],[{"4002"},{"4002"}])
        self.ns["command"].side_effect=[b"",b"",RuntimeError("cleanup failed"),b""]
        with self.assertRaises(RuntimeError): f()
        self.assertEqual(self.ns["command"].call_args_list[-1].args[1],"start")
        self.ns["STATE"].unlink.assert_not_called()
if __name__=="__main__": unittest.main()
