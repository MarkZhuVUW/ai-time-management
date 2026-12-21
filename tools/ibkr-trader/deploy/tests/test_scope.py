import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("rad_scope", Path(__file__).resolve().parents[1] / "scope.py")
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)


class ScopeTests(unittest.TestCase):
    def check(self, names, frontend, backend, shared, release):
        paths = [scope.PROJECT + name for name in names]
        self.assertEqual(scope.classify(paths), dict(frontend=frontend, backend=backend,
            shared=shared, verify=frontend or backend, release=release, controller=False, bridge=False))

    def test_frontend_backend_and_both(self):
        self.check(["site/app.js", "site/style.css"], True, False, False, True)
        self.check(["rad/tws.py"], False, True, False, True)
        self.check(["site/app.js", "rad/tws.py"], True, True, False, True)

    def test_docs_other_projects_and_test_only(self):
        self.check(["PROGRESS.md", "README.md"], False, False, False, False)
        self.assertFalse(scope.classify(["tools/wealth-calculator/index.html"])["verify"])
        self.check(["tests/model.test.mjs"], True, False, False, False)
        self.check(["tests/test_tws.py"], False, True, False, False)

    def test_shared_and_unknown(self):
        for name in ["deploy/receiver.py", "requirements-test.txt", "rad/gateway_login.py", "new-file"]:
            self.check([name], True, True, True, True)
        self.assertEqual(scope.classify([scope.WORKFLOW]), scope.full())

    def test_controller_changes_are_explicitly_routed(self):
        for name in ("deploy/activate_broker_only.py", "deploy/tenant_supervisor.py", "deploy/bootstrap_tenants.py"):
            result = scope.classify([scope.PROJECT + name])
            self.assertTrue(result["controller"])
            self.assertTrue(result["release"])
        self.assertFalse(scope.classify([scope.PROJECT + "rad/tws.py"])["controller"])

    def test_only_native_bridge_source_requires_staging(self):
        self.assertTrue(scope.classify([scope.PROJECT+"deploy/gateway-login/src/rad/gateway/LoginAgent.java"])["bridge"])
        self.assertFalse(scope.classify([scope.PROJECT+"deploy/gateway-login/tests/rad/gateway/LoginAgentTest.java"])["bridge"])
        self.assertFalse(scope.classify([scope.PROJECT+"rad/tws.py"])["bridge"])

    def test_manual_and_missing_baseline_are_full(self):
        self.assertEqual(scope.detect("workflow_dispatch", "refs/heads/master", "a/b", {}), scope.full())
        with patch.object(scope, "baseline", return_value=""):
            self.assertEqual(scope.detect("schedule", "refs/heads/master", "a/b", {}), scope.full())


if __name__ == "__main__":
    unittest.main()
