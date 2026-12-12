import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from oracle import free_candidates, PROJECT, TAGS

def report(instances=(), boot=50):
    return {"configured_region_matches_home": True, "boot_volume_gb": boot, "block_volume_gb": 0,
            "instances": list(instances), "candidate_shapes": [
                {"shape": "VM.Standard.E2.1.Micro", "billing_type": "ALWAYS_FREE"},
                {"shape": "VM.Standard.A1.Flex", "billing_type": "LIMITED_FREE"}]}

class QuotaTest(unittest.TestCase):
    def test_second_micro_preferred(self):
        r = report([{"shape": "VM.Standard.E2.1.Micro", "state": "STOPPED"}])
        self.assertEqual(free_candidates(r)[0][0], "VM.Standard.E2.1.Micro")
    def test_no_paid_fallback(self):
        r = report([{"shape": "VM.Standard.E2.1.Micro"}]*2 +
                   [{"shape": "VM.Standard.A1.Flex", "ocpus": 2, "memory_gb": 12}])
        with self.assertRaises(RuntimeError):
            free_candidates(r)
    def test_storage(self):
        with self.assertRaises(RuntimeError):
            free_candidates(report(boot=151))
    def test_wrong_region(self):
        r = report()
        r["configured_region_matches_home"] = False
        with self.assertRaises(RuntimeError):
            free_candidates(r)
    def test_tag_isolation(self):
        self.assertEqual(PROJECT, "vpn")
        self.assertEqual(TAGS["project"], "vpn")
