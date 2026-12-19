import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

DEPLOY = Path(__file__).parents[1]
sys.path.insert(0, str(DEPLOY))
import bootstrap_tenants
import bootstrap_readonly
import bootstrap_runtime


class JumpIntegrationTests(unittest.TestCase):
    def test_ci_archive_crosses_pinned_jump_without_operator_key(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            fake=root/"ssh"
            fake.write_text("#!/usr/bin/env python3\nimport json,os,pathlib,sys\nargs=sys.argv[1:]\nconfig=pathlib.Path(args[args.index('-F')+1]).read_text()\npathlib.Path(os.environ['SSH_TEST_LOG']).write_text(json.dumps({'args':args,'config':config,'stdin':sys.stdin.read()}))\n")
            fake.chmod(0o755)
            archive=root/"release";archive.write_text("synthetic archive")
            log=root/"log"
            env={**os.environ,"PATH":str(root)+os.pathsep+os.environ["PATH"],
                 "RAD_DEPLOY_HOST":"10.0.0.2","RAD_DEPLOY_JUMP_HOST":"100.64.0.2",
                 "RAD_DEPLOY_SSH_KEY":"synthetic deploy key",
                 "RAD_DEPLOY_KNOWN_HOSTS":"synthetic pinned hosts","SSH_TEST_LOG":str(log)}
            result=subprocess.run(["bash",str(DEPLOY/"ci.sh"),str(archive)],env=env,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr.decode())
            observed=json.loads(log.read_text())
            self.assertEqual(observed["args"][-1],"rad-deploy@10.0.0.2")
            self.assertEqual(observed["stdin"],"synthetic archive")
            self.assertIn("ProxyJump rad-ci-ingress",observed["config"])
            self.assertIn("User rad-jump",observed["config"])
            self.assertEqual(observed["config"].count("StrictHostKeyChecking yes"),2)

    def test_controller_maintenance_uses_jump_key_and_distinct_target_operator(self):
        env={"RELEASE_SHA":"a"*40,"RAD_DEPLOY_HOST":"10.0.0.2","RAD_DEPLOY_JUMP_HOST":"100.64.0.2",
             "RAD_DEPLOY_SSH_KEY":"synthetic deploy key","RAD_DEPLOY_KNOWN_HOSTS":"synthetic pinned hosts",
             "RAD_OCI_ADMIN_SSH_KEY":"synthetic operator key",
             "RAD_TURNSTILE_SITEKEY":"synthetic sitekey","RAD_TURNSTILE_SECRET":"synthetic secret"}
        observed={}
        def run(command,**options):
            observed["target"]=command[-2:]
            config=Path(command[command.index("-F")+1])
            observed["config"]=config.read_text()
            key=Path(command[command.index("-i")+1])
            observed["operator"]=key.read_text()
            observed["jump"]=(config.parent/"jump-key").read_text()
            self.assertIn(b"tenant_supervisor.py",options["input"])
            return subprocess.CompletedProcess(command,0)
        with patch.dict(os.environ,env,clear=True), patch.object(bootstrap_tenants.subprocess,"run",side_effect=run):
            self.assertEqual(bootstrap_tenants.main(),0)
        self.assertEqual(observed["target"],["ubuntu@10.0.0.2","sudo -n python3 -"])
        self.assertEqual(observed["operator"],"synthetic operator key\n")
        self.assertEqual(observed["jump"],"synthetic deploy key\n")
        self.assertIn("User rad-jump",observed["config"])

    def test_legacy_host_bootstrap_cannot_reconfigure_split_ingress(self):
        with patch.dict(os.environ,{"RAD_DEPLOY_JUMP_HOST":"100.64.0.2"},clear=True):
            with self.assertRaisesRegex(ValueError,"migration setup"):
                bootstrap_runtime.payload("unused")
            with self.assertRaisesRegex(ValueError,"migration setup"):
                bootstrap_readonly.payload()


if __name__=="__main__":unittest.main()
