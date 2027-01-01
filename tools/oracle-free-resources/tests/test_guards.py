import importlib.util
import json
import tempfile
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


class InventoryContractTests(unittest.TestCase):
    """Exercise actual reconciliation paths with fictional OCI SDK responses only."""

    def setUp(self):
        self.portfolio = object.__new__(module.Portfolio)
        self.portfolio.config = {}
        self.portfolio.apply = False
        self.portfolio.root = "fixture-root"
        self.portfolio.compartments = ["fixture-root", "fixture-child"]
        self.portfolio.vcn = SimpleNamespace(id="fixture-vcn")
        self.portfolio.source_subnet = SimpleNamespace(security_list_ids=["fixture-list"])
        self.portfolio.subnet = None
        self.addCleanup(module.RESULTS.clear)
        self.addCleanup(module.PENDING.clear)
        self.addCleanup(module.PASSWORDS.clear)
        module.RESULTS.clear()
        module.PENDING.clear()
        module.PASSWORDS.clear()

    def resource(self, display_name, **fields):
        return SimpleNamespace(display_name=display_name, freeform_tags=dict(module.TAGS),
                               lifecycle_state="ACTIVE", id="fixture-resource", **fields)

    def test_complete_empty_inventory_never_calls_mutations_or_credentials(self):
        from contextlib import ExitStack
        clients = [Mock() for _ in range(7)]
        sdk_clients = [
            (module.oci.database, "DatabaseClient"),
            (module.oci.mysql, "DbSystemClient"),
            (module.oci.object_storage, "ObjectStorageClient"),
            (module.oci.key_management, "KmsVaultClient"),
            (module.oci.load_balancer, "LoadBalancerClient"),
            (module.oci.network_load_balancer, "NetworkLoadBalancerClient"),
            (module.oci.apm_control_plane, "ApmDomainClient"),
        ]
        block = Mock()
        clients[2].get_namespace.return_value.data = "fixture-namespace"
        with ExitStack() as stack:
            for (parent, name), client in zip(sdk_clients, clients):
                stack.enter_context(patch.object(parent, name, return_value=client))
            stack.enter_context(patch.object(module.oci.core, "BlockstorageClient", return_value=block))
            listed = stack.enter_context(patch.object(module, "listed", return_value=[]))
            password = stack.enter_context(patch.object(module, "password", side_effect=AssertionError("no credentials")))
            for name in ("autonomous", "mysql", "object_storage", "vault", "load_balancers", "apm", "backup"):
                getattr(self.portfolio, name)()
            self.portfolio.finish()
        self.assertEqual([r["service"] for r in module.RESULTS],
                         ["autonomous", "mysql", "object_storage", "vault", "load_balancer",
                          "network_load_balancer", "apm", "boot_backup"])
        self.assertTrue(all(r["outcome"] == "inventory" for r in module.RESULTS))
        self.assertEqual(listed.call_count, 18)  # Both compartments, including both backup types.
        password.assert_not_called()
        for client in [*clients, block]:
            self.assertFalse(any(call[0].startswith(("create_", "update_", "delete_", "add_"))
                                 for call in client.method_calls))

    def test_all_counts_resources_across_compartments_and_not_deleted(self):
        client = Mock()
        first = SimpleNamespace(lifecycle_state="STOPPED")
        second = SimpleNamespace(lifecycle_state="ACTIVE")
        dead = SimpleNamespace(lifecycle_state="DELETED")
        with patch.object(module, "listed", side_effect=[[first, dead], [second]]) as listed:
            self.assertEqual(self.portfolio.all(client.list_db_systems, shape_name="fixture"), [first, second])
        self.assertEqual([c.args[1] for c in listed.call_args_list], self.portfolio.compartments)
        self.assertTrue(all(c.kwargs == {"shape_name": "fixture"} for c in listed.call_args_list))

    def test_home_region_must_be_verified_before_any_network_client(self):
        with patch.object(module.oci.identity, "IdentityClient") as identity, \
                patch.object(module.oci.core, "VirtualNetworkClient") as network, \
                patch.object(module, "listed", return_value=[
                    SimpleNamespace(is_home_region=True, region_name="fixture-home")
                ]):
            with self.assertRaisesRegex(RuntimeError, "home region"):
                module.Portfolio({"tenancy": "fixture-root", "region": "fixture-other"}, False)
        identity.assert_called_once()
        network.assert_not_called()

    def test_private_subnet_rejects_public_and_ingress_drift(self):
        network = Mock()
        self.portfolio.network = network
        for public_flag, ingress in ((False, []), (None, []), (True, ["fixture-rule"])):
            subnet = self.resource("shared-free-private", prohibit_public_ip_on_vnic=public_flag,
                                   security_list_ids=["fixture-list"])
            network.get_security_list.return_value.data.ingress_security_rules = ingress
            with self.subTest(public_flag=public_flag, ingress=ingress), \
                    patch.object(module, "listed", return_value=[subnet]):
                with self.assertRaises(RuntimeError):
                    self.portfolio.private_subnet()
        network.create_subnet.assert_not_called()

    def test_private_subnet_accepts_verified_existing_or_missing_inventory(self):
        network = Mock()
        self.portfolio.network = network
        network.get_security_list.return_value.data.ingress_security_rules = []
        subnet = self.resource("shared-free-private", prohibit_public_ip_on_vnic=True,
                               security_list_ids=["fixture-list"])
        with patch.object(module, "listed", return_value=[subnet]):
            self.assertIs(self.portfolio.private_subnet(), subnet)
        with patch.object(module, "listed", return_value=[]):
            self.assertIsNone(self.portfolio.private_subnet())
        network.create_subnet.assert_not_called()

    def test_bucket_name_collision_and_public_drift_never_pass_as_ready(self):
        client = Mock()
        client.get_namespace.return_value.data = "fixture-namespace"
        entry = SimpleNamespace(name="shared-free-private-backups")
        for tags, public in (({}, "NoPublicAccess"), (module.TAGS, "ObjectRead")):
            client.get_bucket.return_value.data = SimpleNamespace(
                name=entry.name, freeform_tags=tags, public_access_type=public)
            with self.subTest(tags=tags, public=public), \
                    patch.object(module.oci.object_storage, "ObjectStorageClient", return_value=client), \
                    patch.object(module, "listed", side_effect=[[entry], []]):
                with self.assertRaises(RuntimeError):
                    self.portfolio.object_storage()
        self.assertEqual(module.RESULTS, [])
        client.create_bucket.assert_not_called()

    def test_private_owned_bucket_ready_no_upload(self):
        client = Mock()
        client.get_namespace.return_value.data = "fixture-namespace"
        entry = SimpleNamespace(name="shared-free-private-backups")
        client.get_bucket.return_value.data = SimpleNamespace(
            name=entry.name, freeform_tags=module.TAGS, public_access_type="NoPublicAccess")
        with patch.object(module.oci.object_storage, "ObjectStorageClient", return_value=client), \
                patch.object(module, "listed", side_effect=[[entry], []]):
            self.portfolio.object_storage()
        self.assertEqual(module.RESULTS[-1]["outcome"], "ready")
        self.assertEqual(module.RESULTS[-1]["objects_uploaded_by_this_run"], 0)
        client.put_object.assert_not_called()

    def test_vault_existing_key_must_be_verified_software(self):
        vault = self.resource("shared-free-vault", vault_type="DEFAULT",
                              management_endpoint="https://fixture.invalid")
        client, management = Mock(), Mock()
        for mode in ("HSM", None, "SOFTWARE"):
            key = self.resource("shared-free-software-key", protection_mode=mode)
            with self.subTest(mode=mode), \
                    patch.object(module.oci.key_management, "KmsVaultClient", return_value=client), \
                    patch.object(module.oci.key_management, "KmsManagementClient", return_value=management), \
                    patch.object(module, "listed", side_effect=[[vault], [], [key]]):
                if mode == "SOFTWARE":
                    self.portfolio.vault()
                    self.assertEqual(module.RESULTS[-1]["software_key_state"], "ACTIVE")
                else:
                    with self.assertRaises(RuntimeError):
                        self.portfolio.vault()
        client.create_vault.assert_not_called()
        management.create_key.assert_not_called()

    def test_owned_paid_or_public_services_rejected_without_mutations(self):
        cases = [
            (module.oci.database, "DatabaseClient", "autonomous", self.resource("shared-free-atp", is_free_tier=False)),
            (module.oci.mysql, "DbSystemClient", "mysql", self.resource("shared-mysql-free", shape_name="fixture-paid")),
            (module.oci.key_management, "KmsVaultClient", "vault", self.resource("shared-free-vault", vault_type="VIRTUAL_PRIVATE")),
            (module.oci.load_balancer, "LoadBalancerClient", "load_balancers", self.resource("shared-lb-free", is_private=False)),
            (module.oci.apm_control_plane, "ApmDomainClient", "apm", self.resource("shared-observability-free", is_free_tier=False)),
        ]
        for parent, sdk, method, resource in cases:
            client = Mock()
            with self.subTest(method=method), patch.object(parent, sdk, return_value=client), \
                    patch.object(module, "listed", side_effect=[[resource], []]):
                with self.assertRaises(RuntimeError):
                    getattr(self.portfolio, method)()
            self.assertFalse(any(c[0].startswith(("create_", "update_", "delete_", "add_"))
                                 for c in client.method_calls))

    def test_finish_reports_terminal_failures_and_rejected_reads(self):
        failed = Mock(return_value=SimpleNamespace(data=SimpleNamespace(lifecycle_state="FAILED")))
        rejected = Mock(side_effect=module.oci.exceptions.ServiceError(403, "Forbidden", {}, "fixture"))
        module.PENDING.extend([("bad-state", failed, "fixture-1", {"AVAILABLE"}),
                               ("rejected-read", rejected, "fixture-2", {"ACTIVE"})])
        self.portfolio.finish()
        self.assertEqual([r["outcome"] for r in module.RESULTS], ["failed", "verification_rejected"])
        self.assertEqual(module.PENDING, [])
        failed.assert_called_once_with("fixture-1")
        rejected.assert_called_once_with("fixture-2")

    def test_inventory_cli_reports_failure_without_applying_or_exposing_secret(self):
        instance = Mock()
        instance.mysql.side_effect = RuntimeError("Fixture free shape rejected")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            summary = root / "summary.md"
            config = "[DEFAULT]\nuser=fixture\ntenancy=fixture\nregion=fixture\nfingerprint=fixture\n"
            env = {"RAD_OCI_CONFIG": config, "RAD_OCI_API_KEY": "synthetic-key-not-a-credential",
                   "GITHUB_STEP_SUMMARY": str(summary)}
            original = Path.cwd()
            try:
                module.os.chdir(root)
                with patch.dict(module.os.environ, env, clear=True), \
                        patch.object(module.sys, "argv", ["manage.py", "inventory"]), \
                        patch.object(module.oci.config, "validate_config") as validate, \
                        patch.object(module, "Portfolio", return_value=instance) as ctor:
                    self.assertEqual(module.main(), 1)
                validate.assert_called_once()
                self.assertIs(ctor.call_args.args[1], False)
                self.assertEqual([r["outcome"] for r in module.RESULTS if r["service"] == "mysql"],
                                 ["setup_blocked"])
                status = json.loads((root / "oracle-free-status.json").read_text())
                self.assertEqual(status, module.RESULTS)
                self.assertIn("| mysql | setup_blocked |", summary.read_text())
                for path in (root / "oracle-free-status.json", summary):
                    self.assertNotIn(env["RAD_OCI_API_KEY"], path.read_text())
                instance.finish.assert_called_once()
            finally:
                module.os.chdir(original)

    def test_mysql_requires_free_shape_in_create_response(self):
        self.portfolio.apply = True
        self.portfolio.subnet = SimpleNamespace(id="fixture-private-subnet")
        self.portfolio.ads = [SimpleNamespace(name="fixture-ad")]
        for shape in ("MySQL.Free", "unexpected-paid", None):
            module.RESULTS.clear()
            module.PENDING.clear()
            client, catalogue = Mock(), Mock()
            client.create_db_system.return_value.data = self.resource(
                "shared-mysql-free", shape_name=shape)
            with self.subTest(shape=shape), \
                    patch.object(module.oci.mysql, "DbSystemClient", return_value=client), \
                    patch.object(module.oci.mysql, "MysqlaasClient", return_value=catalogue), \
                    patch.object(module, "listed", side_effect=[[], [], [object()], [SimpleNamespace(id="fixture-config")]]), \
                    patch.object(module, "password", return_value="fixture-password"):
                if shape == "MySQL.Free":
                    self.portfolio.mysql()
                    self.assertEqual(module.RESULTS[-1]["shape"], "MySQL.Free")
                    self.assertEqual(len(module.PENDING), 1)
                else:
                    with self.assertRaisesRegex(RuntimeError, "free shape"):
                        self.portfolio.mysql()
                    self.assertEqual(module.RESULTS, [])
                    self.assertEqual(module.PENDING, [])
            client.create_db_system.assert_called_once()
            args = client.create_db_system.call_args
            self.assertEqual(args.args[0].shape_name, "MySQL.Free")
            self.assertEqual(args.args[0].subnet_id, "fixture-private-subnet")
            self.assertIsInstance(args.kwargs["retry_strategy"], module.oci.retry.NoneRetryStrategy)
            client.add_heat_wave_cluster.assert_not_called()

    def test_mysql_missing_free_capacity_or_config_never_creates(self):
        self.portfolio.apply = True
        self.portfolio.subnet = SimpleNamespace(id="fixture-private-subnet")
        for pages in ([
            [self.resource("unrelated", shape_name="MySQL.Free")], []
        ], [[], [], []], [[], [], [object()], []]):
            client, catalogue = Mock(), Mock()
            with self.subTest(pages=len(pages)), \
                    patch.object(module.oci.mysql, "DbSystemClient", return_value=client), \
                    patch.object(module.oci.mysql, "MysqlaasClient", return_value=catalogue), \
                    patch.object(module, "listed", side_effect=pages), \
                    patch.object(module, "password") as password:
                with self.assertRaises(RuntimeError):
                    self.portfolio.mysql()
                password.assert_not_called()
                client.create_db_system.assert_not_called()

    def test_heatwave_apply_uses_one_free_node_only_after_confirmed_absence(self):
        self.portfolio.apply = True
        client = Mock()
        mysql = SimpleNamespace(id="fixture-mysql", shape_name="MySQL.Free",
                                is_heat_wave_cluster_attached=False)
        client.get_heat_wave_cluster.side_effect = module.oci.exceptions.ServiceError(
            404, "NotFound", {}, "fixture")
        client.add_heat_wave_cluster.return_value.data = SimpleNamespace(
            shape_name="HeatWave.Free", cluster_size=1, lifecycle_state="CREATING")
        with patch.object(module.oci.mysql, "DbSystemClient", return_value=client):
            self.portfolio.heatwave(mysql)
        client.add_heat_wave_cluster.assert_called_once()
        request = client.add_heat_wave_cluster.call_args.args[1]
        self.assertEqual((request.shape_name, request.cluster_size), ("HeatWave.Free", 1))
        self.assertIs(request.is_lakehouse_enabled, False)
        self.assertIsInstance(client.add_heat_wave_cluster.call_args.kwargs["retry_strategy"],
                              module.oci.retry.NoneRetryStrategy)
        self.assertEqual(module.PENDING[0][0], "heatwave")
        client.reset_mock()
        mysql.is_heat_wave_cluster_attached = True
        with patch.object(module.oci.mysql, "DbSystemClient", return_value=client):
            with self.assertRaises(module.oci.exceptions.ServiceError):
                self.portfolio.heatwave(mysql)
        client.add_heat_wave_cluster.assert_not_called()

    def test_apply_private_subnet_refuses_ingress_before_creation(self):
        self.portfolio.apply = True
        network = Mock()
        self.portfolio.network = network
        network.get_security_list.return_value.data.ingress_security_rules = ["fixture-ingress"]
        with patch.object(module, "listed", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "allows ingress"):
                self.portfolio.private_subnet()
        network.create_subnet.assert_not_called()

    def test_service_rejections_redact_passwords_and_resource_ids(self):
        module.PASSWORDS["FIXTURE"] = "fictional-sensitive-value"
        message = "fictional-sensitive-value ocid1.fixture.example " + "x" * 700
        rejection = module.oci.exceptions.ServiceError(403, "Forbidden", {}, message)
        with patch("builtins.print") as output:
            module.section("fixture", Mock(side_effect=rejection))
        result = module.RESULTS[-1]
        self.assertEqual((result["outcome"], result["status"]), ("request_rejected", 403))
        self.assertIn("[password redacted]", result["message"])
        self.assertIn("[ocid redacted]", result["message"])
        self.assertNotIn("fictional-sensitive-value", output.call_args.args[0])
        self.assertNotIn("ocid1.fixture.example", output.call_args.args[0])
        self.assertEqual(len(result["message"]), 500)
