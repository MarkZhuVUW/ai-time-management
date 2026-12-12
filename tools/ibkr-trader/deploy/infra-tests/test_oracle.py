"""Cost and resource ownership gates, independent of real OCI credentials."""
import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("rad_oracle", Path(__file__).parents[1] / "oracle.py")
oracle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oracle)


class FreeHostTests(unittest.TestCase):
    def report(self):
        return {"configured_region_matches_home": True, "boot_volume_gb": 0,
                "block_volume_gb": 0, "instances": [], "candidate_shapes": [
                    {"shape": "VM.Standard.A1.Flex", "billing_type": "LIMITED_FREE"},
                    {"shape": "VM.Standard.E2.1.Micro", "billing_type": "ALWAYS_FREE"}]}

    def test_home_and_combined_storage_limits(self):
        report = self.report()
        report["configured_region_matches_home"] = False
        with self.assertRaises(RuntimeError): oracle.free_candidates(report)
        report["configured_region_matches_home"] = True
        report["boot_volume_gb"], report["block_volume_gb"] = 100, 51
        with self.assertRaises(RuntimeError): oracle.free_candidates(report)
        report["block_volume_gb"] = 50
        self.assertEqual(oracle.free_candidates(report)[0], ("VM.Standard.A1.Flex", 1, 6))

    def test_stopped_instances_consume_allowance(self):
        report = self.report()
        report["instances"] = [{"shape": "VM.Standard.A1.Flex", "ocpus": 2, "memory_gb": 6,
                                "state": "STOPPED"}]
        self.assertEqual(oracle.free_candidates(report), [("VM.Standard.E2.1.Micro", None, None)])
        report["instances"] += [{"shape": "VM.Standard.E2.1.Micro"}] * 2
        with self.assertRaises(RuntimeError): oracle.free_candidates(report)

    def test_memory_unknown_shape_and_paid_fallback_rejected(self):
        base = self.report()
        for memory in (None, 7):
            report = copy.deepcopy(base)
            report["instances"] = [{"shape": "VM.Standard.A1.Flex", "ocpus": 1, "memory_gb": memory}]
            self.assertEqual(oracle.free_candidates(report), [("VM.Standard.E2.1.Micro", None, None)])
        base["candidate_shapes"] = [{"shape": "VM.Standard.A1.Flex", "billing_type": "PAID"},
                                    {"shape": "VM.Standard.E2.1.Micro", "billing_type": "PAID"},
                                    {"shape": "VM.Standard.E5.Flex", "billing_type": "ALWAYS_FREE"}]
        with self.assertRaises(RuntimeError): oracle.free_candidates(base)

    def test_resource_ownership_and_ambiguity(self):
        unrelated = SimpleNamespace(display_name="rad-trader-free", freeform_tags={}, lifecycle_state="RUNNING")
        expected = SimpleNamespace(display_name="rad-trader-free", freeform_tags=oracle.TAGS, lifecycle_state="RUNNING")
        self.assertIsNone(oracle.owned([unrelated], "rad-trader-free"))
        self.assertIs(oracle.owned([unrelated, expected], "rad-trader-free"), expected)
        with self.assertRaises(RuntimeError): oracle.owned([expected, copy.copy(expected)], "rad-trader-free")
        expected.lifecycle_state = "TERMINATED"
        self.assertIsNone(oracle.owned([expected], "rad-trader-free"))

    def test_console_identity_requires_unique_key_and_completed_boot(self):
        for text in ("ssh-ed25519 AAAA test\n", "Rad Trader infrastructure OS prepared\n",
                     "ssh-ed25519 AAAA test\nssh-ed25519 BBBB other\nRad Trader infrastructure OS prepared\n"):
            compute = Mock()
            compute.capture_console_history.return_value.data = SimpleNamespace(id="captured-history")
            compute.get_console_history_content.return_value.data = text
            with patch.object(oracle, "ready"), patch.object(oracle, "save_secret") as save:
                with self.assertRaises(RuntimeError): oracle.verify_host(compute, SimpleNamespace(id="host"))
                save.assert_not_called()
            compute.delete_console_history.assert_called_once_with("captured-history")

    def test_trusted_console_key_saved_without_publishing_log(self):
        compute = Mock()
        compute.capture_console_history.return_value.data = SimpleNamespace(id="capture")
        compute.get_console_history_content.return_value.data = (
            "unrelated private console metadata\r\n[ 12.3] \x1b[32mssh-ed25519 AAAA test\x1b[0m\r\n"
            "Rad Trader infrastructure OS prepared\r\n")
        with patch.object(oracle, "ready"), patch.object(oracle, "save_secret") as save, \
                patch.object(oracle.subprocess, "check_output", return_value="256 SHA256:verified host (ED25519)"), \
                patch("builtins.print") as output:
            oracle.verify_host(compute, SimpleNamespace(id="host"))
            save.assert_called_once_with("RAD_OCI_HOST_PUBLIC_KEY", "ssh-ed25519 AAAA")
            self.assertNotIn("unrelated private", str(output.call_args))
        compute.delete_console_history.assert_called_once_with("capture")

    def test_fingerprint_only_console_keeps_strict_boot_and_uniqueness_checks(self):
        for completed, count in [(True, 1), (False, 1), (True, 2)]:
            compute = Mock()
            compute.capture_console_history.return_value.data = SimpleNamespace(id="capture")
            compute.get_console_history_content.return_value.data = (
                "| ED25519 | SHA256:AAAA |\n" + ("| ED25519 | SHA256:BBBB |\n" if count == 2 else "")
                + ("Rad Trader infrastructure OS prepared\n" if completed else ""))
            with patch.object(oracle, "ready"), patch.object(oracle, "save_secret") as save, patch("builtins.print"):
                if completed and count == 1:
                    oracle.verify_host(compute, SimpleNamespace(id="host"))
                    save.assert_called_once_with("RAD_OCI_HOST_FINGERPRINT", "SHA256:AAAA")
                else:
                    with self.assertRaises(RuntimeError): oracle.verify_host(compute, SimpleNamespace(id="host"))
                    save.assert_not_called()
            compute.delete_console_history.assert_called_once_with("capture")
