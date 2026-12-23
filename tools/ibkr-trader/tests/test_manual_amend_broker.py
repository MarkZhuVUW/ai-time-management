import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_tws_strategy import make_reader
from test_manual_trade import raw
from rad.manual_trade import normalize,editable_order
from rad.risk import Rejected

class BrokerAmendTests(unittest.TestCase):
    def test_same_order_id_preserves_route_and_requires_own_client(self):
        reader,session,client=make_reader("DU123",manual_enabled=True)
        client.clientId=73
        info=reader.manual_contract("TEST")
        original=normalize(raw(quantity="1",price="20"))
        reference="rad-manual-"+"a"*32
        contract,ticket=reader._manual_ticket(original,info,reference,False)
        ticket.clientId=73;ticket.permId=456;ticket.orderId=123
        def fresh_orders():
            session.openOrder(123,contract,ticket,SimpleNamespace(status="Submitted"))
            session.orderStatus(123,"Submitted",0,1,0,456,0,0,73,"",0)
            session.openOrderEnd()
        def completed():session.completedOrdersEnd()
        with patch.object(client,"reqAllOpenOrders",side_effect=fresh_orders),patch.object(client,"reqCompletedOrders",side_effect=lambda _:completed()):
            row=reader.orders(force=True)[0]
            self.assertTrue(editable_order(row))
            before={k:row[k] for k in ("id","ref","perm_id","conid","symbol","currency","side","type","session","tif","quantity","price")}
            replacement=normalize(raw(quantity="2",price="19"))
            submitted=[]
            def place(oid,c,o):
                submitted.append((oid,c,o))
                self.assertEqual(oid,123)
                self.assertFalse(o.whatIf)
                self.assertTrue(o.outsideRth)
                self.assertTrue(o.includeOvernight)
                self.assertEqual(o.tif,"DAY")
                self.assertEqual(o.orderRef,reference)
                self.assertEqual(o.lmtPrice,19)
                self.assertEqual(o.totalQuantity,2)
                session.openOrder(oid,c,o,SimpleNamespace(status="Submitted"))
            with patch.object(client,"placeOrder",side_effect=place):
                self.assertEqual(reader.manual_amend(before,replacement,info)["order_id"],"123")
            self.assertEqual(len(submitted),1);self.assertFalse(client.cancelled)
            ticket.clientId=0
            self.assertFalse(editable_order(reader.orders(force=True)[0]))
            with self.assertRaises(Rejected):reader.manual_amend(before,replacement,info)
            self.assertEqual(len(submitted),1)
