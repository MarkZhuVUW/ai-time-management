import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("free_resources", Path(__file__).parents[1] / "manage.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class GuardTests(unittest.TestCase):
    def setUp(self):
        module.PENDING.clear()
        module.RESULTS.clear()
        module.PASSWORDS.clear()

    def test_counts_include_stopped_and_ignore_deleted(self):
        stopped = SimpleNamespace(lifecycle_state="STOPPED")
        with self.assertRaises(RuntimeError): module.bounded_count([stopped, stopped], 2)
        module.bounded_count([SimpleNamespace(lifecycle_state="DELETED"), stopped], 2)

    def test_ownership_never_touches_unrelated_or_ambiguous_resource(self):
        stranger = SimpleNamespace(display_name="shared-lb-free", freeform_tags={}, lifecycle_state="ACTIVE")
        ours = SimpleNamespace(display_name="shared-lb-free", freeform_tags=module.TAGS, lifecycle_state="ACTIVE")
        self.assertIsNone(module.owned([stranger], "shared-lb-free"))
        self.assertIs(module.owned([stranger, ours], "shared-lb-free"), ours)
        with self.assertRaises(RuntimeError): module.owned([ours, ours], "shared-lb-free")

    def test_autonomous_never_autoscales_and_requires_mtls(self):
        with patch.object(module, "password", return_value="test-only-password"):
            for kind in ("OLTP", "DW"):
                value = module.autonomous_details("compartment", "trusted-vcn", kind, "secret")
                self.assertTrue(value.is_free_tier)
                self.assertEqual(value.data_storage_size_in_gbs, 20)
                self.assertEqual(value.cpu_core_count, 1)
                self.assertFalse(value.is_auto_scaling_enabled)
                self.assertFalse(value.is_auto_scaling_for_storage_enabled)
                self.assertTrue(value.is_mtls_connection_required)
                self.assertIsNone(value.is_access_control_enabled)
                self.assertIsNone(value.whitelisted_ips)
            with self.assertRaises(ValueError): module.autonomous_details("c", "v", "UNKNOWN", "s")

    def test_mysql_and_lb_cannot_select_paid_or_public_shapes(self):
        with patch.object(module, "password", return_value="test-only-password"):
            value = module.mysql_details("c", "private-subnet", "ad", "configuration")
            self.assertEqual(value.shape_name, "MySQL.Free")
            self.assertEqual(value.data_storage_size_in_gbs, 50)
            self.assertFalse(value.is_highly_available)
        value = module.load_balancer_details("c", "private-subnet")
        self.assertTrue(value.is_private)
        self.assertEqual(value.shape_name, "flexible")
        self.assertEqual(value.shape_details.minimum_bandwidth_in_mbps, 10)
        self.assertEqual(value.shape_details.maximum_bandwidth_in_mbps, 10)
        self.assertEqual(value.listeners, {})

    def test_existing_password_is_reused_without_rotation(self):
        module.PASSWORDS.clear()
        with patch.dict(module.os.environ, {"EXISTING_PASSWORD": "retained-value"}), \
                patch.object(module, "save_secret") as save:
            self.assertEqual(module.password("EXISTING_PASSWORD"), "retained-value")
            save.assert_not_called()
        module.PASSWORDS.clear()
        with patch.dict(module.os.environ, {"GITHUB_REPOSITORY": "owner/repo"}), \
                patch.object(module.subprocess, "check_output", return_value="EXISTING_PASSWORD\n"), \
                patch.object(module, "save_secret") as save:
            with self.assertRaises(RuntimeError): module.password("EXISTING_PASSWORD")
            save.assert_not_called()

    def test_unused_mysql_credential_gains_required_symbol_once(self):
        module.PASSWORDS.clear()
        value = "Aa9" + "x" * 25
        with patch.dict(module.os.environ, {"MYSQL_NEW": value}), patch.object(module, "save_secret") as save:
            result = module.password("MYSQL_NEW", require_symbol=True)
            self.assertIn("!", result)
            self.assertLessEqual(len(result), 32)
            self.assertEqual(module.password("MYSQL_NEW", require_symbol=True), result)
            save.assert_called_once_with("MYSQL_NEW", result)

    def test_creating_heatwave_is_polled_after_mysql_without_duplicate_request(self):
        portfolio = object.__new__(module.Portfolio)
        portfolio.config, portfolio.apply = {}, True
        mysql = SimpleNamespace(id="mysql-id", shape_name="MySQL.Free", lifecycle_state="ACTIVE",
                                is_heat_wave_cluster_attached=False)
        client = Mock()
        client.get_heat_wave_cluster.side_effect = [
            SimpleNamespace(data=SimpleNamespace(shape_name="HeatWave.Free", cluster_size=1,
                                                lifecycle_state=state)) for state in ("CREATING", "ACTIVE")]
        module.PENDING.append(("mysql", lambda _: SimpleNamespace(data=mysql), mysql.id, {"ACTIVE"}))
        with patch.object(module.oci.mysql, "DbSystemClient", return_value=client), \
                patch.object(module.time, "sleep"), patch.object(module.time, "monotonic", side_effect=[0, 1, 2]):
            portfolio.finish()
        client.add_heat_wave_cluster.assert_not_called()
        self.assertEqual(client.get_heat_wave_cluster.call_count, 2)
        self.assertTrue(any(r["service"] == "heatwave" and r["outcome"] == "verified_ready"
                            for r in module.RESULTS))
        self.assertEqual(module.PENDING, [])

    def test_heatwave_timeout_preserves_status_without_sdk_waiter_exception(self):
        portfolio = object.__new__(module.Portfolio)
        getter = Mock(return_value=SimpleNamespace(data=SimpleNamespace(lifecycle_state="CREATING")))
        module.PENDING.append(("heatwave", getter, "mysql-id", {"ACTIVE"}))
        with patch.object(module.time, "sleep"), \
                patch.object(module.time, "monotonic", side_effect=[0, 1, 841]):
            portfolio.finish()
        self.assertEqual(module.RESULTS[-1]["outcome"], "still_provisioning")
        self.assertEqual(module.RESULTS[-1]["service"], "heatwave")

    def test_heatwave_requires_real_absence_and_never_creates_during_inventory(self):
        portfolio = object.__new__(module.Portfolio)
        portfolio.config, portfolio.apply = {}, False
        mysql = SimpleNamespace(id="mysql-id", shape_name="MySQL.Free", is_heat_wave_cluster_attached=False)
        client = Mock()
        client.get_heat_wave_cluster.side_effect = module.oci.exceptions.ServiceError(
            404, "NotFound", {}, "No cluster")
        with patch.object(module.oci.mysql, "DbSystemClient", return_value=client):
            portfolio.heatwave(mysql)
        client.add_heat_wave_cluster.assert_not_called()
        self.assertEqual(module.RESULTS[-1]["outcome"], "not_created")
        portfolio.apply = True
        client.get_heat_wave_cluster.side_effect = module.oci.exceptions.ServiceError(
            403, "Forbidden", {}, "Access denied")
        with patch.object(module.oci.mysql, "DbSystemClient", return_value=client):
            with self.assertRaises(module.oci.exceptions.ServiceError):
                portfolio.heatwave(mysql)
        client.add_heat_wave_cluster.assert_not_called()
