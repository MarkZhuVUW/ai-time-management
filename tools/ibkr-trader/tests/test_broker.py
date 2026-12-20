import copy
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import ssl
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from rad.broker import Broker, Transport, NoRedirect
from rad.risk import Rejected
from fakes import CONTRACTS, ORDER


class Protocol:
    def __init__(self):
        self.calls=[]
        self.data={
            '/iserver/auth/status': {'authenticated':True,'connected':True,'competing':False},
            '/iserver/accounts': {'accounts':['DU123'],'selectedAccount':'DU123'},
            '/portfolio/accounts': [{'id':'DU123','currency':'NZD'}],
            '/portfolio/DU123/ledger': {
                'BASE':{'acctcode':'DU123','timestamp':100,'netliquidationvalue':4000},
                'NZD':{'acctcode':'DU123','timestamp':100,'currency':'NZD','settledcash':1000,'cashbalance':1000,'exchangerate':1},
                'USD':{'acctcode':'DU123','timestamp':100,'currency':'USD','settledcash':500,'cashbalance':500,'exchangerate':2}},
            '/portfolio/DU123/positions/0': [{'acctId':'DU123','conid':100,'currency':'USD','position':10,'mktValue':1000,'contractDesc':'TEST'}],
            '/iserver/account/orders': {'snapshot':True,'orders':[]},
            '/iserver/marketdata/snapshot?conids=100&fields=31%2C84%2C86%2C6509': [{'conid':100,'_updated':100000,'84':'99','86':'101','6509':'RpB'}],
            '/iserver/contract/100/info': {'con_id':100,'instrument_type':'STK','symbol':'TEST','currency':'USD','valid_exchanges':'SMART,NASDAQ'},
            '/iserver/secdef/search?symbol=TEST': [{'conid':100}],
            '/iserver/secdef/info?conid=100&sectype=STK': [
                {'conid':100,'ticker':'TEST','secType':'STK','listingExchange':'NASDAQ.NMS','currency':'USD'}],
            '/iserver/account/DU123/orders/whatif': {'amount':{'commission':'1 USD'}},
            '/iserver/account/DU123/orders':[{'order_id':'123','order_status':'Submitted'}],
            '/iserver/account/DU123/order/123':{'msg':'Request was submitted'},
            '/iserver/reply/warning': [{'order_id':'123','order_status':'Submitted'}]}

    def __call__(self, method, path, body=None):
        self.calls.append((method,path,body))
        return copy.deepcopy(self.data[path])


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.p=Protocol();self.b=Broker(self.p,'DU123',copy.deepcopy(CONTRACTS),clock=lambda:100)

    def test_protocol_snapshot_and_real_write_endpoints(self):
        s=self.b.snapshot();self.assertEqual(s['cash']['USD']['fx_nzd'],'2');self.assertEqual(s['leverage'],'0.5')
        self.assertEqual(s['holdings'][0]['value_nzd'],'2000')
        self.assertTrue(self.b.paper);self.assertFalse(Broker(self.p,'U123',CONTRACTS).paper)
        self.assertEqual(self.b.quote('100')['bid'],'99');self.assertEqual(str(self.b.whatif(ORDER)),'1')
        self.assertEqual(self.b.submit(ORDER,'rad-unique')[0]['order_id'],'123')
        ticket=self.p.calls[-1][2]['orders'][0]
        self.assertEqual(ticket['cOID'],'rad-unique');self.assertEqual(ticket['orderType'],'LMT');self.assertFalse(ticket['outsideRTH'])
        self.b.cancel('123');self.assertEqual(self.p.calls[-1][0],'DELETE')
        self.b.reply('warning',False);self.assertEqual(self.p.calls[-1][2],{'confirmed':False})
        with self.assertRaises(Rejected):Broker(self.p,'DU../../',CONTRACTS)

    def test_ready_requires_auth_account_and_base(self):
        variants=[('/iserver/auth/status',{'authenticated':False}),('/iserver/auth/status',{'authenticated':True,'connected':True,'competing':True}),
                  ('/iserver/accounts',{'accounts':['DU123'],'selectedAccount':'U999'}),('/portfolio/accounts',[{'id':'DU123','currency':'USD'}])]
        for path,data in variants:
            with self.subTest(path=path),self.assertRaises(Rejected):
                p=Protocol();p.data[path]=data;Broker(p,'DU123',CONTRACTS,clock=lambda:100).ready()

    def test_cash_rejects_stale_conflicting_currency_and_base(self):
        for change in [lambda l:l['USD'].update(acctcode='U999'),lambda l:l['USD'].update(timestamp=80),
                       lambda l:l['USD'].update(currency='EUR'),lambda l:l['NZD'].update(exchangerate=2),
                       lambda l:l.pop('NZD'),lambda l:l.pop('BASE')]:
            p=Protocol();change(p.data['/portfolio/DU123/ledger'])
            with self.assertRaises(Rejected):Broker(p,'DU123',CONTRACTS,clock=lambda:100).snapshot()

    def test_positions_pages_missing_or_conflicting_and_leverage(self):
        path='/portfolio/DU123/positions/0'
        for data in [{},[{'acctId':'U999','conid':100}],self.p.data[path]*2]:
            p=Protocol();p.data[path]=data
            with self.assertRaises(Rejected):Broker(p,'DU123',CONTRACTS,clock=lambda:100).snapshot()
        self.p.data[path][0]['currency']='EUR'
        self.assertIsNone(self.b.snapshot()['leverage'])
        self.p.data[path][0]['currency']='USD';self.p.data['/portfolio/DU123/ledger']['BASE']['netliquidationvalue']=0
        self.assertIsNone(self.b.snapshot()['leverage'])
        rows=[{'acctId':'DU123','conid':x,'currency':'USD','position':1,'mktValue':1} for x in range(100)]
        self.p.data[path]=rows;self.p.data['/portfolio/DU123/positions/1']=[]
        self.assertEqual(len(self.b.snapshot()['holdings']),100)
        def huge(method,path,body=None):
            if '/positions/' in path:
                page=int(path.rsplit('/',1)[1]);return [{**r,'conid':page*100+i} for i,r in enumerate(rows)]
            return self.p(method,path,body)
        with self.assertRaises(Rejected):Broker(huge,'DU123',CONTRACTS,clock=lambda:100).snapshot()

    def test_order_window_validation_partial_and_terminal(self):
        path='/iserver/account/orders'
        row={'acct':'DU123','orderId':123,'status':'Submitted','ticker':'TEST','remainingQuantity':1,'filledQuantity':1,'order_ref':'rad-ref'}
        self.p.data[path]={'snapshot':True,'orders':[row]};self.assertTrue(self.b.orders()[0]['active'])
        row['status']='Filled';self.assertFalse(self.b.orders()[0]['active'])
        for value in [[],{}, {'snapshot':False,'orders':[]},{'snapshot':True,'orders':[row,row]},
                      {'snapshot':True,'orders':[{**row,'acct':'U999'}]},
                      {'snapshot':True,'orders':[{**row,'orderId':'bad'}]},
                      {'snapshot':True,'orders':[{**row,'status':''}]}]:
            self.p.data[path]=value
            with self.assertRaises(Rejected):self.b.orders()

    def test_quotes_and_fee_failure(self):
        path='/iserver/marketdata/snapshot?conids=100&fields=31%2C84%2C86%2C6509'
        row=self.p.data[path][0]
        with self.assertRaises(Rejected):self.b.quote('404')
        self.p.data['/iserver/contract/100/info']['currency']='NZD'
        with self.assertRaises(Rejected):self.b.quote('100')
        self.p.data['/iserver/contract/100/info']['currency']='USD'
        for value in [[],[None],[{**row,'6509':'D'}],[{**row,'_updated':80000}],[{**row,'84':'C100'}]]:
            self.p.data[path]=value
            with self.assertRaises(Rejected):self.b.quote('100')
        path='/iserver/account/DU123/orders/whatif'
        for data in [{'error':'denied'},{'warn':'blind trade'},{'amount':{'commission':'1 ... 2 USD'}},{'amount':{'commission':'1 NZD'}}]:
            self.p.data[path]=data
            with self.assertRaises(Rejected):self.b.whatif(ORDER)

    def test_search_verifies_broker_contracts(self):
        search='/iserver/secdef/search?symbol=TEST'
        self.p.data[search]=[{'conid':100}]
        self.b.contracts={}
        self.assertEqual(self.b.search('TEST')[0]['exchange'],'SMART')
        self.assertEqual(self.b.contracts['100']['currency'],'USD')
        with self.assertRaises(Rejected):self.b.search('TEST/../')
        self.b.contracts['100']['currency']='NZD'
        with self.assertRaises(Rejected):self.b.search('TEST')
        self.b.contracts={}
        for info in [{'con_id':100,'instrument_type':'OPT'}, {'con_id':100,'instrument_type':'STK','symbol':'TEST','currency':'USD','valid_exchanges':''}]:
            self.p.data['/iserver/contract/100/info']=info
            self.assertEqual(self.b.search('TEST'),[])
        self.p.data[search]=[{'conid':'bad'}]
        self.assertEqual(self.b.search('TEST'),[])

    def test_strategy_tickets_are_paper_only_moc_entries_or_moo_exits(self):
        order_ref = "rad-strat-" + "a" * 40
        enabled = Broker(self.p, "DU123", copy.deepcopy(CONTRACTS), clock=lambda:100,
                         strategy_execution_enabled=True)
        entry = {
            "order_ref": order_ref, "conid": "100", "symbol": "TEST", "currency": "USD",
            "listing_exchange": "NASDAQ.NMS",
            "side": "BUY", "order_type": "MOC", "tif": "DAY", "quantity": 2,
        }
        response = enabled.submit_strategy_order(entry)
        self.assertEqual(response[0]["order_id"], "123")
        ticket = self.p.calls[-1][2]["orders"][0]
        self.assertEqual(
            (ticket["acctId"], ticket["orderType"], ticket["side"], ticket["tif"], ticket["cOID"]),
            ("DU123", "MOC", "BUY", "DAY", order_ref),
        )
        self.assertEqual(ticket["quantity"], 2)
        self.assertNotIn("price", ticket)
        self.assertEqual(ticket["listingExchange"], "NASDAQ.NMS")

        exit_order = {**entry, "side": "SELL", "order_type": "MKT", "tif": "OPG"}
        self.assertEqual(enabled.strategy_ticket(exit_order)["orderType"], "MKT")
        for invalid in (
            {**entry, "order_type": "LMT"},
            {**entry, "side": "SELL"},
            {**entry, "tif": "GTC"},
            {**entry, "quantity": 0},
            {**entry, "conid": "404"},
            {**entry, "order_ref": "rad-manual"},
            {**entry, "symbol": "OTHER"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(Rejected):
                enabled.strategy_ticket(invalid)
        with self.assertRaises(Rejected):
            self.b.submit_strategy_order(entry)
        with self.assertRaises(Rejected):
            Broker(self.p, "U123", CONTRACTS, strategy_execution_enabled=True)

    def test_strategy_contract_requires_unique_nasdaq_nms_listing(self):
        enabled = Broker(self.p, "DU123", {}, clock=lambda:100,
                         strategy_execution_enabled=True)
        contract = enabled.strategy_contract("TEST", "USD")
        self.assertEqual(
            (contract["conid"], contract["listing_exchange"], contract["currency"]),
            ("100", "NASDAQ.NMS", "USD"),
        )
        self.p.data["/iserver/secdef/info?conid=100&sectype=STK"] = [
            {'conid':100,'ticker':'TEST','secType':'STK','listingExchange':'NYSE','currency':'USD'}]
        with self.assertRaises(Rejected):
            enabled.strategy_contract("TEST", "USD")

    def test_strategy_trade_history_requires_account_owned_verified_fills(self):
        order_ref = "rad-strat-" + "b" * 40
        path = "/iserver/account/trades?days=7"
        row = {
            "execution_id": "0000e0d5.6576fd38.01.01",
            "order_ref": order_ref,
            "account": "DU123",
            "accountCode": "DU123",
            "conid": 100,
            "symbol": "TEST",
            "sec_type": "STK",
            "side": "B",
            "size": 2,
            "price": "100.25",
            "commission": "1.01",
            "trade_time_r": 90_000,
        }
        self.p.data[path] = [row]
        enabled = Broker(self.p, "DU123", copy.deepcopy(CONTRACTS), clock=lambda:100,
                         strategy_execution_enabled=True)
        self.assertEqual(enabled.strategy_trades(), [{
            "execution_id": row["execution_id"], "order_ref": order_ref, "conid": "100",
            "side": "BUY", "quantity": 2, "price": "100.25", "commission": "1.01",
            "currency": "USD", "executed_at": "90",
        }])
        for invalid in (
            {**row, "account": "DU999"},
            {**row, "accountCode": "DU999"},
            {**row, "conid": 404},
            {**row, "side": "X"},
            {**row, "commission": "-1"},
            {**row, "trade_time_r": 200_000},
        ):
            self.p.data[path] = [invalid]
            with self.subTest(invalid=invalid), self.assertRaises(Rejected):
                enabled.strategy_trades()
        self.p.data[path] = [{"order_ref": "rad-manual", "account": "DU123", "accountCode": "DU123"}]
        self.assertEqual(enabled.strategy_trades(), [])
        with self.assertRaises(Rejected):
            self.b.strategy_trades()


class TransportTests(unittest.TestCase):
    def test_allowlist(self):
        for base in ['http://localhost:5000','https://evil.example','https://u:p@localhost','https://localhost?a=b','https://localhost#x']:
            with self.assertRaises(Rejected):Transport(base)
        self.assertIsNone(NoRedirect().redirect_request(None,None,302,'',{},'https://evil.example'))

    def test_tls_verification_cookie_and_no_redirect(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert=Path(tmp)/'cert.pem';key=Path(tmp)/'key.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),'-days','1',
                            '-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost'],capture_output=True,check=True)
            class Handler(BaseHTTPRequestHandler):
                def log_message(self,*args):pass
                def do_GET(self):
                    if self.path=='/redirect':self.send_response(302);self.send_header('Location','https://example.org');self.end_headers();return
                    self.send_response(200);self.send_header('Set-Cookie','broker=test');self.end_headers()
                    if self.path=='/bad':self.wfile.write(b'bad');return
                    if self.path=='/scalar':self.wfile.write(b'null');return
                    if self.path=='/large':self.wfile.write(b' '*2_000_001);return
                    self.wfile.write(json.dumps({'cookie':self.headers.get('Cookie'),'authorization':self.headers.get('Authorization')}).encode())
            server=ThreadingHTTPServer(('127.0.0.1',0),Handler);ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cert,key)
            server.socket=ctx.wrap_socket(server.socket,server_side=True);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                url=f'https://localhost:{server.server_port}'
                with self.assertRaises(Rejected):Transport(url)('GET','/')
                client=Transport(url,ca=str(cert));client('GET','/');self.assertEqual(client('GET','/')['cookie'],'broker=test')
                for path in ['/redirect','/bad','/large','/scalar']:
                    with self.assertRaises(Rejected):client('GET',path)
                token=Path(tmp)/'token';token.write_text('test-token')
                self.assertEqual(Transport(url,ca=str(cert),bearer_file=str(token))('GET','/')['authorization'],'Bearer test-token')
                for bad in ['','abc\nxyz']:
                    token.write_text(bad)
                    with self.assertRaises(Rejected):Transport(url,ca=str(cert),bearer_file=str(token))('GET','/')
            finally:server.shutdown();server.server_close();thread.join()
