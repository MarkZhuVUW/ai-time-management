import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import shutil
import zipfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from unittest.mock import Mock

ROOT=Path(__file__).parents[1]
sys.path.insert(0,str(ROOT))
import bootstrap_readonly as client
import setup_readonly_host as host
import install_ibapi as sdk


class ReadonlySetupTests(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.agent=Path(self.folder.name)/'gateway-agent.jar'
        self.write_agent('a'*40)

    def write_agent(self,revision):
        with zipfile.ZipFile(self.agent,'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\nPremain-Class: rad.gateway.LoginAgent\nRad-Source-Revision: '+revision+'\n')
            archive.writestr('rad/gateway/LoginAgent.class',b'synthetic class, never executed')

    def settings(self):
        return {'RAD_DEPLOY_HOST':'100.64.0.2','RAD_OCI_PUBLIC_HOST':'8.8.8.8','RELEASE_SHA':'a'*40,
                'RAD_VIEW_PASSWORD':'','RAD_GATEWAY_AGENT_JAR':str(self.agent)}

    def test_native_installer_matches_target_processor_and_keeps_integrity_pin(self):
        x64 = host.gateway_installer("x86_64")
        arm = host.gateway_installer("aarch64")
        self.assertTrue(x64[0].endswith("-linux-x64.sh"))
        self.assertTrue(arm[0].endswith("-linux-arm.sh"))
        self.assertEqual(host.gateway_installer("AMD64"), x64)
        self.assertEqual(host.gateway_installer("arm64"), arm)
        self.assertNotEqual(x64[1], arm[1])
        for url, digest in (x64, arm):
            self.assertTrue(url.startswith("https://download2.interactivebrokers.com/installers/ibgateway/"))
            self.assertRegex(digest, r"^[a-f0-9]{64}$")

    def test_arm_webkit_fallback_preserves_heap_bridge_and_tls_options(self):
        original = ("-Xmx1024m\n-Xms64m\n-Djavax.net.ssl.trustStore=/etc/ssl/private/vendor-store\n"
                    "-javaagent:/opt/rad-ibgateway/login-agent.jar=/run/rad-gateway-login/control.sock\n"
                    "-Dcom.sun.webkit.useHTTP2Loader=true\n-Dcom.sun.webkit.useHTTP2Loader=true\n")
        for machine in ("aarch64", "arm64"):
            result = host.gateway_runtime_options(original, machine)
            self.assertEqual(result.count("-Dcom.sun.webkit.useHTTP2Loader="), 1)
            self.assertIn("-Dcom.sun.webkit.useHTTP2Loader=false\n", result)
            for line in original.splitlines()[:4]:
                self.assertIn(line + "\n", result)
            self.assertEqual(host.gateway_runtime_options(result, machine), result)

    def test_webkit_mitigation_does_not_change_x64_or_accept_other_processors(self):
        original = "-Xmx256m\n-Dcom.sun.webkit.useHTTP2Loader=true\n"
        for machine in ("x86_64", "AMD64"):
            self.assertEqual(host.gateway_runtime_options(original, machine), original)
        with self.assertRaisesRegex(RuntimeError, "Unsupported native Gateway architecture"):
            host.gateway_runtime_options(original, "ppc64le")

    def test_unsupported_processor_fails_before_host_setup_or_network_access(self):
        with patch.object(host.os, "geteuid", return_value=0), \
             patch.object(host.platform, "machine", return_value="ppc64le"), \
             patch.object(host, "urlopen") as network, patch.object(host, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "Unsupported native Gateway architecture"):
                host.setup({"revision": "a" * 40})
            network.assert_not_called()
            run.assert_not_called()

    def test_native_bridge_must_be_the_same_tested_release(self):
        self.write_agent('b'*40)
        with patch.dict(os.environ,self.settings()):
            with self.assertRaises(ValueError):client.payload()
        self.agent.write_bytes(b'x'*200001)
        with patch.dict(os.environ,self.settings()):
            with self.assertRaises(ValueError):client.payload()

    def test_only_pinned_private_operator_and_existing_public_address_are_admitted(self):
        with patch.dict(os.environ,self.settings()):
            data=client.payload()
            self.assertEqual(data['origin'],'https://rad-trader.8-8-8-8.sslip.io')
            self.assertEqual(set(data['files']),{'setup_readonly_host.py','install_ibapi.py','install_novnc.py','receiver.py'})
            self.assertNotIn('RAD_OCI_API_KEY',data)
            compile(client.REMOTE.replace('__DATA__',repr(json.dumps(data))),'root','exec')
        for field,value in [('RAD_DEPLOY_HOST','8.8.8.8'),('RAD_OCI_PUBLIC_HOST','127.0.0.1'),
                            ('RELEASE_SHA','bad'),('RAD_VIEW_PASSWORD','line\nbreak'),
                            ('RAD_VIEW_PASSWORD','line\rbreak'),('RAD_VIEW_PASSWORD','null\x00byte')]:
            with patch.object(client.os,'environ',{**self.settings(),field:value}):
                with self.assertRaises(ValueError):client.payload()

    def test_owner_password_is_preserved_without_a_length_or_alphabet_rule(self):
        for password in ('test-pass', '短口令', ' a$"\\ '):
            with patch.dict(os.environ,{**self.settings(),'RAD_VIEW_PASSWORD':password}):
                self.assertEqual(client.payload()['password'],password)

    def test_live_login_probe_checks_session_and_protected_gui_then_logs_out(self):
        opener=Mock()
        opener.open.side_effect=[io.BytesIO(b'{"csrf":"synthetic-token"}'),
            io.BytesIO(b'{"csrf":"synthetic-token"}'),io.BytesIO(b'<html>noVNC<input id="native-text"></html>'),
            io.BytesIO(b'import sendText'),io.BytesIO(b'export default class RFB'),io.BytesIO(b'{}')]
        with patch.object(client,'build_opener',return_value=opener):
            self.assertTrue(client.verify_website_login('https://viewer.example','test-pass'))
        requests=[c.args[0] for c in opener.open.call_args_list]
        self.assertEqual([r if isinstance(r,str) else r.full_url for r in requests],
            ['https://viewer.example/api/login','https://viewer.example/api/session',
             'https://viewer.example'+client.GATEWAY_PATH,'https://viewer.example/gateway/input.js',
             'https://viewer.example/gateway/core/rfb.js','https://viewer.example/api/logout'])
        self.assertIn('href="'+client.GATEWAY_PATH.replace('&','&amp;')+'"',
            (ROOT.parent/'site/index.html').read_text())
        self.assertEqual(json.loads(requests[0].data),{'password':'test-pass'})
        self.assertEqual(requests[-1].get_header('X-csrf-token'),'synthetic-token')

    def test_live_login_probe_refuses_wrong_gui_and_still_revokes_its_session(self):
        opener=Mock()
        opener.open.side_effect=[io.BytesIO(b'{"csrf":"synthetic-token"}'),
            io.BytesIO(b'{"csrf":"synthetic-token"}'),io.BytesIO(b'login required'),io.BytesIO(b'{}')]
        with patch.object(client,'build_opener',return_value=opener):
            with self.assertRaises(RuntimeError):client.verify_website_login('https://viewer.example','test-pass')
        self.assertTrue(opener.open.call_args.args[0].full_url.endswith('/api/logout'))

    def test_gateway_proxy_requires_website_session_and_has_bounded_streams(self):
        config=host.caddy_config('rad-trader.8-8-8-8.sslip.io')
        self.assertLess(config.index('forward_auth'),config.index('127.0.0.1:6080'))
        self.assertIn('/api/proxy-auth',config);self.assertIn('stream_timeout 10m',config)
        self.assertIn('header_up -Tailscale-User-Login',config)
        self.assertIn('handle /gateway/*',config)
        self.assertIn('/gateway/input-model.js',config)
        self.assertIn('uri strip_prefix /gateway',config)
        for value in ('evil.example','rad-trader.x.sslip.io\n{','rad-trader.x.sslip.io/path'):
            with self.assertRaises(ValueError):host.caddy_config(value)
        service=host.unit('app','/opt/gateway',memory='MemoryMax=550M')
        self.assertIn('User=rad-gateway',service);self.assertIn('NoNewPrivileges=true',service)
        self.assertIn('MemoryMax=550M',service)

    def test_only_web_ports_can_be_public_not_gateway_app_or_ssh(self):
        def rule(port=443,maximum=None,source='0.0.0.0/0',protocol='6'):
            return SimpleNamespace(direction='INGRESS',source=source,protocol=protocol,
                tcp_options=SimpleNamespace(destination_port_range=SimpleNamespace(min=port,max=maximum or port)))
        self.assertEqual(client.web_rule_ports([rule(80),rule()]),{80,443})
        for bad in (rule(22),rule(4001),rule(5901),rule(6080),rule(8787),rule(80,443),rule(protocol='all')):
            with self.assertRaises(RuntimeError):client.web_rule_ports([bad])

    def test_vendor_installer_digest_and_size_are_checked_before_execution(self):
        class Response(io.BytesIO):pass
        with tempfile.TemporaryDirectory() as folder,patch.object(sdk,'urlopen',return_value=Response(b'unexpected')):
            with self.assertRaises(RuntimeError):sdk.download(sdk.URL,sdk.SHA256,Path(folder)/'sdk',100)
        with tempfile.TemporaryDirectory() as folder,patch.object(sdk,'urlopen',return_value=Response(b'oversize')):
            with self.assertRaises(RuntimeError):sdk.download(sdk.URL,sdk.SHA256,Path(folder)/'sdk',2)

    def test_os_firewall_adds_only_web_rules_and_never_flushes_other_rules(self):
        def fake(args,**kwargs):
            return SimpleNamespace(returncode=1 if '-C' in args else 0)
        with patch.object(shutil,'which',return_value='/usr/sbin/iptables'),patch.object(subprocess,'run',side_effect=fake) as run:
            exec(compile(host.WEB_FIREWALL,'web-firewall','exec'),{})
        calls=[c.args[0] for c in run.call_args_list]
        self.assertEqual(len(calls),4)
        self.assertEqual({c[c.index('--dport')+1] for c in calls},{'80','443'})
        self.assertFalse(any('-F' in c or '-P' in c for c in calls))
        with patch.object(shutil,'which',return_value='/usr/sbin/iptables'),patch.object(subprocess,'run',return_value=SimpleNamespace(returncode=2)) as run:
            with self.assertRaises(SystemExit):exec(compile(host.WEB_FIREWALL,'web-firewall','exec'),{})
            self.assertEqual(run.call_count,1)

    def test_public_setup_refuses_non_readonly_server_before_host_changes(self):
        with patch.object(host.os,'geteuid',return_value=0),patch.object(host,'urlopen',return_value=io.BytesIO(b'{"read_only":false}')),patch.object(host,'run') as run:
            with self.assertRaises(RuntimeError):host.setup({'revision':'a'*40})
            run.assert_not_called()

    def test_window_http_readiness_recovers_from_startup_reset(self):
        with patch.object(host,'urlopen',side_effect=[ConnectionResetError(),io.BytesIO(b'export default class RFB')]) as open_url, \
             patch.object(host.time,'monotonic',return_value=0),patch.object(host.time,'sleep') as sleep:
            host.verify_gateway_web()
            self.assertEqual(open_url.call_count,2)
            sleep.assert_called_once_with(2)
            self.assertEqual(open_url.call_args.args[0],'http://127.0.0.1:6080/core/rfb.js')

    def test_reinstalled_window_assets_restart_web_even_with_unchanged_units(self):
        with patch.object(host,'run') as run:
            host.start_gateway_services(set(),False)
            calls=[call.args[0] for call in run.call_args_list]
            self.assertEqual(calls[0],['systemctl','stop','rad-gateway-web.service'])
            self.assertEqual(calls[-1],['systemctl','enable','--now','rad-gateway-web.service'])
            self.assertFalse(any(call[:2]==['systemctl','stop'] and 'rad-gateway-app.service' in call for call in calls))
        with patch.object(host,'run') as run:
            host.start_gateway_services({'desktop'},True)
            self.assertEqual(run.call_args_list[0].args[0],['systemctl','stop','rad-gateway-web.service',
                'rad-gateway-app.service','rad-gateway-window.service','rad-gateway-desktop.service'])
        with patch.object(host,'run') as run:
            host.start_gateway_services(set(),True)
            self.assertIn(unittest.mock.call(['systemctl','stop','rad-gateway-app.service']),run.call_args_list)

    def test_window_http_readiness_is_bounded_and_rejects_wrong_asset(self):
        with patch.object(host,'urlopen',side_effect=ConnectionResetError()), \
             patch.object(host.time,'monotonic',side_effect=[0,61]),patch.object(host.time,'sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError,'not ready before timeout'):host.verify_gateway_web()
            sleep.assert_not_called()
        with patch.object(host,'urlopen',return_value=io.BytesIO(b'wrong asset')),patch.object(host.time,'sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError,'asset check failed'):host.verify_gateway_web()
            sleep.assert_not_called()

    def test_existing_host_network_reconciliation_uses_keyword_sdk_filter_and_preserves_groups(self):
        instance=SimpleNamespace(freeform_tags={'managed-by':'rad-trader-oracle'},lifecycle_state='RUNNING',
                                 compartment_id='compartment',id='instance')
        compute=SimpleNamespace(get_instance=lambda _:SimpleNamespace(data=instance),
            list_vnic_attachments=lambda compartment,instance_id:SimpleNamespace(data=[SimpleNamespace(lifecycle_state='ATTACHED',vnic_id='vnic')]))
        group=SimpleNamespace(display_name='rad-trader-readonly-web',freeform_tags={'managed-by':'rad-trader-oracle'},id='web')
        def list_groups(*,compartment_id,vcn_id):
            self.assertEqual((compartment_id,vcn_id),('compartment','vcn'))
            return SimpleNamespace(data=[group])
        def rule(port):
            return SimpleNamespace(direction='INGRESS',source='0.0.0.0/0',protocol='6',
                tcp_options=SimpleNamespace(destination_port_range=SimpleNamespace(min=port,max=port)))
        network=SimpleNamespace(get_vnic=lambda _:SimpleNamespace(data=SimpleNamespace(id='vnic',public_ip='8.8.8.8',subnet_id='subnet',nsg_ids=['other'])),
            get_subnet=lambda _:SimpleNamespace(data=SimpleNamespace(vcn_id='vcn')),list_network_security_groups=list_groups,
            list_network_security_group_security_rules=lambda _:SimpleNamespace(data=[rule(80),rule(443)]),update_vnic=Mock())
        sdk=SimpleNamespace(core=SimpleNamespace(ComputeClient=lambda _:compute,VirtualNetworkClient=lambda _:network,
            models=SimpleNamespace(UpdateVnicDetails=SimpleNamespace)),pagination=SimpleNamespace(
                list_call_get_all_results=lambda fn,*args,**kwargs:fn(*args,**kwargs)))
        settings={**self.settings(),'RAD_OCI_INSTANCE_ID':'instance','RAD_OCI_API_KEY':'synthetic-only',
            'RAD_OCI_CONFIG':'[DEFAULT]\nuser=test\ntenancy=test\nfingerprint=test\nregion=test\n'}
        with patch.dict(os.environ,settings),patch.dict(sys.modules,{'oci':sdk}):client.open_web_ports()
        self.assertEqual(network.update_vnic.call_args.args[0],'vnic')
        self.assertEqual(network.update_vnic.call_args.args[1].nsg_ids,['other','web'])

