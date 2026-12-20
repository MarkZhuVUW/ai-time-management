import ipaddress
import unittest

from oracle_public_fence import EDGE, PROBE, cutover


class FenceTests(unittest.TestCase):
    def test_generated_fence_is_interface_scoped_and_preserves_private_relay_and_replies(self):
        ns = {"__name__": "remote_test"}
        exec(compile(EDGE, "remote", "exec"),ns)
        script = ns["rules_script"]("ens3",ipaddress.IPv4Address("10.0.1.2"),ipaddress.IPv4Address("10.0.1.1"))
        self.assertIn("iface='ens3'",script)
        self.assertIn("arm='10.0.1.2'",script)
        self.assertIn("--ctdir REPLY --ctstate ESTABLISHED,RELATED -j RETURN",script)
        self.assertIn('--dports 22,443 -j RETURN',script)
        self.assertLess(script.index('-A "$chain" -j DROP'),script.index('-I INPUT 1'))
        self.assertNotIn("-P INPUT",script)

    def test_rejects_unknown_interface_and_nonprivate_address(self):
        ns = {"__name__": "remote_test"}
        exec(compile(EDGE, "remote", "exec"),ns)
        for iface, addr in [("lo; false","10.0.1.2"),("ens3","8.8.8.8")]:
            with self.assertRaises(ValueError):
                ns["rules_script"](iface,ipaddress.IPv4Address(addr),ipaddress.IPv4Address("10.0.1.1"))

    def test_probe_requires_certificate_lifetime_and_existing_protection(self):
        compile(PROBE,"probe","exec")
        self.assertIn("ssl.create_default_context()",PROBE)
        self.assertIn("expiry - time.time() < 14*86400",PROBE)
        self.assertIn("response.status not in expected",PROBE)


    def test_confirmation_only_after_both_network_paths_are_verified(self):
        for private_ok, open_port, status, final in ((False,None,77,"rollback"),
                (True,443,78,"rollback"),(True,None,0,"keep")):
            phases=[]
            def phase(name):
                phases.append(name)
                return 0
            self.assertEqual(cutover(phase,lambda:private_ok,lambda p:p==open_port),status)
            self.assertEqual(phases,["start",final])

    def test_a_failed_persistence_attempt_rolls_back(self):
        phases=[]
        def phase(name):
            phases.append(name)
            return 75 if name=="keep" else 0
        self.assertEqual(cutover(phase,lambda:True,lambda p:False),75)
        self.assertEqual(phases,["start","keep","rollback"])
