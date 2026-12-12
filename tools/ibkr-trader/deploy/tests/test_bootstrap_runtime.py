import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('runtime_bootstrap',Path(__file__).parents[1]/'bootstrap_runtime.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class RuntimeBootstrapTests(unittest.TestCase):
    def settings(self):
        return {'RELEASE_SHA':'a'*40,'RAD_DEPLOY_HOST':'100.64.0.2',
                'RAD_PRIVATE_ORIGIN':'https://rad-trader.tailtest123.ts.net','RAD_TAILNET_USER':'owner@example.com'}

    def test_only_private_verified_identity_and_exact_root_files_are_admitted(self):
        with tempfile.TemporaryDirectory() as folder:
            artifact=Path(folder)/'release';artifact.write_bytes(b'test-only artifact')
            with patch.dict(os.environ,self.settings()):
                data=module.payload(artifact)
                self.assertEqual(set(data['root_files']),{'receiver.py','setup-ci.sh','rad-trader.service'})
                self.assertNotIn('RAD_OCI_ADMIN_SSH_KEY',data)
                self.assertNotIn('config.json',data['root_files'])
            for field,value in [('RAD_DEPLOY_HOST','8.8.8.8'),('RAD_PRIVATE_ORIGIN','http://rad-trader.tailtest123.ts.net'),
                                ('RAD_PRIVATE_ORIGIN','https://rad-trader.tailtest123.ts.net@evil.example'),
                                ('RAD_TAILNET_USER','owner@example.com\nOTHER=1'),('RELEASE_SHA','not-a-sha')]:
                settings={**self.settings(),field:value}
                with patch.dict(os.environ,settings):
                    with self.assertRaises(ValueError):module.payload(artifact)

    def test_embedded_root_setup_is_valid_python_with_literal_json(self):
        import json
        data={'owner':"owner@example.com'\nnot code",'root_files':{},'release':'','origin':'https://private.example'}
        compile(module.REMOTE.replace('__DATA__',repr(json.dumps(data))),'bootstrap-root','exec')
