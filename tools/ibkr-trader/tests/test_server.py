import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from rad.server import App, handler, main, configured_broker, production_read_only_config
from rad.engine import Engine
from rad.journal import Journal
from rad.risk import Rejected
from rad.gateway_login import response as gateway_response
from fakes import FakeBroker, ORDER, CONTRACTS, history_fixture
from rad.strategy_store import StrategyStore

PASSWORD='test-pass'  # Synthetic and deliberately below the former length gates.


class HTTPTests(unittest.TestCase):
    def test_release_header_tracks_static_switch_without_restart(self):
        root=Path(self.tmp.name)
        current=root/"current"
        for revision in ("a"*40,"b"*40):
            (root/revision/"site").mkdir(parents=True)
        current.symlink_to(root/("a"*40))
        site=current/"site"
        with patch("rad.server.SITE",site),patch("rad.server.PRODUCTION_SITE",site):
            self.assertEqual(self.request("/health")[1]["X-Rad-Release"],"a"*40)
            current.unlink();current.symlink_to(root/("b"*40))
            self.assertEqual(self.request("/api/dashboard")[1]["X-Rad-Release"],"b"*40)

    def test_attended_broker_auth_requires_web_session_origin_and_csrf_and_cannot_trade(self):
        bridge=Mock();bridge.status.return_value=gateway_response('login_ready')
        bridge.login.return_value=gateway_response('awaiting_confirmation')
        self.app.gateway_login=bridge
        body={'attempt_id':'a'*36,'username':'synthetic-user','password':'synthetic-only'}
        self.assertEqual(self.request('/api/gateway-login/status')[0],401)
        self.assertEqual(self.request('/api/gateway-login',body)[0],401)
        self.login()
        self.assertEqual(self.request('/api/gateway-login/status')[2]['state'],'login_ready')
        self.assertEqual(self.request('/api/gateway-login',body,headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/gateway-login',body,headers={'X-CSRF-Token':'bad'})[0],403)
        bridge.login.assert_not_called()
        status,headers,result=self.request('/api/gateway-login',body)
        self.assertEqual(status,202);self.assertEqual(result['state'],'awaiting_confirmation')
        self.assertNotIn(body['password'],str(result));self.assertEqual(headers['Cache-Control'],'no-store')
        bridge.login.assert_called_once_with(body)
        for path in ('/api/submit','/api/cancel','/api/warning','/api/gateway-login/status'):
            self.assertEqual(self.request(path,body)[0],405)
        self.assertEqual(self.b.submit_calls,0)
        self.app.gateway_login=None
        self.assertEqual(self.request('/api/gateway-login/status')[2]['state'],'unavailable')
        self.assertEqual(self.request('/api/gateway-login',body)[0],503)

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.b=FakeBroker();self.b.account='DU123';self.e=Engine(self.b,Journal(Path(self.tmp.name)/'state'),{'USD':'2'})
        self.app=App(self.e,PASSWORD,'http://127.0.0.1',strategy_store=StrategyStore(Path(self.tmp.name)/'strategies.sqlite3'))
        self.server=ThreadingHTTPServer(('127.0.0.1',0),handler(self.app))
        self.origin=f'http://127.0.0.1:{self.server.server_port}';self.app.origin=self.origin
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.stop);self.cookie='';self.csrf=''

    def stop(self):self.server.shutdown();self.server.server_close();self.thread.join()

    def request(self,path,body=None,headers=None,raw=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        h={'Origin':self.origin,'Cookie':self.cookie,'X-CSRF-Token':self.csrf}
        if body is not None or raw is not None:h['Content-Type']='application/json'
        if headers:h.update(headers)
        data=raw if raw is not None else json.dumps(body) if body is not None else None
        conn.request('POST' if data is not None else 'GET',path,body=data,headers=h)
        r=conn.getresponse();payload=r.read();status=r.status;out=dict(r.getheaders());conn.close()
        return status,out,json.loads(payload) if out['Content-Type'].startswith('application/json') else payload

    def login(self):
        status,h,b=self.request('/api/login',{'password':PASSWORD});self.assertEqual(status,200)
        self.cookie=h['Set-Cookie'].split(';')[0];self.csrf=b['csrf']

    def test_empty_host_has_no_account_or_transport_and_blocks_trading(self):
        with patch('rad.server.Transport') as transport:
            broker=configured_broker({'account':None,'live_enabled':False})
            transport.assert_not_called()
        with self.assertRaises(Rejected):configured_broker({'live_enabled':True})
        self.app.engine=Engine(broker,Journal(Path(self.tmp.name)/'empty-state'),{})
        self.login()
        self.assertEqual(self.request('/health')[0],200)
        status,_,data=self.request('/api/dashboard')
        self.assertEqual(status,409);self.assertIn('尚未配置',data['error']);self.assertNotIn('nav_nzd',data)
        self.assertEqual(self.request('/api/diagnostics')[2]['code'],'broker_not_configured')
        for endpoint,body in [('/api/search/ANY',None),('/api/quote/100',None),
                              ('/api/preview',ORDER),('/api/submit',{'token':'none','confirmation':'确认真实交易'}),
                              ('/api/cancel',{'id':'1'}),('/api/halt',{'halted':False})]:
            self.assertEqual(self.request(endpoint,body)[0],404 if body is None else 405)
        self.assertTrue(self.app.engine.journal.data['halted'])

    def test_tailnet_session_is_opt_in_and_bound_to_exact_owner(self):
        self.assertEqual(self.request('/api/session',headers={'Tailscale-User-Login':'owner@example.com'})[0],401)
        self.app.tailnet_user='owner@example.com'
        self.app.origin=self.origin='https://private.example'
        for headers in ({},{'Tailscale-User-Login':'other@example.com'},{'Tailscale-User-Login':'tag:rad-deploy'}):
            self.assertEqual(self.request('/api/session',headers=headers)[0],401)
        status,h,data=self.request('/api/session',headers={'Tailscale-User-Login':'owner@example.com'})
        self.assertEqual(status,200);self.assertIn('Secure',h['Set-Cookie']);self.assertIn('HttpOnly',h['Set-Cookie'])
        self.assertIn('SameSite=Strict',h['Set-Cookie']);self.csrf=data['csrf'];self.cookie=h['Set-Cookie'].split(';')[0]
        self.assertEqual(self.request('/api/session',headers={'Tailscale-User-Login':'owner@example.com'})[2]['csrf'],self.csrf)
        self.assertEqual(self.request('/api/session',headers={'Tailscale-User-Login':'other@example.com'})[0],401)
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,source_address=('127.0.0.2',0))
        conn.request('GET','/api/session',headers={'Tailscale-User-Login':'owner@example.com'})
        response=conn.getresponse();self.assertEqual(response.status,401);response.read();conn.close()
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port)
        conn.putrequest('GET','/api/session');conn.putheader('Tailscale-User-Login','owner@example.com')
        conn.putheader('Tailscale-User-Login','owner@example.com');conn.endheaders()
        response=conn.getresponse();self.assertEqual(response.status,401);response.read();conn.close()
        self.assertEqual(self.request('/api/halt',{'halted':False},headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/halt',{'halted':False},headers={'X-CSRF-Token':'wrong'})[0],403)
        for owner,origin in [('', 'https://private.example'),('bad\n@example.com','https://private.example'),
                             ('owner@example.com','http://127.0.0.1')]:
            with self.assertRaises(Rejected):App(self.e,PASSWORD,origin,tailnet_user=owner)

    def test_readonly_http_lifecycle_cannot_write_even_with_valid_session(self):
        status,h,body=self.request('/');self.assertEqual(status,200);self.assertIn(b'Rad Trader',body)
        self.assertEqual(h['Cache-Control'],'no-store');self.assertIn("frame-ancestors 'none'",h['Content-Security-Policy'])
        self.assertEqual(self.request('/api/dashboard')[0],401)
        self.assertEqual(self.request('/api/diagnostics')[0],401)
        self.assertEqual(self.request('/health')[2]['version'],2)
        self.assertTrue(self.request('/health')[2]['read_only'])
        self.login();self.assertTrue(self.request('/api/session')[2]['csrf']);self.assertEqual(self.request('/api/dashboard')[2]['nav_nzd'],'4000')
        self.assertEqual(self.request('/api/history')[2]['portfolio'],[])
        diagnostic=self.request('/api/diagnostics')
        self.assertEqual(diagnostic[0],200)
        self.assertFalse(diagnostic[2]['trading_verified'])
        self.assertNotIn('DU123',json.dumps(diagnostic[2]))
        path=Path(self.tmp.name)/'history.json';path.write_text(json.dumps(history_fixture()));self.app.history_path=path
        self.assertEqual(self.request('/api/history')[2]['portfolio'][-1]['value'],'13000')
        portfolio=self.request('/api/dashboard')[2]
        self.assertTrue(portfolio['read_only'])
        for key in ('orders','contracts','live_enabled','unresolved','halted'):
            self.assertNotIn(key,portfolio)
        self.assertEqual(self.request('/api/quote/100')[0],404)
        self.assertEqual(self.request('/api/search/TEST')[0],404)
        for endpoint in ('preview','submit','cancel','halt','warning','reconcile'):
            self.assertEqual(self.request('/api/'+endpoint,{'halted':False,'id':'123','token':'x'})[0],405)
        self.assertEqual(self.b.submit_calls,0)
        self.assertTrue(self.e.journal.data['halted'])
        self.assertEqual(self.request('/api/proxy-auth')[0],200)
        self.assertEqual(self.request('/api/proxy-auth',headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/logout',{})[0],200);self.assertEqual(self.request('/api/dashboard')[0],401)

    def test_csrf_expiry_errors_and_no_private_files(self):
        self.assertEqual(self.request('/api/login',{'password':PASSWORD},headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/login',{'password':'incorrect'})[0],401)
        self.login()
        self.assertEqual(self.request('/api/halt',{'halted':False},headers={'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request('/private/state')[0],404)
        self.assertEqual(self.request('/api/missing',{})[0],405)
        self.assertEqual(self.request('/api/preview',{})[0],405)
        self.assertEqual(self.request('/api/submit',{})[0],405)
        self.assertEqual(self.request('/api/halt',raw='[]')[0],409)
        self.assertEqual(self.request('/api/halt',raw='{')[0],400)
        self.assertEqual(self.request('/api/halt',raw='{}',headers={'Content-Type':'text/plain'})[0],409)
        self.assertEqual(self.request('/api/halt',raw=' '*8193)[0],409)
        self.b.offline=True;self.assertEqual(self.request('/api/dashboard')[0],409)
        self.b.offline=False
        self.app.history_path=Path(self.tmp.name)/'not-there';self.assertEqual(self.request('/api/history')[0],503)
        self.app.sessions[self.cookie.split('=',1)[1]]['expiry']=0
        self.assertEqual(self.request('/api/session')[0],401)

    def test_subclass_http11_routes_get_independent_request_ids(self):
        app=self.app
        class GatewayHandler(handler(app)):
            protocol_version='HTTP/1.1'
            def do_GET(self):
                if self.path=='/synthetic-asset':
                    return self.output(200,b'fixture','text/javascript',gateway=True)
                return super().do_GET()
        server=ThreadingHTTPServer(('127.0.0.1',0),GatewayHandler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
        try:
            ids=[]
            for path in ('/synthetic-asset','/health','/synthetic-asset','/api/session'):
                conn.request('GET',path)
                result=conn.getresponse()
                ids.append(result.getheader('X-Request-ID'))
                self.assertEqual(result.status,401 if path=='/api/session' else 200)
                result.read()
            self.assertEqual(len(set(ids)),4)
            for request_id in ids:
                self.assertEqual(len(request_id),16)
                self.assertTrue(all(c in '0123456789abcdef' for c in request_id))
        finally:
            conn.close();server.shutdown();server.server_close();thread.join()

    def test_debug_events_require_auth_and_errors_have_request_id(self):
        self.assertEqual(self.request('/api/events')[0],401)
        self.login()
        status,headers,body=self.request('/api/halt',raw='{')
        self.assertEqual(status,400)
        self.assertEqual(body['code'],'invalid_json')
        self.assertEqual(body['request_id'],headers['X-Request-ID'])
        status,_,body=self.request('/api/events')
        self.assertEqual(status,200)
        self.assertIsInstance(body['events'],list)
        self.assertTrue(any(e.get('code')=='invalid_json' for e in body['events']))
        self.assertNotIn(PASSWORD,json.dumps(body))

    def test_gateway_auth_preserves_cookie_and_origin_checks_with_query_parameters(self):
        path='/api/proxy-auth?autoconnect=1&resize=scale&path=gateway/websockify'
        self.assertEqual(self.request(path,headers={'Tailscale-User-Login':'forged@example.com'})[0],401)
        self.login()
        self.assertEqual(self.request(path)[0],200)
        self.assertEqual(self.request(path,headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request(path,headers={'Cookie':''})[0],401)
        self.assertEqual(self.request('/api/proxy-auth/other?autoconnect=1')[0],404)

    def test_phone_gateway_assets_require_session_and_only_same_origin_embedding(self):
        paths=['/gateway/vnc.html?autoconnect=1&path=evil.example','/gateway/input.js',
               '/gateway/input.css','/gateway/input-model.js']
        for path in paths:self.assertEqual(self.request(path)[0],401)
        self.login()
        for path in paths:
            status,headers,body=self.request(path)
            self.assertEqual(status,200);self.assertTrue(body)
            self.assertEqual(headers['Cache-Control'],'no-store')
            self.assertIn("frame-ancestors 'self'",headers['Content-Security-Policy'])
            self.assertEqual(self.request(path,headers={'Origin':'https://evil.example'})[0],403)
        self.assertIn(b'id="native-text"',self.request(paths[0])[2])
        self.assertIn("frame-ancestors 'none'",self.request('/')[1]['Content-Security-Policy'])
        self.assertEqual(self.request('/gateway/../config.json')[0],404)
        self.request('/api/logout',{})
        self.assertEqual(self.request(paths[0])[0],401)

    def test_invalid_app_config_and_brute_force_limit(self):
        for origin in ['http://example.com','https://example.com/path','https://u:p@example.com','https://example.com?q=1']:
            with self.assertRaises(Rejected):App(self.e,PASSWORD,origin)
        for password in ('',None,123,'line\nbreak','line\rbreak','null\x00byte'):
            with self.assertRaises(Rejected):App(self.e,password,'https://private.example')
        chosen=App(self.e,' 短口令$ ','https://private.example')
        with self.assertRaises(PermissionError):chosen.login('短口令$','synthetic-client')
        token,_=chosen.login(' 短口令$ ','synthetic-client');self.assertTrue(chosen.session(token))
        for _ in range(10):self.assertEqual(self.request('/api/login',{'password':'wrong'})[0],401)
        self.assertEqual(self.request('/api/login',{'password':PASSWORD})[0],409)
        self.app.attempts={'expired':[time.time()-400]};self.login()

    def test_security_request_framing_and_origin(self):
        self.login()
        self.assertEqual(self.request('/api/dashboard',headers={'Sec-Fetch-Site':'cross-site'})[0],403)
        self.assertEqual(self.request('/api/dashboard',headers={'Origin':'https://other.example'})[0],403)
        self.assertEqual(self.request('/api/halt',raw='{"a":1,"a":2}')[0],409)
        self.assertEqual(self.request('/api/halt',raw='{}',headers={'Transfer-Encoding':'chunked'})[0],409)
        self.assertEqual(self.request('/api/halt',raw='{}',headers={'X-CSRF-Token':'é'})[0],403)
        for name in ('start','broker_login'):
            for _ in range(12):self.app.throttle(name)
            with self.assertRaises(Rejected):self.app.throttle(name)
        self.app.origin=self.origin='https://private.example'
        self.assertEqual(self.request('/')[1]['Strict-Transport-Security'],'max-age=31536000')
        self.assertEqual(self.request('/')[1]['X-Frame-Options'],'DENY')
        self.assertEqual(self.request('/')[1]['Cross-Origin-Resource-Policy'],'same-origin')
        self.assertIn('Secure',self.request('/api/logout',{})[1]['Set-Cookie'])

    def test_owner_device_gate(self):
        self.app.owner_key=b'x'*32
        pool=Mock();pool.access.side_effect=PermissionError;pool.start.return_value=('token','csrf')
        self.app.tenant_pool=pool
        status,_,body=self.request('/api/start',{})
        self.assertEqual(status,403);self.assertEqual(body['code'],'owner_required');pool.start.assert_not_called()
        self.assertEqual(self.request('/api/owner/unlock',{'password':'wrong'})[0],401)
        status,h,body=self.request('/api/owner/unlock',{'password':PASSWORD})
        self.assertEqual(status,200);self.assertTrue(body['trusted'])
        device=h['Set-Cookie'].split(';')[0]
        self.assertIn('HttpOnly',h['Set-Cookie'])
        self.assertEqual(self.request('/api/start',{},headers={'Cookie':device+'x'})[0],403)
        self.assertEqual(self.request('/api/start',{},headers={'Cookie':device})[0],200)
        pool.start.assert_called_once()
        self.assertFalse(self.app.sessions)
        self.assertFalse(self.app.owner_device(device.split('=',1)[1]+'x'))

    def test_https_secure_cookie_and_entrypoint_loopback(self):
        self.app.origin='https://private.example'
        status,h,_=self.request('/api/login',{'password':PASSWORD},headers={'Origin':'https://private.example'})
        self.assertEqual(status,200);self.assertIn('; Secure',h['Set-Cookie'])
        path=Path(self.tmp.name)/'config.json'
        path.write_text(json.dumps({'state_file':str(Path(self.tmp.name)/'runtime'),'account':'DU123','contracts':CONTRACTS,
                                    'max_order_nzd':'10000','broker_url':'https://localhost:5000/v1/api','fee_bounds':{'USD':'2'},'origin':self.origin}))
        with patch.dict(os.environ,{'RAD_CONFIG':str(path),'RAD_PASSWORD':PASSWORD}),patch('rad.server.BoundedHTTPServer') as server:
            main();self.assertEqual(server.call_args[0][0],('127.0.0.1',8787))

    def test_web_api_transport_is_also_readonly_and_live_flags_are_rejected(self):
        settings={'account':'DU123','contracts':CONTRACTS,'max_order_nzd':'1000',
                  'broker_url':'https://localhost:5000/v1/api'}
        broker=configured_broker(settings)
        for method in ('POST','DELETE','PUT','PATCH'):
            with self.assertRaises(Rejected):broker.request(method,'/iserver/account/DU123/orders',{})
        with self.assertRaises(Rejected):broker.request('GET','/iserver/accounts',{})
        with self.assertRaises(Rejected):configured_broker({**settings,'live_enabled':True})
        with patch('rad.server.Transport.__call__',return_value={'ok':True}):
            self.assertEqual(broker.request('GET','/iserver/accounts'),{'ok':True})

    def test_strategy_write_transport_requires_explicit_paper_configuration_and_exact_moc_moo_orders(self):
        settings={'account':'DU123','contracts':CONTRACTS,'max_order_nzd':'1000',
                  'broker_url':'https://localhost:5000/v1/api','strategy_execution_enabled':True}
        with self.assertRaises(Rejected):
            configured_broker({**settings,'account':'U123'})
        # TWS/Gateway path carries the per-mode opt-ins; Web API live is rejected.
        tws_broker=configured_broker({**settings,'broker_kind':'tws'})
        self.assertTrue(tws_broker.paper_execution_enabled)
        self.assertFalse(tws_broker.live_execution_enabled)
        self.assertEqual((tws_broker.live_port,tws_broker.paper_port),(4001,4002))
        with self.assertRaises(Rejected):
            configured_broker({**settings,'live_strategy_execution_enabled':True})
        with self.assertRaises(Rejected):
            configured_broker({**settings,'live_strategy_execution_enabled':'true'})
        with self.assertRaises(Rejected):
            configured_broker({**settings,'account':None})
        with self.assertRaises(Rejected):
            configured_broker({**settings,'strategy_execution_enabled':'true'})
        broker=configured_broker(settings)
        self.assertTrue(broker.strategy_execution_enabled)
        order={'order_ref':'rad-strat-'+'a'*40,'conid':'100','symbol':'TEST','currency':'USD',
               'listing_exchange':'NASDAQ.NMS',
               'side':'BUY','order_type':'MOC','tif':'DAY','quantity':2}
        with patch('rad.server.Transport.__call__',return_value=[{'order_id':'123','order_status':'Submitted'}]) as call:
            broker.submit_strategy_order(order)
        call.assert_called_once()
        self.assertEqual(call.call_args.args[1],'/iserver/account/DU123/orders')
        ticket=call.call_args.args[2]['orders'][0]
        self.assertEqual((ticket['orderType'],ticket['side'],ticket['tif']),('MOC','BUY','DAY'))
        with self.assertRaises(Rejected):
            broker.request('POST','/iserver/account/DU123/orders',{'orders':[{
                **ticket,'orderType':'LMT','price':100,
            }]})
        with patch('rad.server.Transport.__call__',return_value={'msg':'Request was submitted'}) as call:
            broker.cancel_strategy_order('123')
        call.assert_called_once()
        with self.assertRaises(Rejected):
            broker.request('DELETE','/iserver/account/DU123/order/abc')
        with self.assertRaises(Rejected):
            broker.request('POST','/iserver/account/DU123/orders/whatif',{'orders':[ticket]})

    def test_production_retirement_overrides_both_stale_opt_ins_and_preserves_ledger(self):
        config={"broker_kind":"tws","account":"DU123",
                "strategy_execution_enabled":True,"live_strategy_execution_enabled":True}
        readonly=production_read_only_config(config)
        self.assertTrue(config["strategy_execution_enabled"])
        self.assertTrue(config["live_strategy_execution_enabled"])
        broker=configured_broker(readonly)
        self.assertFalse(broker.paper_execution_enabled)
        self.assertFalse(broker.live_execution_enabled)
        self.assertFalse(broker.execution_enabled("PAPER"))
        self.assertFalse(broker.execution_enabled("LIVE"))
        store=self.app.strategy_store
        self.app.strategy_store=None
        self.b.paper=True
        self.assertFalse(self.request('/health')[2]['strategies_available'])
        self.login()
        for endpoint, body in (
            ('/api/strategies',None),('/api/strategy-control',None),
            ('/api/strategies',{"name":"Test","symbol":"TEST"}),
            ('/api/strategy-control',{"halted":False}),
            ('/api/strategies/synthetic/lifecycle',{"action":"START"}),
        ):
            with self.subTest(endpoint=endpoint,body=body):
                self.assertEqual(self.request(endpoint,body)[0],409)
        self.assertIsNone(self.app.ensure_strategy_runner())
        self.assertEqual(self.b.submit_calls,0)
        self.assertTrue(store.path.is_file())
        self.assertEqual(self.request('/api/dashboard')[0],200)

    def test_strategy_api_requires_session_csrf_and_scopes_records_to_account(self):
        self.assertEqual(self.request('/api/strategies')[0],401)
        self.login()
        self.assertEqual(self.request('/api/strategies')[0],200)
        create={'name':'MU Overnight','symbol':'MU'}
        self.assertEqual(self.request('/api/strategies',create,headers={'X-CSRF-Token':'bad'})[0],403)
        status,_,item=self.request('/api/strategies',create)
        self.assertEqual(status,201)
        self.assertEqual(item['status'],'DISABLED')
        self.assertEqual(item['trading_mode'],'PAPER')
        self.assertEqual(self.request('/api/strategies')[2]['count'],1)
        self.assertTrue(self.request('/api/strategies')[2]['control']['global_halt'])
        self.assertFalse(self.request('/api/strategies')[2]['execution_enabled'])
        self.assertEqual(self.request('/api/strategies/'+item['id']+'/lifecycle',{'action':'ENABLE'})[0],409)
        self.assertEqual(self.request('/api/strategies/'+item['id']+'/lifecycle',{'action':'START'})[0],409)
        self.assertEqual(self.request('/api/strategy-control',{'halted':False,'confirmation':'RESUME PAPER STRATEGIES'})[0],409)
        self.assertEqual(self.request('/api/strategy-control',{'halted':True})[0],200)
        self.assertEqual(self.request('/api/strategies/'+item['id']+'/capital-events')[2]['events'],
                         [{'type':'ALLOCATION','amount':'1000'}])
        performance=self.request('/api/strategies/'+item['id']+'/performance')
        self.assertEqual(performance[0],200)
        self.assertEqual(performance[2]['current']['equity'],'1000')
        self.assertEqual(len(performance[2]['history']),1)
        export=self.request('/api/strategies/'+item['id']+'/export.csv')
        self.assertEqual(export[0],200)
        self.assertIn(b'record_type,date,action',export[2])
        self.assertEqual(self.request('/api/strategies/'+item['id']+'/capital-events',
                                      {'type':'ALLOCATION','amount':'250'})[0],201)
        self.assertEqual(len(self.request('/api/strategies/'+item['id']+'/capital-events')[2]['events']),2)
        self.assertEqual(self.request('/api/strategies')[2]['strategies'][0]['net_allocated_capital'],'1250')
        self.assertEqual(self.request('/api/strategies/'+item['id'],{'name':'Edited','symbol':'NVDA'})[2]['name'],'Edited')
        changed_capital=self.request('/api/strategies/'+item['id'],{'name':'Edited','symbol':'NVDA','allocated_capital':'1500'})
        self.assertEqual(changed_capital[0],409)
        self.b.account='DU999'
        self.assertEqual(self.request('/api/strategies/'+item['id'])[0],404)
        self.b.account='DU123'
        self.assertEqual(self.request('/api/strategies/'+item['id']+'/archive',{})[2]['status'],'ARCHIVED')
        self.assertEqual(self.request('/api/strategies')[2]['count'],0)


    def test_strategy_routes_validation_history_and_runner_branches(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        self.login()
        status,_,item=self.request('/api/strategies',{'name':'Route fixture','symbol':'TEST'})
        self.assertEqual(status,201)
        sid=item['id']
        self.assertEqual(self.request('/api/strategy-control')[2]['control']['global_halt'],True)
        self.assertEqual(self.request(f'/api/strategies/{sid}/orders')[2]['history'],[])
        self.assertEqual(self.request(f'/api/strategies/{sid}/fills')[2]['history'],[])
        self.assertEqual(self.request(f'/api/strategies/{sid}/audit')[2]['history'],[])
        self.assertEqual(self.request(f'/api/strategies/{sid}/lifecycle')[2]['history'],[])
        self.assertEqual(self.request('/api/strategies/missing/fills')[0],409)
        self.assertEqual(self.request('/api/strategies/missing')[0],404)
        for path,body in (
            ('/api/strategy-control',{'halted':'yes'}),
            ('/api/strategy-control',{'halted':True,'extra':1}),
            (f'/api/strategies/{sid}/capital-events',{'type':'ALLOCATION'}),
            (f'/api/strategies/{sid}/capital-events',{'type':'ALLOCATION','amount':'1','extra':1}),
            (f'/api/strategies/{sid}/archive',{'unexpected':True}),
            (f'/api/strategies/{sid}/lifecycle',{'action':1}),
            (f'/api/strategies/{sid}/lifecycle',{'action':'PAUSE','extra':1}),
            (f'/api/strategies/{sid}/lifecycle',{'action':'PAUSE'}),
            ('/api/strategies',{'name':'Live','symbol':'TEST','trading_mode':'LIVE'}),
            ('/api/strategies',{'name':'Armed','symbol':'TEST','enabled':True}),
        ):
            with self.subTest(path=path,body=body):
                self.assertIn(self.request(path,body)[0],(400,409))
        # Live scope is a separate strategy space; mode mismatch fails closed.
        self.b.account='U123';self.b.paper=False
        live=self.request('/api/strategies')
        self.assertEqual(live[0],200)
        self.assertEqual(live[2]['mode'],'LIVE')
        self.assertEqual(live[2]['strategies'],[])
        self.assertEqual(self.request('/api/strategies',
            {'name':'Paper','symbol':'TEST','trading_mode':'PAPER'})[0],409)
        self.b.account='DU123';self.b.paper=False
        self.assertEqual(self.request('/api/strategies')[0],409)
        del self.b.paper
        store=self.app.strategy_store;self.app.strategy_store=None
        self.assertEqual(self.request('/api/strategies')[0],409)
        self.app.strategy_store=store
        # Position performance needs a runner-backed verified mark.
        store.set_global_halt('DU123',False,'RESUME PAPER STRATEGIES')
        store.transition_strategy('DU123',sid,'ENABLE')
        order=store.begin_order('DU123',sid,'2026-03-02','ENTRY','100','NASDAQ.NMS',2)['order']
        store.record_fill('DU123',order['order_ref'],'exec-1','100','BUY',2,'10','1','USD','1000')
        self.assertEqual(self.request(f'/api/strategies/{sid}/performance')[0],409)
        @contextmanager
        def serialized():
            yield
        calls=[]
        self.app.strategy_runner=SimpleNamespace(
            scope='DU123',mode='PAPER',
            serialized=serialized,
            set_global_halt=lambda halted,confirmation=None:(calls.append(('halt',halted)) or {'global_halt':halted}),
            transition_strategy=lambda strategy_id,action:(calls.append(('transition',action)) or {'id':strategy_id,'status':'PAUSED'}),
        )
        self.b.strategy_contract=lambda symbol,currency:{'conid':'100','symbol':symbol,'currency':currency,'listing_exchange':'NASDAQ.NMS'}
        performance=self.request(f'/api/strategies/{sid}/performance')
        self.assertEqual(performance[0],200)
        self.assertTrue(performance[2]['verified_mark'])
        self.assertEqual(performance[2]['current']['equity'],'1177')
        self.b.strategy_contract=lambda symbol,currency:{'conid':'200','symbol':symbol,'currency':currency,'listing_exchange':'NASDAQ.NMS'}
        self.assertEqual(self.request(f'/api/strategies/{sid}/performance')[0],409)
        export=self.request(f'/api/strategies/{sid}/export.csv')
        self.assertEqual(export[0],200)
        self.assertIn(b'ORDER,2026-03-02,ENTRY,TEST',export[2])
        self.assertIn(b'FILL,',export[2])
        self.assertEqual(len(self.request(f'/api/strategies/{sid}/orders')[2]['history']),1)
        self.assertEqual(len(self.request(f'/api/strategies/{sid}/fills')[2]['history']),1)
        self.assertEqual(self.request('/api/strategy-control',{'halted':True})[2]['control']['global_halt'],True)
        self.assertEqual(self.request(f'/api/strategies/{sid}/lifecycle',{'action':'PAUSE'})[2]['status'],'PAUSED')
        self.assertEqual(calls,[('halt',True),('transition','PAUSE')])
        self.app.strategy_runner=None

    def test_resident_lock_http_proof_and_disconnect(self):
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        prepare=Mock(side_effect=lambda:fixture()[0]);released=threading.Event();release=Mock(side_effect=released.set)
        pool=ResidentPool([Slot("primary",prepare,release)],Path(self.tmp.name)/"resident.json")
        self.app.owner_key=b'x'*32;self.app.tenant_pool=pool;pool.warm()
        _,h,_=self.request('/api/owner/unlock',{'password':PASSWORD})
        device=h['Set-Cookie'].split(';')[0]
        self.cookie=device
        status,h,b=self.request('/api/start',{})
        self.assertEqual(status,200);self.csrf=b['csrf']
        self.assertIs(b['broker_submitted'],False)
        old=h['Set-Cookie'].split(';')[0];self.cookie=device+'; '+old
        self.assertIs(self.request('/api/session')[2]['broker_submitted'],False)
        with pool.access(old.split('=',1)[1]) as lease:
            lease.target.engine.broker.login({});lease.target.engine.broker.snapshot()
        self.assertEqual(self.request('/api/logout',{'unexpected':True})[0],400)
        status,_,b=self.request('/api/logout',{})
        self.assertEqual(status,200);self.assertTrue(b['broker_retained'])
        release.assert_not_called();prepare.assert_called_once()
        self.assertEqual(self.request('/api/session')[0],401)
        self.assertEqual(self.request('/api/start',{},headers={'Cookie':''})[0],403)
        self.assertEqual(self.request('/api/start',{})[2]['code'],'owner_reauth_required')
        self.assertEqual(self.request('/api/start',{'password':'wrong'})[0],401)
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        conn.request('POST','/api/start',json.dumps({'password':PASSWORD}),headers={'Origin':self.origin,'Content-Type':'application/json'})
        response=conn.getresponse();body=json.loads(response.read())
        cookies=[v.split(';')[0] for k,v in response.getheaders() if k.lower()=='set-cookie']
        self.assertEqual(response.status,200);conn.close()
        self.assertIs(body['broker_submitted'],True)
        self.assertEqual(len(cookies),2);self.assertNotIn(old,cookies)
        self.cookie='; '.join(cookies);self.csrf=body['csrf']
        self.assertEqual(self.request('/api/session')[0],200)
        self.assertEqual(self.request('/api/disconnect',{},headers={'X-CSRF-Token':'wrong'})[0],403)
        self.assertEqual(self.request('/api/disconnect',{},headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/disconnect',{})[0],200)
        self.assertEqual(self.request('/api/session')[0],401)
        self.assertFalse(pool.state.exists())
        self.assertTrue(released.wait(5),"Revoked Gateway must be released once its HTTP request drains")
        release.assert_called_once()

    def test_turnstile_saturation_rejects_without_remote_request(self):
        from rad.captcha import Turnstile
        verify=Mock(return_value={"success":True,"hostname":"127.0.0.1","action":"owner_login"})
        captcha=Turnstile("synthetic_sitekey","synthetic_secret",self.origin,verify)
        for _ in range(4):self.assertTrue(captcha.validation_slots.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(Rejected,"busy"):captcha.require("token")
            verify.assert_not_called()
        finally:
            for _ in range(4):captcha.validation_slots.release()
        captcha.require("token")
        verify.assert_called_once_with("token")

    def test_turnstile_owner_gate_and_fail_closed(self):
        from rad.captcha import Turnstile
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        prepare=Mock(side_effect=lambda:fixture()[0])
        self.app.tenant_pool=ResidentPool([Slot("primary",prepare,Mock())],Path(self.tmp.name)/"resident.json")
        self.app.tenant_pool.warm()
        self.app.owner_key=b'x'*32
        verify=Mock(return_value={"success":True,"hostname":"127.0.0.1","action":"owner_login"})
        self.app.captcha=Turnstile("synthetic_sitekey","synthetic_secret",self.origin,verify)
        self.assertEqual(self.request('/health')[2]['captcha_sitekey'],"synthetic_sitekey")
        self.assertFalse(self.request("/health")[2]["device_authorized"])
        cookie=self.app.owner_cookie().split(";",1)[0]
        self.assertTrue(self.request("/health",headers={"Cookie":cookie})[2]["device_authorized"])
        self.assertFalse(self.request("/health",headers={"Cookie":"rad_device=forged"})[2]["device_authorized"])
        self.assertNotIn("synthetic_secret",str(self.request('/health')[2]))
        self.assertIn("https://challenges.cloudflare.com",self.request('/')[1]['Content-Security-Policy'])
        self.assertEqual(self.request('/api/owner/unlock',{'password':PASSWORD})[0],405)
        for invalid in (None,"", "x"*2049):
            self.assertEqual(self.request('/api/owner/unlock',{'password':PASSWORD,'captcha':invalid})[2]['code'],'captcha_required')
        for result in (None,{"success":False},{"success":True,"hostname":"evil.example","action":"owner_login"},{"success":True,"hostname":"127.0.0.1","action":"other"}):
            verify.return_value=result
            self.assertEqual(self.request('/api/owner/unlock',{'password':PASSWORD,'captcha':'token'})[2]['code'],'captcha_required')
        verify.side_effect=OSError()
        self.assertEqual(self.request('/api/owner/unlock',{'password':PASSWORD,'captcha':'token'})[2]['code'],'captcha_required')
        verify.side_effect=None;verify.return_value={"success":True,"hostname":"127.0.0.1","action":"owner_login"}
        self.assertEqual(self.request('/api/owner/unlock',{'password':'wrong','captcha':'token'})[0],401)
        self.assertEqual(self.request('/api/owner/unlock',{'password':PASSWORD,'captcha':'token'})[0],200)
        self.assertEqual(self.request('/api/start',{'password':PASSWORD})[0],405)
        verify.return_value={"success":False}
        self.assertEqual(self.request('/api/start',{'password':PASSWORD,'captcha':'token'})[2]['code'],'captcha_required')
        verify.return_value={"success":True,"hostname":"127.0.0.1","action":"owner_login"}
        self.assertEqual(self.request('/api/start',{'password':PASSWORD,'captcha':'token'})[0],200)
        for key,secret in (("invalid","synthetic_secret"),("synthetic_sitekey",None),("1x00000000000000000000AA","synthetic_secret")):
            with self.assertRaises(Rejected):Turnstile(key,secret,self.origin,verify)
        from unittest.mock import MagicMock
        response=MagicMock();response.__enter__.return_value.read.return_value=b'{"success":true}'
        with patch('rad.captcha.build_opener') as opener:
            opener.return_value.open.return_value=response
            self.assertTrue(self.app.captcha.remote('token')['success'])
            req=opener.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,"https://challenges.cloudflare.com/turnstile/v0/siteverify")
            opener.return_value.open.side_effect=[OSError(),response]
            self.assertTrue(self.app.captcha.remote('token')['success'])
            calls=opener.return_value.open.call_args_list[-2:]
            self.assertEqual(calls[0].args[0].data,calls[1].args[0].data)
            self.assertIn(b'idempotency_key=',calls[0].args[0].data)
        verify.return_value={"success":False,"error-codes":["invalid-input-secret"]}
        failure=self.request('/api/start',{'password':PASSWORD,'captcha':'token'})[2]
        # Existing lease may reject before Siteverify; the dedicated owner route
        # always checks the challenge.
        failure=self.request('/api/owner/unlock',{'password':PASSWORD,'captcha':'token'})[2]
        self.assertEqual(failure['code'],'captcha_required')
        self.assertIn('invalid-input-secret',failure['error'])

    def test_turnstile_http_error_json_is_fail_closed(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from rad.captcha import Turnstile
        from rad.eventlog import recent
        captcha=Turnstile("synthetic_sitekey","synthetic_secret",self.origin)
        def error(code,body):
            return HTTPError("https://challenges.cloudflare.com/turnstile/v0/siteverify",code,"error",{},BytesIO(body))
        with patch('rad.captcha.build_opener') as opener:
            request=opener.return_value.open
            for code in ("invalid-input-secret","invalid-input-response","timeout-or-duplicate"):
                request.reset_mock()
                request.side_effect=error(400,json.dumps({"success":False,"error-codes":[code]}).encode())
                with self.assertRaisesRegex(Rejected,code):captcha.require("private-fixture-token")
                self.assertEqual(request.call_count,1)
            for body in (b"<html>bad request</html>",b'{"success":true,"hostname":"127.0.0.1","action":"owner_login"}',b'[]'):
                request.reset_mock();request.side_effect=error(400,body)
                with self.assertRaisesRegex(Rejected,"invalid_reply"):captcha.require("private-fixture-token")
                self.assertEqual(request.call_count,1)
            for status in (429,503):
                request.reset_mock()
                request.side_effect=[error(status,b'{}'),error(400,b'{"success":false,"error-codes":["invalid-input-secret"]}')]
                with self.assertRaisesRegex(Rejected,"invalid-input-secret"):captcha.require("private-fixture-token")
                self.assertEqual(request.call_count,2)
                self.assertEqual(request.call_args_list[0].args[0].data,request.call_args_list[1].args[0].data)
            request.reset_mock();request.side_effect=[error(503,b'{}'),error(503,b'{}')]
            with self.assertRaisesRegex(Rejected,"network"):captcha.require("private-fixture-token")
            self.assertEqual(request.call_count,2)
        self.assertNotIn("private-fixture-token",str(recent()))
        self.assertNotIn("synthetic_secret",str(recent()))

    def test_owner_captcha_and_http_failure_share_request_id(self):
        from rad.captcha import Turnstile
        from rad.eventlog import recent
        self.app.owner_key=b'x'*32
        self.app.captcha=Turnstile('synthetic_sitekey','synthetic_secret',self.origin,lambda token:{'success':False,'error-codes':['timeout-or-duplicate']})
        status,headers,body=self.request('/api/owner/unlock',{'password':PASSWORD,'captcha':'synthetic-private-token'})
        self.assertEqual(status,409)
        request_id=headers['X-Request-ID']
        self.assertEqual(body['request_id'],request_id)
        events=[e for e in recent() if e.get('request_id')==request_id]
        self.assertTrue(any(e['event']=='captcha_verify' and e.get('code')=='timeout-or-duplicate' for e in events))
        self.assertTrue(any(e['event']=='http_response' and e.get('route')=='owner_unlock' for e in events))
        self.assertNotIn('synthetic-private-token',str(events))
        self.assertNotIn(PASSWORD,str(events))

    def test_stalled_approval_requires_owner_post_and_cannot_be_replayed(self):
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        target,broker,bridge=fixture();fresh,_,next_bridge=fixture()
        bound=target.engine.broker;target.gateway_login=bound
        now=[100];bound.clock=lambda:now[0]
        broker.history_identity.return_value=None
        prepare=Mock(side_effect=[target,fresh])
        pool=ResidentPool([Slot("primary",prepare,Mock())],Path(self.tmp.name)/"resident.json")
        self.app.tenant_pool=pool;self.app.owner_key=b'x'*32;pool.warm()
        _,h,_=self.request('/api/owner/unlock',{'password':PASSWORD})
        device=h['Set-Cookie'].split(';')[0];self.cookie=device
        _,h,data=self.request('/api/start',{})
        self.cookie=device+'; '+h['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        path='/api/gateway-login/reset'
        self.assertTrue(self.request('/api/gateway-login',{})[2]['broker_pending'])
        self.assertEqual(self.request(path,{})[0],409)
        now[0]+=20
        self.assertEqual(self.request('/api/session')[2]['expires_in'],70)
        self.assertEqual(self.request(path,{},headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request(path,{},headers={'Cookie':''})[0],401)
        self.assertEqual(self.request(path,{},headers={'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request(path,{'force':True})[0],405)
        prepare.assert_called_once()
        self.assertTrue(self.request(path,{})[2]['can_submit'])
        self.assertFalse(self.request('/api/session')[2]['broker_pending'])
        self.assertEqual(self.request(path,{})[0],409)
        self.assertEqual(prepare.call_count,2)
        bridge.login.assert_called_once();next_bridge.login.assert_not_called()

    def test_enable_live_api_requires_trusted_owner_and_explicit_confirmation(self):
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        target,broker,bridge=fixture();bound=target.engine.broker
        target.gateway_login=bound;target.manual_factory=Mock()
        pool=ResidentPool([Slot("primary",lambda:target,Mock())],Path(self.tmp.name)/"resident.json")
        self.app.tenant_pool=pool;self.app.owner_key=b'x'*32;pool.warm()
        path='/api/manual-order/enable';body={"confirmation":"ENABLE LIVE MANUAL API"}
        self.assertEqual(self.request(path,body)[0],401)
        _,h,_=self.request('/api/owner/unlock',{'password':PASSWORD})
        device=h['Set-Cookie'].split(';')[0];self.cookie=device
        _,h,data=self.request('/api/start',{})
        session=h['Set-Cookie'].split(';')[0];self.cookie=device+'; '+session;self.csrf=data['csrf']
        self.assertEqual(self.request(path,body,headers={'Cookie':session})[0],403)
        self.assertEqual(self.request(path,body,headers={'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request(path,body,headers={'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request(path,{})[0],400)
        self.assertEqual(self.request(path,body)[0],409)
        broker.configure_live_manual_api.assert_not_called()
        bound.account=broker.account="U123";bound.submitted=bound.verified_session=True
        broker.manual_enabled=True;broker.manual_api_state.return_value="read_only"
        def enable(*args):
            broker.manual_api_state.return_value="enabled";return True
        broker.configure_live_manual_api.side_effect=enable
        self.assertEqual(self.request(path,body)[2],{"manual_api_state":"enabled"})
        self.assertEqual(self.request(path,body)[2],{"manual_api_state":"enabled"})
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called()

    def test_default_live_api_owner_login_http_entrypoint(self):
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        target,broker,bridge=fixture();bound=target.engine.broker
        target.gateway_login=bound;target.manual_factory=Mock()
        pool=ResidentPool([Slot("primary",lambda:target,Mock())],Path(self.tmp.name)/"resident.json")
        self.app.tenant_pool=pool;self.app.owner_key=b'x'*32;pool.warm()
        path='/api/manual-order/enable';body={"default":True,"confirmation":"ENABLE LIVE MANUAL API"}
        _,h,_=self.request('/api/owner/unlock',{'password':PASSWORD})
        device=h['Set-Cookie'].split(';')[0];self.cookie=device
        _,h,data=self.request('/api/start',{})
        self.cookie=device+'; '+h['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        broker.account="U123";broker.authenticate.return_value="U123";broker.manual_enabled=True
        broker.manual_api_state.return_value="read_only"
        def enable(*args):broker.manual_api_state.return_value="enabled";return True
        broker.configure_live_manual_api.side_effect=enable
        self.assertEqual(self.request(path,body)[0],409)
        self.assertEqual(self.request('/api/gateway-login',{"paper":False})[0],202)
        self.assertTrue(self.request('/api/gateway-login/ready')[2]["default_live_permission_pending"])
        broker.configure_live_manual_api.assert_not_called()
        self.assertEqual(self.request(path,body,headers={'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request(path,body)[2],{"manual_api_state":"enabled"})
        self.assertEqual(self.request(path,body)[0],409)
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called()
        broker.manual_cancel.assert_not_called()

    def test_owner_default_live_recovery_after_lost_grant_http(self):
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        from types import SimpleNamespace
        fixture_target,broker,bridge=fixture();bound=fixture_target.engine.broker
        target=App(SimpleNamespace(broker=bound,lock=threading.RLock()),"unused",self.origin,
                   gateway_login=bound,manual_factory=Mock())
        pool=ResidentPool([Slot("primary",lambda:target,Mock())],Path(self.tmp.name)/"resident.json")
        self.app.tenant_pool=pool;self.app.owner_key=b'x'*32;pool.warm()
        path='/api/manual-order/enable';body={"default":True,"confirmation":"ENABLE LIVE MANUAL API"}
        _,h,_=self.request('/api/owner/unlock',{'password':PASSWORD})
        device=h['Set-Cookie'].split(';')[0];self.cookie=device
        _,h,data=self.request('/api/start',{})
        session=h['Set-Cookie'].split(';')[0];self.cookie=device+'; '+session;self.csrf=data['csrf']
        bound.account=broker.account="U123";bound.submitted=bound.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="read_only"
        self.assertIsNone(bound.default_live_account)
        self.assertFalse(bound.default_live_permission_pending())
        # An authenticated dashboard without the trusted device can only read;
        # no settings are changed until a valid owner POST.
        self.assertNotIn("default_live_recovery_pending",self.request('/api/dashboard',headers={'Cookie':session})[2])
        self.assertEqual(self.request(path,body,headers={'Cookie':session})[0],403)
        self.assertTrue(self.request('/api/dashboard')[2]['default_live_recovery_pending'])
        self.assertEqual(self.request(path,body,headers={'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request(path,body,headers={'Origin':'https://evil.example'})[0],403)
        broker.configure_live_manual_api.assert_not_called()
        def enable(*args):
            broker.manual_api_state.return_value="enabled"
            broker.manual_api_generation.return_value=2
            return True
        broker.configure_live_manual_api.side_effect=enable
        self.assertEqual(self.request(path,body)[2],{"manual_api_state":"enabled"})
        self.assertEqual(self.request('/api/dashboard')[2]['manual_api_state'],"enabled")
        self.assertEqual(self.request(path,body)[2],{"manual_api_state":"enabled"})
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_resident_fast_identity_http_gate(self):
        from rad.tenant import ResidentPool,Slot
        from test_tenant import fixture
        target,broker,bridge=fixture()
        pool=ResidentPool([Slot("primary",lambda:target,Mock())],Path(self.tmp.name)/"resident.json")
        self.app.tenant_pool=pool;self.app.owner_key=b'x'*32;pool.warm()
        self.assertEqual(self.request('/api/gateway-login/ready')[0],401)
        _,h,_=self.request('/api/owner/unlock',{'password':PASSWORD})
        device=h['Set-Cookie'].split(';')[0];self.cookie=device
        status,h,body=self.request('/api/start',{})
        self.assertEqual(status,200);self.cookie=device+'; '+h['Set-Cookie'].split(';')[0]
        self.csrf=body['csrf']
        self.assertEqual(self.request('/api/gateway-login/ready')[2]['code'],'broker_login_required')
        target.engine.broker.login({})
        broker.authenticate.return_value='U123'
        entered=threading.Event();release=threading.Event();done=threading.Event();results=[]
        persist=pool.persist
        def delayed(key,lease):
            if lease.target.engine.broker.account and not pool.state.exists():
                entered.set()
                if not release.wait(5):raise RuntimeError("test persistence barrier timeout")
            return persist(key,lease)
        def read():
            try:results.append(self.request('/api/gateway-login/ready'))
            finally:done.set()
        with patch.object(pool,'persist',side_effect=delayed):
            threading.Thread(target=read,daemon=True).start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(done.wait(.15), "HTTP login ACK must wait for durable resident state")
            finally:release.set()
            self.assertTrue(done.wait(5))
        self.assertEqual(results[0][2],{'identity_verified':True})
        self.assertTrue(pool.state.exists())
        broker.snapshot.assert_not_called()
        self.assertEqual(self.request('/api/gateway-login/ready',headers={'Cookie':''})[0],401)

