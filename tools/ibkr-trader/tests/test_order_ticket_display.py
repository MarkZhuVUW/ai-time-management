import unittest
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from rad.tws import broker_order_session, order_session_window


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
