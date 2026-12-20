from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from live_overview import acceptance_origin


class LiveRouteTests(unittest.TestCase):
    def test_private_route_preserves_certificate_name(self):
        resolve = Mock(return_value=[(None, None, None, None, ("10.250.251.1", 443))])
        self.assertEqual(acceptance_origin("8.8.8.8", True, resolve), "https://rad-trader.8-8-8-8.sslip.io")
        self.assertEqual(resolve.call_args.args, ("rad-trader.8-8-8-8.sslip.io", 443))

    def test_missing_mixed_and_public_routes_are_rejected(self):
        for ips in ([], ["8.8.8.8"], ["10.250.251.1","::1"], ["10.250.251.2"]):
            records = [(None, None, None, None, (ip,443)) for ip in ips]
            with self.subTest(ips=ips), self.assertRaises(ValueError):
                acceptance_origin("8.8.8.8", True, Mock(return_value=records))
        with self.assertRaises(ValueError):
            acceptance_origin("127.0.0.1", False)


    def test_relay_preserves_original_tls_name_and_captcha_security(self):
        from live_tenants import captcha_expectation
        resolve=Mock(return_value=[(None,None,None,None,("127.0.0.1",443))])
        self.assertEqual(acceptance_origin("8.8.8.8","relay",resolve),"https://rad-trader.8-8-8-8.sslip.io")
        self.assertEqual(captcha_expectation({"captcha_sitekey":"synthetic-public-sitekey"},None),"synthetic-public-sitekey")
        for health in ({},{"captcha_sitekey":"other"}):
            with self.assertRaises(ValueError):captcha_expectation(health,"expected-key")
        self.assertIsNone(captcha_expectation({},None))


class MaintenanceRouteTests(unittest.TestCase):
    def test_reject_automatic_and_non_disposable_operators(self):
        import os
        from unittest.mock import patch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import private_acceptance as check
        for event, ref, runner in [('push','master','github-hosted'),
                                   ('workflow_dispatch','master','self-hosted'),
                                   ('workflow_dispatch','topic','github-hosted')]:
            with patch.dict(os.environ, {'GITHUB_EVENT_NAME':event,'GITHUB_REF':'refs/heads/'+ref,
                                         'RUNNER_ENVIRONMENT':runner}, clear=True):
                with self.assertRaises(ValueError):
                    check.run()

    def test_pinned_target_and_browser_gets_no_operator_credentials(self):
        import os
        from unittest.mock import patch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import private_acceptance as check
        env={'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/master',
             'RUNNER_ENVIRONMENT':'github-hosted','RAD_OCI_PUBLIC_HOST':'8.8.8.8',
             'RAD_OCI_ADMIN_SSH_KEY':'synthetic','RAD_DEPLOY_HOST':'10.0.0.1',
             'RAD_DEPLOY_JUMP_HOST':'100.77.0.1','RAD_DEPLOY_SSH_KEY':'synthetic',
             'RAD_DEPLOY_KNOWN_HOSTS':'synthetic'}
        with patch.dict(os.environ,env,clear=True), patch.object(check,'wait_ready') as ready, \
             patch.object(check.subprocess,'Popen') as process, patch.object(check.subprocess,'run') as browser:
            check.run()
        cmd=process.call_args.args[0]
        self.assertIn('StrictHostKeyChecking=yes',cmd)
        self.assertIn('-N',cmd)
        self.assertEqual(cmd[-2:],[ '127.0.0.1:443:10.250.251.1:443','ubuntu@10.0.0.1'])
        self.assertEqual(ready.call_args.args[1],'rad-trader.8-8-8-8.sslip.io')
        process.return_value.__enter__.return_value.terminate.assert_called_once()
        self.assertNotIn('synthetic', str(browser.call_args.kwargs['env']))
        self.assertTrue(browser.call_args.args[0][1].endswith('/tests/live_overview.py'))
        resolve = Mock(return_value=[(None, None, None, None, ('127.0.0.1',443))])
        self.assertEqual(acceptance_origin('8.8.8.8','maintenance',resolve), 'https://rad-trader.8-8-8-8.sslip.io')
        with self.assertRaises(ValueError):
            acceptance_origin('8.8.8.8',True,resolve)
