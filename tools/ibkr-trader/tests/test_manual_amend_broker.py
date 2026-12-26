import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_tws_strategy import make_reader
from test_manual_trade import raw
from rad.manual_trade import normalize,editable_order
from rad.risk import Rejected

class BrokerAmendTests(unittest.TestCase):
    def setup_edit(self, **kwargs):
        reader,session,client=make_reader("DU123",manual_enabled=True)
        client.clientId=73
        info=reader.manual_contract("TEST")
        order=normalize(raw(session="REGULAR",**kwargs))
        contract,ticket=reader._manual_ticket(order,info,"rad-manual-"+"b"*32,False)
        ticket.clientId=73;ticket.permId=456;ticket.orderId=123
        def refresh():
            session.openOrder(123,contract,ticket,SimpleNamespace(status="Submitted"))
            session.orderStatus(123,"Submitted",0,10,0,456,0,0,73,"",0)
            session.openOrderEnd()
        client.reqAllOpenOrders=refresh
        client.reqCompletedOrders=lambda _:session.completedOrdersEnd()
        return reader,session,client,info,reader.orders(force=True)[0],ticket

    def test_duration_and_market_limit_switch_preserve_identity_and_clear_price(self):
        from ibapi.const import UNSET_DOUBLE
        for old,new in [({},{"tif":"GTC"}),({"tif":"GTC"},{}),
                        ({},{"type":"MKT","price":None}),({"type":"MKT","price":None},{})]:
            reader,session,client,info,before,original=self.setup_edit(**old)
            desired=normalize(raw(session="REGULAR",**new))
            def place(oid,contract,ticket):
                self.assertEqual((oid,ticket.orderId,ticket.permId,ticket.clientId),(123,123,456,73))
                self.assertEqual((ticket.orderRef,ticket.account,ticket.action),(original.orderRef,"DU123","BUY"))
                self.assertEqual((ticket.tif,ticket.orderType),(desired["tif"],desired["type"]))
                self.assertEqual(ticket.lmtPrice,UNSET_DOUBLE if desired["type"]=="MKT" else 20)
                self.assertFalse(ticket.outsideRth or ticket.whatIf)
                self.assertIsNot(original,ticket)
                session.openOrder(oid,contract,ticket,SimpleNamespace(status="Submitted"))
            with patch.object(client,"placeOrder",side_effect=place) as send:
                self.assertEqual(reader.manual_amend(before,desired,info)["order_id"],"123")
                send.assert_called_once()
            self.assertEqual(original.orderType,before["type"])
            self.assertFalse(client.cancelled)
            self.assertFalse(session.amend_watch)

    def test_rejection_must_be_for_the_current_id_and_prior_values_cannot_ack(self):
        for code in (105,111,134,329):
            reader,session,client,info,before,_=self.setup_edit()
            desired=normalize(raw(session="REGULAR",tif="GTC"))
            with patch.object(client,"placeOrder",side_effect=lambda oid,*_:session.error(oid,0,code,"synthetic")) as send:
                self.assertTrue(reader.manual_amend(before,desired,info)["amend_rejected"])
                send.assert_called_once()
            self.assertFalse(session.amend_watch)
            self.assertFalse(client.cancelled)
        # A stale error outside the wait or an error for another order cannot
        # turn an unchanged DAY callback into an acknowledgement or a refusal.
        session.error(123,0,329,"synthetic")
        def ambiguous(oid,*_):
            session.error(oid+1,0,329,"synthetic")
            session.orderStatus(oid,"Submitted",0,10,0,456,0,0,73,"",0)
        with patch.object(client,"placeOrder",side_effect=ambiguous) as send,patch("rad.tws.time.sleep",side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):reader.manual_amend(before,desired,info)
            send.assert_called_once()
        self.assertFalse(session.amend_watch)
        self.assertFalse(client.cancelled)

    def test_no_broker_dispatch_on_identity_session_or_fill_races(self):
        for field,value in (("clientId",0),("account","DU999"),("orderId",124),("permId",457),
                            ("tif","GTC"),("action","SELL"),("outsideRth",True),("whatIf",True)):
            reader,session,client,info,before,ticket=self.setup_edit()
            desired=normalize(raw(session="REGULAR",tif="GTC"))
            setattr(ticket,field,value)
            with patch.object(client,"placeOrder") as send:
                with self.assertRaises(Rejected):reader.manual_amend(before,desired,info)
                send.assert_not_called()
            self.assertFalse(client.cancelled)
        reader,session,client,info,before,ticket=self.setup_edit()
        orig=client.reqAllOpenOrders
        def fill():
            orig()
            session.orderStatus(123,"Submitted",1,9,0,456,0,0,73,"",0)
        client.reqAllOpenOrders=fill
        with patch.object(client,"placeOrder") as send:
            with self.assertRaises(Rejected):reader.manual_amend(before,desired,info)
            with self.assertRaises(Rejected):reader.manual_cancel("123",before["ref"],"456",before)
            send.assert_not_called()
        self.assertFalse(client.cancelled)

    def test_uncertain_transport_or_conflicting_errors_never_offer_replacement(self):
        reader,session,client,info,before,_=self.setup_edit()
        desired=normalize(raw(session="REGULAR",tif="GTC"))
        def conflict(oid,*args):
            session.error(oid,0,134,"synthetic")
            session.error(oid,0,201,"synthetic")
        for outcome,exc in [(conflict,Rejected),(TimeoutError(),TimeoutError)]:
            with patch.object(client,"placeOrder",side_effect=outcome) as send:
                with self.assertRaises(exc):reader.manual_amend(before,desired,info)
                send.assert_called_once()
            self.assertFalse(session.amend_watch)
            self.assertFalse(client.cancelled)

    def test_explicit_replacement_cancel_checks_permanent_id_and_zero_fills(self):
        reader,session,client,info,before,_=self.setup_edit()
        with self.assertRaises(Rejected):
            reader.manual_cancel("123",before["ref"],"456",dict(before,tif="GTC"))
        self.assertFalse(client.cancelled)
        reader.manual_cancel("123",before["ref"],"456",before)
        self.assertEqual(len(client.cancelled),1)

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
