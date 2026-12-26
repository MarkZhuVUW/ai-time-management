import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from rad.server import App
from rad.manual_trade import ManualTrade, ManualJournal
from test_manual_trade import raw
import test_server


class ManualHTTPTests(unittest.TestCase):
    """Exercise actual authenticated HTTP routes using a synthetic broker."""
    def setUp(self):
        test_server.HTTPTests.setUp(self)
        self.app.strategy_store=None
        self.b.history_identity=lambda: self.b.account
        self.b.manual_contract=Mock(return_value={"symbol":"TEST","currency":"USD","conid":"100","primary":"NASDAQ"})
        self.b.manual_whatif=Mock(return_value={"commission":"1","maximum":"2","currency":"USD","margin_impact":"10"})
        self.b.manual_snapshot=lambda:{**self.b.snapshot(),"gross_nzd":"2000","cash_account":False}
        self.b.manual_quote=lambda info:self.b.quote(info["conid"])
        self.b.manual_submit=Mock(return_value={"order_id":"101","status":"Submitted"})
        self.app.manual_factory=lambda broker,account:ManualTrade(broker,ManualJournal(Path(self.tmp.name)/"manual-test.json"))
    stop=test_server.HTTPTests.stop
    request=test_server.HTTPTests.request
    login=test_server.HTTPTests.login

    def test_edit_and_separate_cancellation_preserve_auth_and_csrf(self):
        self.b.manual_amend=Mock()
        self.b.manual_cancel=Mock()
        requests=[
            ("/api/manual-order/amend-preview",{"order_id":"101","type":"MKT","price":None,"session":"REGULAR","tif":"GTC","quantity":"1"}),
            ("/api/manual-order/amend",{"token":"a"*32,"confirmation":"AMEND PAPER ORDER"}),
            ("/api/manual-order/cancel",{"order_id":"101","confirmation":"CANCEL PAPER ORDER","replacement_token":"b"*32})]
        for path,data in requests:self.assertEqual(self.request(path,data)[0],401)
        self.login()
        for path,data in requests:
            self.assertEqual(self.request(path,data,headers={"X-CSRF-Token":"bad"})[0],403)
        for path,data in requests[1:]:self.assertEqual(self.request(path,data)[0],409)
        self.b.manual_submit.assert_not_called()
        self.b.manual_amend.assert_not_called()
        self.b.manual_cancel.assert_not_called()

    def test_manual_routes(self):
        self.assertEqual(self.request('/api/manual-order/preview',raw())[0],401)
        self.login()
        self.assertEqual(self.request('/api/manual-order/preview',raw(),headers={'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request('/api/manual-order/submit',{'token':'x','confirmation':'SUBMIT PAPER ORDER'})[0],409)
        status,_,result=self.request('/api/manual-order/preview',raw())
        self.assertEqual(status,200)
        self.assertTrue(result['allowed'])
        self.b.manual_submit.assert_not_called()
        self.assertEqual(self.request('/api/manual-order/submit',{'token':result['token'],'confirmation':'SUBMIT LIVE ORDER'})[0],409)
        result=self.request('/api/manual-order/preview',raw())[2]
        status,_,submitted=self.request('/api/manual-order/submit',{'token':result['token'],'confirmation':'SUBMIT PAPER ORDER'})
        self.assertEqual(status,200);self.assertEqual(submitted['status'],'Submitted')
        self.b.manual_submit.assert_called_once()
        self.assertEqual(self.request('/api/strategies')[0],409)

    def test_order_display_fields_are_sanitized_and_current(self):
        self.login()
        self.b.rows=[{"id":"101","ref":"rad-manual-"+"a"*32,"account":"PRIVATE",
                      "symbol":"TEST","side":"BUY","quantity":"1","filled":"0",
                      "filled_verified":True,"status":"Submitted","active":True,
                      "observed":True,"session":"ALL_DAY","tif":"DAY","type":"LMT",
                      "currency":"USD","price":"20","conid":"100","submitted_at":1234567890}]
        status,_,data=self.request('/api/manual-order/orders')
        self.assertEqual(status,200)
        row=data["orders"][0]
        self.assertEqual((row["session"],row["tif"]),("ALL_DAY","DAY"))
        self.assertIn(row["session_eligibility"],{"open","closed"})
        self.assertIn(row["market_session"],{"Regular","Pre-market","After-hours","Overnight","Early","Closed"})
        self.assertNotIn("ref",row);self.assertNotIn("account",row)
        self.assertNotIn("conid",row)
        self.assertEqual(row["submitted_at"],1234567890)
        self.assertEqual(row["submitted_time_source"],"broker")
        self.b.rows[0]["observed"]=False
        row=self.request('/api/manual-order/orders')[2]["orders"][0]
        self.assertEqual(row["session_eligibility"],"unknown")
        self.assertFalse(row["cancellable"])
        self.b.manual_submit.assert_not_called()

    def test_replacement_receipt_is_account_scoped_and_redacted(self):
        self.login()
        self.b.manual_submit.return_value={"order_id":"101","status":"Submitted","perm_id":"456"}
        preview=self.request('/api/manual-order/preview',raw(quantity="1"))[2]
        status,_,_=self.request('/api/manual-order/submit',{'token':preview['token'],'confirmation':'SUBMIT PAPER ORDER'})
        self.assertEqual(status,200)
        original={"id":"101","ref":"rad-manual-"+preview["token"],"perm_id":"456","account":"PRIVATE",
                  "symbol":"TEST","side":"BUY","quantity":"1","filled":"0","filled_verified":True,
                  "status":"Submitted","active":True,"observed":True,"modifiable":True,
                  "session":"ALL_DAY","tif":"DAY","type":"LMT","currency":"USD","price":"20","conid":"100"}
        self.b.rows=[original]
        working=self.request('/api/manual-order/orders')[2]["orders"][0]
        self.assertTrue(working["replaceable"]);self.assertIsNone(working.get("replacement_status"))
        self.b.manual_cancel=Mock(return_value={"status":"Cancel requested"})
        self.assertEqual(self.request('/api/manual-order/cancel',{'order_id':'101','confirmation':'CANCEL PAPER ORDER'})[0],200)
        self.assertIsNone(self.request('/api/manual-order/orders')[2]["orders"][0].get("replacement_status"))
        original.update(active=False,status="Cancelled")
        completed=self.request('/api/manual-order/orders')[2]["orders"][0]
        self.assertEqual((completed["replacement_for"],completed["replacement_status"]),("101","ready"))
        for key in ("ref","account","perm_id","conid"):self.assertNotIn(key,completed)
        self.b.manual_submit.assert_called_once();self.b.manual_cancel.assert_called_once()
