import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo
from rad.tws import broker_order_session, order_session_window, ORDER_LISTING_CACHE_TTL


class OrderTicketDisplayTests(unittest.TestCase):
    def test_broker_routes_no_guessing(self):
        contract=SimpleNamespace(secType="STK",currency="USD",primaryExchange="NASDAQ",exchange="SMART")
        order=SimpleNamespace(outsideRth=False)
        self.assertEqual(broker_order_session(contract,order),"REGULAR")
        order.outsideRth=True
        self.assertEqual(broker_order_session(contract,order),"EXTENDED")
        order.includeEarly=True
        self.assertEqual(broker_order_session(contract,order),"ALL_DAY")
        order.includeEarly=False
        order.includeOvernight=True
        self.assertEqual(broker_order_session(contract,order),"ALL_DAY")
        contract.exchange="OVERNIGHT"
        self.assertIsNone(broker_order_session(contract,order))
        contract.exchange="SMART";order.outsideRth=False
        self.assertIsNone(broker_order_session(contract,order))
        order.includeOvernight=False;order.outsideRth=None
        self.assertIsNone(broker_order_session(contract,order))
        order.outsideRth=True;contract.secType="OPT"
        self.assertIsNone(broker_order_session(contract,order))
        contract.secType="STK";contract.currency="CAD"
        self.assertIsNone(broker_order_session(contract,order))
        contract.currency="USD";contract.primaryExchange="UNKNOWN"
        self.assertIsNone(broker_order_session(contract,order))
        order.orderRef="rad-manual-"+"a"*32
        self.assertEqual(broker_order_session(contract,order),"EXTENDED")

    def test_session_matrix_and_holiday(self):
        ny=ZoneInfo("America/New_York")
        def stamp(day,hour,minute=0):return datetime(2026,12,day,hour,minute,tzinfo=ny).timestamp()
        row={"observed":True,"active":True,"status":"Submitted"}
        for time,expected in [
            (stamp(22,10),("open","open","open")),
            (stamp(22,7),("closed","open","open")),
            (stamp(22,18),("closed","open","open")),
            (stamp(22,22),("closed","closed","open")),
            (stamp(25,10),("closed","closed","closed")),
            (stamp(24,14),("closed","open","open")),
        ]:
            for session,eligibility in zip(("REGULAR","EXTENDED","ALL_DAY"),expected):
                self.assertEqual(order_session_window({**row,"session":session},time)["session_eligibility"],eligibility)
        self.assertEqual(order_session_window({**row,"session":"REGULAR","observed":False},stamp(22,10))["session_eligibility"],"unknown")
        self.assertEqual(order_session_window({**row,"session":"REGULAR","active":False},stamp(22,10))["session_eligibility"],"ended")
        self.assertEqual(order_session_window({**row,"session":"REGULAR","status":"Rejected"},stamp(22,10))["session_eligibility"],"ended")
        self.assertEqual(order_session_window(row,stamp(22,10))["session_eligibility"],"unknown")


class ExternalOrderListingTests(unittest.TestCase):
    def setUp(self):
        from test_tws_strategy import make_reader
        self.reader,self.session,self.client=make_reader("U123",manual_enabled=True)
        self.now=[1000]
        self.reader.clock=self.session.clock=lambda:self.now[0]
        self.orders=[]
        self.details=[]
        self.requests=[]

    def external(self, ident, conid, symbol, *, outside=True, early=False, route="SMART", primary="", currency="USD", kind="STK", status="Submitted"):
        contract=SimpleNamespace(conId=conid,symbol=symbol,localSymbol=symbol,
            secType=kind,currency=currency,exchange=route,primaryExchange=primary)
        order=SimpleNamespace(orderId=ident,permId=ident+10000,orderRef="",action="BUY",
            totalQuantity=1,account="U123",orderType="LMT",lmtPrice=20,tif="GTC",
            outsideRth=outside,includeOvernight=early)
        self.orders.append((ident,contract,order,SimpleNamespace(status=status)))

    def read_orders(self, enrich=True):
        def opened():
            for row in self.orders:self.session.openOrder(*row)
            self.session.openOrderEnd()
        def completed(*_):self.session.completedOrdersEnd()
        def lookup(req_id,requested):
            self.requests.append(requested)
            for row in self.details:self.session.contractDetails(req_id,SimpleNamespace(contract=row))
            self.session.contractDetailsEnd(req_id)
        with patch.object(self.client,"reqAllOpenOrders",side_effect=opened),patch.object(self.client,"reqCompletedOrders",side_effect=completed),patch.object(self.client,"reqContractDetails",side_effect=lookup),patch.object(self.client,"reqMktData",side_effect=AssertionError("No paid quote allowed")):
            if enrich:
                return self.reader.manual_orders_snapshot()["orders"]
            return self.reader.orders(force=True)

    @staticmethod
    def metadata(conid,symbol,primary="NYSE",currency="USD",kind="STK"):
        return SimpleNamespace(conId=conid,symbol=symbol,localSymbol=symbol,secType=kind,
                                currency=currency,primaryExchange=primary,exchange="SMART")

    def test_external_smart_gtc_requires_exact_verified_listing_and_keeps_original_flags(self):
        self.external(501,123,"WPM",outside=True)
        self.external(502,123,"WPM",outside=False)
        self.external(503,123,"WPM",outside=True,early=True)
        self.details=[self.metadata(123,"WPM")]
        rows=self.read_orders()
        self.assertEqual({r["id"]:r["session"] for r in rows},
                         {"501":"EXTENDED","502":"REGULAR","503":"ALL_DAY"})
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.requests[0].conId,123)
        self.assertEqual(self.requests[0].symbol,"WPM")
        self.assertEqual(self.requests[0].currency,"USD")
        self.assertEqual(self.requests[0].exchange,"SMART")
        self.assertTrue(all(r["tif"]=="GTC" for r in rows))
        self.assertTrue(all("_session_order" not in r and "_session_contract" not in r for r in rows))
        self.assertEqual(self.read_orders()[0]["session"],"EXTENDED")
        self.assertEqual(len(self.requests),1) # cache only exact identity
        self.assertEqual(self.client.placed,[])
        self.assertEqual(self.client.cancelled,[])

    def test_external_missing_route_never_invents_smart_for_overnight(self):
        self.external(501,123,"GOOG",outside=True,early=True,route="")
        self.external(502,123,"GOOG",outside=True,early=True,route="ARCA")
        self.external(503,123,"GOOG",outside=False,early=True)
        self.external(504,123,"GOOG",outside=True,early=False,route="")
        self.external(505,123,"GOOG",outside=None)
        self.details=[self.metadata(123,"GOOG",primary="NASDAQ")]
        rows={r["id"]:r["session"] for r in self.read_orders()}
        self.assertEqual(rows,{"501":None,"502":None,"503":None,"504":"EXTENDED","505":None})
        self.assertEqual(len(self.requests),1)

    def test_foreign_conflicting_or_unknown_details_and_expired_cache_do_not_guess(self):
        self.external(501,123,"GOOG")
        self.details=[self.metadata(123,"GOOG",primary="NASDAQ")]
        self.assertEqual(self.read_orders()[0]["session"],"EXTENDED")
        self.now[0]+=ORDER_LISTING_CACHE_TTL+1
        self.details=[self.metadata(123,"GOOG",primary="TSE")]
        self.assertIsNone(self.read_orders()[0]["session"])
        self.assertEqual(len(self.requests),2)
        self.now[0]+=31
        self.details=[self.metadata(999,"GOOG",primary="NASDAQ")]
        self.assertIsNone(self.read_orders()[0]["session"])
        self.now[0]+=31
        self.details=[self.metadata(123,"GOOG","NASDAQ"),self.metadata(123,"GOOG","NYSE")]
        self.assertIsNone(self.read_orders()[0]["session"])
        self.assertEqual(self.client.placed,[])

    def test_no_enrichment_for_stale_terminal_wrong_security_or_core_risk_orders(self):
        self.external(501,123,"GOOG")
        self.details=[self.metadata(123,"GOOG",primary="NASDAQ")]
        self.assertIsNone(self.read_orders(enrich=False)[0]["session"])
        self.assertEqual(self.requests,[])
        self.orders=[] # previously observed order is now stale
        stale=self.read_orders()[0]
        self.assertFalse(stale["observed"])
        self.assertIsNone(stale["session"])
        self.assertEqual(order_session_window(stale,self.now[0])["session_eligibility"],"unknown")
        self.external(502,123,"GOOG",status="Filled")
        self.external(503,123,"GOOG",currency="CAD")
        self.external(504,123,"GOOG",kind="OPT")
        self.external(505,123,"GOOG",primary="TSE")
        self.external(506,123,"GOOG",route="TSE")
        self.assertTrue(all(r["session"] is None for r in self.read_orders()))
        self.assertEqual(self.requests,[])

    def test_status_only_callback_does_not_make_previous_route_current(self):
        self.external(501,123,"GOOG",outside=True,primary="NASDAQ")
        self.assertEqual(self.read_orders()[0]["session"],"EXTENDED")
        def opened():
            self.session.orderStatus(501,"Submitted",0,1,0,10501,0,0,73,"",0)
            self.session.openOrderEnd()
        def completed(*_):self.session.completedOrdersEnd()
        with patch.object(self.client,"reqAllOpenOrders",side_effect=opened),patch.object(self.client,"reqCompletedOrders",side_effect=completed),patch.object(self.client,"reqContractDetails",side_effect=AssertionError("status alone must not prompt lookup")):
            row=self.reader.manual_orders_snapshot()["orders"][0]
        self.assertTrue(row["observed"])
        self.assertIsNone(row["session"])
        self.assertEqual(order_session_window(row,self.now[0])["session_eligibility"],"unknown")

    def test_bounded_metadata_reads_do_not_block_other_orders(self):
        for i in range(7):self.external(501+i,123+i,"GOOG")
        self.details=[]
        rows=self.read_orders()
        self.assertEqual(len(rows),7)
        self.assertLessEqual(len(self.requests),4)
        self.assertTrue(all(r["session"] is None for r in rows))
        self.assertFalse(self.session.contract_requests)
        self.assertEqual(self.client.placed,[])
        self.assertEqual(self.client.cancelled,[])
