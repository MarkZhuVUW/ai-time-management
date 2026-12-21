import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).parents[1]))
import gateway_bridge_host as host
import refresh_gateway_bridge as client

SHA = "a"*40


def jar(revision=SHA, paper=True, settings=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer,"w") as archive:
        archive.writestr("META-INF/MANIFEST.MF",
                         "Premain-Class: rad.gateway.LoginAgent\nRad-Source-Revision: "+revision+"\n")
        archive.writestr("rad/gateway/LoginAgent.class", (b"LOGIN_PAPER" if paper else b"LOGIN")+(b"PAPER_API_SETTINGS" if settings else b""))
    return buffer.getvalue()


class BridgeUpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.paths = {key:root/key for key in ("AGENT", "CONFIG", "CURRENT", "OPTIONS")}
        self.enterContext(patch.multiple(host, **self.paths))
        self.restart = self.enterContext(patch.object(host, "restart"))
        host.AGENT.write_bytes(b"existing")
        host.CONFIG.write_text("{}")
        host.CURRENT.write_text(json.dumps({"revision": SHA}))
        host.OPTIONS.write_text("-Xmx256m\n-javaagent:"+str(host.AGENT)+"="+host.CONTROL+"\n")
        self.raw = jar()
        self.digest = hashlib.sha256(self.raw).hexdigest()

    def test_same_revision_only_and_repeat_keeps_session(self):
        host.refresh(self.raw, SHA, self.digest)
        self.assertEqual(host.AGENT.read_bytes(), self.raw)
        host.refresh(self.raw, SHA, self.digest)
        self.restart.assert_called_once_with()
        self.assertEqual(host.CONFIG.read_text(), "{}")
        self.assertEqual(set(self.paths["AGENT"].parent.iterdir()), set(self.paths.values()))

    def test_reject_wrong_revision_hash_permissions_or_legacy_jar(self):
        for content, revision, digest in [
            (jar(paper=False),SHA,self.digest), (self.raw,"b"*40,self.digest),
            (self.raw,SHA,"0"*64), (self.raw,"master",self.digest), (b"",SHA,self.digest)]:
            with self.assertRaises(ValueError):
                host.refresh(content,revision,digest)
        for flag in ("live_strategy_execution_enabled","strategy_execution_enabled","live_enabled"):
            host.CONFIG.write_text(json.dumps({flag:True}))
            with self.assertRaises(ValueError):
                host.refresh(self.raw,SHA,self.digest)
        host.CONFIG.write_text("{}")
        host.CURRENT.write_text(json.dumps({"revision":"b"*40}))
        with self.assertRaises(ValueError):
            host.refresh(self.raw,SHA,self.digest)
        self.assertEqual(host.AGENT.read_bytes(),b"existing")
        self.restart.assert_not_called()

    def test_reject_wrong_agent_target(self):
        host.OPTIONS.write_text("")
        with self.assertRaises(ValueError):
            host.refresh(self.raw,SHA,self.digest)
        self.restart.assert_not_called()

    def test_stage_verified_paper_bridge_without_interrupting_running_session(self):
        raw=jar(settings=True); digest=hashlib.sha256(raw).hexdigest()
        host.CONFIG.write_text(json.dumps({"strategy_execution_enabled":True}))
        host.refresh(raw,SHA,digest,defer_restart=True)
        self.assertEqual(host.AGENT.read_bytes(),raw)
        self.assertEqual(host.AGENT.with_suffix(".jar.previous").read_bytes(),b"existing")
        self.restart.assert_not_called()
        host.refresh(raw,SHA,digest,defer_restart=True)
        self.assertEqual(host.AGENT.with_suffix(".jar.previous").read_bytes(),b"existing")
        for flag in ("live_strategy_execution_enabled","live_enabled"):
            host.CONFIG.write_text(json.dumps({flag:True}))
            with self.assertRaises(ValueError):host.refresh(raw,SHA,digest,defer_restart=True)
        host.CONFIG.write_text("{}")
        with self.assertRaises(ValueError):host.refresh(self.raw,SHA,self.digest,defer_restart=True)
        self.restart.assert_not_called()

    def test_readiness_failure_rolls_back_and_remains_failed(self):
        self.restart.side_effect=[RuntimeError("not ready"),None]
        with self.assertRaises(RuntimeError):
            host.refresh(self.raw,SHA,self.digest)
        self.assertEqual(host.AGENT.read_bytes(),b"existing")
        self.assertEqual(self.restart.call_count,2)

    def test_dispatch_uses_pinned_transport_and_no_public_setup(self):
        agent = host.AGENT.parent/"input.jar"
        agent.write_bytes(self.raw)
        env={"RELEASE_SHA":SHA,"RAD_GATEWAY_AGENT_JAR":str(agent),
             "RAD_OCI_ADMIN_SSH_KEY":"synthetic", "RAD_DEPLOY_HOST":"10.0.0.1",
             "RAD_DEPLOY_JUMP_HOST":"100.77.0.1","RAD_DEPLOY_SSH_KEY":"synthetic",
             "RAD_DEPLOY_KNOWN_HOSTS":"synthetic"}
        with patch.dict(client.os.environ,env,clear=True), patch.object(client.subprocess,"run") as run:
            client.main()
        args,kwargs=run.call_args
        self.assertIn("StrictHostKeyChecking=yes",args[0])
        self.assertIn("ubuntu@10.0.0.1",args[0])
        self.assertNotIn("setup_readonly",str(args))
        payload=json.loads(kwargs["input"])
        self.assertEqual(set(payload), {"encoded","revision","digest","installer"})
        self.assertEqual(payload["digest"],self.digest)
        self.assertNotIn("synthetic",str(payload))
        compile(client.REMOTE,"remote","exec")
