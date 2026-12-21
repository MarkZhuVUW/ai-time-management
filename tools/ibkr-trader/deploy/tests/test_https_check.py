"""No host mutation: verify the exact deployment/relay and TLS routing fences."""
import copy
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import https_check_host as host
import https_check_proxy as proxy
import https_check_relay as relay
import private_acceptance

NAME="rad-trader.8-8-8-8.sslip.io"
REV="a"*40
ADDRESS="10.0.0.1"


def config(port, *, group="group1", ferry=False):
    route={"match":[{"host":[NAME]}],"handle":[{"handler":"subroute","routes":[
        {"group":group,"match":[{"path":["/api/login"]}],"handle":[{"handler":"static_response","status_code":405}]},
        {"group":group,"match":[{"path":["/gateway/*"]}],"handle":[{"handler":"static_response","status_code":403}]},
        {"group":group,"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"127.0.0.1:8787"}]}]},
    ]}],"terminal":True}
    routes=[route]
    if ferry:routes.append({"match":[{"host":["ferry-8-8-8-8.sslip.io"]}],"handle":[{"handler":"file_server"}]})
    return {"listen":[port],"routes":routes}


class HttpsCheckTests(unittest.TestCase):
    def test_new_listener_only_and_existing_servers_unchanged(self):
        original=config("10.250.251.1:443",ferry=True)
        old={"apps":{"http":{"servers":{"srv0":original}}}}
        check=config("127.0.0.1:17443",group="group9")
        same=config("10.250.251.1:443",group="group4",ferry=True)
        new={"apps":{"http":{"servers":{"srv0":check,"srv1":same}}}}
        host.verify_adaptation(old,new,NAME)
        for mutate in (
            lambda d:d["srv0"]["listen"].__setitem__(0,"0.0.0.0:17443"),
            lambda d:d["srv0"]["routes"].append(copy.deepcopy(original["routes"][1])),
            lambda d:d["srv0"]["routes"][0]["handle"][0]["routes"][2]["handle"][0]["upstreams"][0].__setitem__("dial","127.0.0.1:8095"),
            lambda d:d["srv1"]["routes"].pop(),
            lambda d:d["srv1"]["routes"][0]["handle"][0]["routes"][1].__setitem__("group","group5"),
        ):
            wrong=copy.deepcopy(new);mutate(wrong["apps"]["http"]["servers"])
            with self.assertRaises(ValueError):host.verify_adaptation(old,wrong,NAME)
        source=NAME+" {\n reverse_proxy 127.0.0.1:8787\n}\n"
        updated=host.candidate_config(source,NAME)
        self.assertTrue(updated.startswith(source.rstrip()))
        self.assertEqual(host.candidate_config(updated,NAME),updated)
        with self.assertRaises(ValueError):host.candidate_config(updated.replace("bind 127.0.0.1","bind 0.0.0.0"),NAME)

    def test_owner_expenses_are_never_copied_to_ci_relays(self):
        source=NAME+" {\n"+host.WEALTH_ROUTE_TEMPLATE.replace("__ARM_SOURCE__","10.0.0.2")+"  reverse_proxy 127.0.0.1:8787\n}\n"
        cloned=host.site_block(source,NAME)
        self.assertNotIn("/wealth-calculator",cloned)
        self.assertNotIn("8098",cloned)
        with self.assertRaises(ValueError):host.site_block(source.replace("10.0.0.2/32","8.8.8.8/32"),NAME)
        with self.assertRaises(ValueError):
            host.site_block(source.replace("respond @wealth_outside 403","respond @wealth_outside 200"),NAME)
        original=config("10.250.251.1:443")
        private={"group":"group1","match":[{"path":["/wealth-calculator/*"]}],
                 "handle":[{"handler":"subroute","routes":[{"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"127.0.0.1:8098"}]}]}]}]}
        original["routes"][0]["handle"][0]["routes"].insert(0,private)
        same=copy.deepcopy(original)
        check=config("127.0.0.1:17443")
        old={"apps":{"http":{"servers":{"a":original}}}}
        new={"apps":{"http":{"servers":{"a":same,"b":check}}}}
        host.verify_adaptation(old,new,NAME)
        check["routes"][0]["handle"][0]["routes"].insert(0,private)
        with self.assertRaises(ValueError):host.verify_adaptation(old,new,NAME)

    def test_wrong_vhost_and_anonymous_access_fail_closed(self):
        def response(name, port, path, **kw):
            if kw.get("http_host"):return (404,b"",REV)
            if path=="/health":return (200,b'{"service":"rad-trader","login_mode":"broker"}',REV)
            if path.startswith("/gateway/"):return (403,b"",REV)
            return (401,b"",REV)
        with patch.object(host,"request",side_effect=response) as check:
            host.verify_live(NAME,ADDRESS,REV)
            self.assertEqual(check.call_args.kwargs["http_host"],"ferry-8-8-8-8.sslip.io")
        def wrong(name,port,path,**kw):
            return (200,b"ferry content",REV) if kw.get("http_host") else response(name,port,path,**kw)
        with patch.object(host,"request",side_effect=wrong),self.assertRaises(ValueError):
            host.verify_live(NAME,ADDRESS,REV)
        with patch.object(host,"request",side_effect=lambda *a,**k:(200,b"{}",REV)),self.assertRaises(ValueError):
            host.verify_live(NAME,ADDRESS,REV)

    def test_key_reuses_exact_current_deploy_identity_and_disallows_shell(self):
        existing='restrict,command="synthetic" ssh-ed25519 AAAA test'
        self.assertEqual(host.existing_key("ssh-ed25519 AAAA",existing),"ssh-ed25519 AAAA")
        with self.assertRaises(ValueError):host.existing_key("ssh-ed25519 AAA",existing)
        with self.assertRaises(ValueError):host.existing_key("ssh-ed25519 AAAA\ncommand='evil'",existing)
        line=host.key_line("ssh-ed25519 AAAA")
        self.assertTrue(line.startswith('restrict,command="/usr/bin/python3 -I '))
        self.assertNotIn("port-forwarding",line)
        self.assertNotIn("sudo",line)
        connector=Mock()
        for command in ("",None,"/bin/sh","rad-https-check 127.0.0.1:8787"):
            with self.assertRaises(PermissionError):relay.relay(connect=connector,command=command)
        connector.assert_not_called()

    def test_relay_passes_bytes_only_to_fixed_loopback_port(self):
        class Upstream:
            def __init__(self):
                self.sent=[];self.finished=threading.Event();self.read=False
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def settimeout(self,value):pass
            def sendall(self,data):self.sent.append(data)
            def shutdown(self,mode):self.finished.set()
            def recv(self,size):
                if self.read:return b""
                self.read=True
                if not self.finished.wait(3):raise OSError("upload stalled")
                return b"synthetic TLS return"
        peer=Upstream();connector=Mock(return_value=peer);output=io.BytesIO()
        relay.relay(connect=connector,source=io.BytesIO(b"synthetic TLS request"),sink=output,command=relay.COMMAND)
        connector.assert_called_once_with(("127.0.0.1",17443),timeout=10)
        self.assertEqual(peer.sent,[b"synthetic TLS request"])
        self.assertEqual(output.getvalue(),b"synthetic TLS return")

    def test_runner_connects_only_forced_check_identity_and_private_target(self):
        with tempfile.TemporaryDirectory() as folder:
            cmd=proxy.ssh_command(Path(folder),{"host":"10.0.0.1","jump":"100.77.0.1","key":"synthetic","known":"synthetic"})
            self.assertEqual(cmd[-2:],["rad-check@100.77.0.1","rad-https-check"])
            self.assertIn("StrictHostKeyChecking=yes",cmd)
            self.assertNotIn("-L",cmd)
            self.assertNotIn("ubuntu@",str(cmd))
        with tempfile.TemporaryDirectory() as folder,self.assertRaises(ValueError):
            proxy.ssh_command(Path(folder),{"host":"8.8.8.8","key":"synthetic","known":"synthetic"})

    def test_actual_loopback_proxy_relays_independent_binary_connections(self):
        import socket
        command=[sys.executable,"-c","import os; data=os.read(0,65536); os.write(1,data)"]
        with proxy.Proxy(command,("127.0.0.1",0)) as server:
            worker=threading.Thread(target=server.serve_forever);worker.start()
            try:
                messages=[b"\x16\x03\x01first\x00",b"\x17\x03\x03second\xff"]
                with socket.create_connection(server.server_address,timeout=5) as a, \
                     socket.create_connection(server.server_address,timeout=5) as b:
                    for conn,data in zip((a,b),messages):conn.sendall(data)
                    for conn,data in zip((a,b),messages):
                        with conn.makefile("rb") as stream:self.assertEqual(stream.read(len(data)),data)
            finally:
                server.shutdown();worker.join(5)
            self.assertFalse(worker.is_alive())

    def test_caddy_reload_failure_restores_original_without_authorizing(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"Caddyfile"
            old=NAME+" {\n reverse_proxy 127.0.0.1:8787\n}\n"
            path.write_text(old)
            with patch.object(host,"CADDY",path),patch.object(host,"adapted"),patch.object(host,"verify_adaptation"), \
                 patch.object(host,"run") as commands,patch.object(host,"verify_live",side_effect=ValueError("wrong host")):
                with self.assertRaises(ValueError):host.configure_caddy(NAME,ADDRESS,REV)
            self.assertEqual(path.read_text(),old)
            self.assertEqual(sum(call.args[:3]==("/usr/bin/systemctl","reload","caddy") for call in commands.call_args_list),2)

    def test_ci_acceptance_uses_deploy_identity_not_operator(self):
        env={"GITHUB_EVENT_NAME":"push","GITHUB_REF":"refs/heads/master","RUNNER_ENVIRONMENT":"github-hosted",
             "RAD_OCI_PUBLIC_HOST":"8.8.8.8","RAD_DEPLOY_HOST":"10.0.0.1","RAD_DEPLOY_JUMP_HOST":"100.77.0.1",
             "RAD_DEPLOY_SSH_KEY":"synthetic-deploy","RAD_DEPLOY_KNOWN_HOSTS":"synthetic-host",
             "RAD_OCI_ADMIN_SSH_KEY":"synthetic-operator","RAD_VIEW_PASSWORD":"synthetic-password"}
        with patch.dict(os.environ,env,clear=True),patch.object(private_acceptance,"wait_ready") as ready,\
             patch.object(private_acceptance.subprocess,"Popen") as process,patch.object(private_acceptance.subprocess,"run") as browser:
            private_acceptance.run_ci()
        child=process.return_value.__enter__.return_value
        payload=child.stdin.write.call_args.args[0]
        self.assertIn(b"synthetic-deploy",payload);self.assertNotIn(b"synthetic-operator",payload)
        self.assertIn("https_check_proxy.py",str(process.call_args.args[0]))
        self.assertNotIn("synthetic-deploy",str(browser.call_args.kwargs["env"]))
        self.assertNotIn("synthetic-operator",str(browser.call_args.kwargs["env"]))
        self.assertNotIn("RAD_VIEW_PASSWORD",browser.call_args.kwargs["env"])
        self.assertEqual(browser.call_args.kwargs["env"]["RAD_CHECK_PRIVATE_ROUTE"],"relay")
        ready.assert_called_once_with(child,NAME)
        child.terminate.assert_called_once()
        env["GITHUB_REF"]="refs/pull/1/merge"
        with patch.dict(os.environ,env,clear=True),self.assertRaises(ValueError):
            private_acceptance.run_ci()
