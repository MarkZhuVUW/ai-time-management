"""Synthetic order lifecycle and monitoring; no broker network or real orders."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch

from rad.manual_monitor import reconcile,MAX_TRACKED
from rad.manual_trade import ManualJournal,ManualTrade
from rad.risk import Rejected
from rad.server import App
from rad.tenant import ResidentPool
from test_tws_strategy import make_reader,contract

KEY="a"*32
BASE={"state":"unknown","ref":"rad-manual-"+KEY,"time":1000,"quantity":"10","side":"BUY","currency":"USD","conid":"100"}

def row(**changes):
    return {"id":"101","ref":BASE["ref"],"status":"Submitted","side":"BUY","currency":"USD",
            "quantity":"10","filled":"0","filled_verified":True,"conid":"100","observed":True,"active":True,**changes}

class Reconciliation(unittest.TestCase):
    def test_unknown_recovered_only_by_fresh_exact_match(self):
        for evidence,issue in [([],"not_observed"),([row(observed=False)],"not_observed"),
             ([row(),row(id="102")],"duplicate_reference"),([row(conid="999")],"identity_mismatch"),
             ([row(quantity="9")],"quantity_mismatch"),([row(filled="11")],"fill_mismatch"),
             ([row(status="PendingSubmit")],"status_unconfirmed"),([row(quantity="bad")],"quantity_mismatch")]:
            with self.subTest(issue=issue):
                changes,summary=reconcile({KEY:BASE},evidence)
                self.assertEqual(summary["state"],"attention")
                self.assertEqual(summary["unresolved"],1)
                self.assertEqual(summary["alerts"],[{"code":issue,"count":1}])
                self.assertFalse(changes[KEY]["reconciled"])
                self.assertEqual(changes[KEY]["state"],"unknown")
        changes,summary=reconcile({KEY:BASE},[row(filled="4")])
        accepted=changes[KEY]
        self.assertTrue(accepted["reconciled"])
        self.assertEqual(accepted["filled"],"4")
        self.assertEqual(accepted["order_id"],"101")
        self.assertEqual(summary["unresolved"],0)
        for bad in (row(filled="3"),row(id="999")):
            changes,summary=reconcile({KEY:accepted},[bad])
            self.assertEqual(summary["unresolved"],1)
            self.assertEqual(changes[KEY]["filled"],"4")

    def test_partial_pending_cancel_terminal_and_expired_order_window(self):
        changes,_=reconcile({KEY:BASE},[row(filled="4",status="PendingCancel")])
        record=changes[KEY]
        self.assertTrue(record["cancel_pending"])
        self.assertFalse(record["terminal"])
        changes,summary=reconcile({KEY:record},[row(filled="5",status="Cancelled",active=False)])
        terminal=changes[KEY]
        self.assertTrue(terminal["terminal"])
        self.assertFalse(terminal["cancel_pending"])
        self.assertEqual(terminal["filled"],"5")
        self.assertEqual(summary["state"],"verified")
        changes,summary=reconcile({KEY:terminal},[])
        self.assertEqual(changes,{})
        self.assertEqual(summary["unresolved"],0)

    def test_terminal_with_missing_fill_remains_flagged_and_can_recover(self):
        changes,summary=reconcile({KEY:BASE},[row(status="Cancelled",filled_verified=False)])
        terminal=changes[KEY]
        self.assertEqual(terminal["monitor_issue"],"terminal_fill_unverified")
        self.assertTrue(terminal["terminal"])
        self.assertEqual(summary["unresolved"],0)
        changes,summary=reconcile({KEY:terminal},[])
        self.assertEqual(changes,{})
        self.assertEqual(summary["alerts"],[{"code":"terminal_fill_unverified","count":1}])
        changes,summary=reconcile({KEY:terminal},[row(status="Cancelled",filled="6")])
        self.assertEqual(changes[KEY]["filled"],"6")
        self.assertTrue(changes[KEY]["filled_verified"])
        self.assertEqual(summary["state"],"verified")
        # Explicit terminal Filled verifies the total quantity even if the
        # completed order did not include a separate filled quantity.
        changes,_=reconcile({KEY:BASE},[row(status="Filled",filled_verified=False)])
        self.assertEqual(changes[KEY]["filled"],"10")
        _,summary=reconcile({KEY:BASE},[row(status="Filled",filled="9")])
        self.assertEqual(summary["unresolved"],1)

    def test_terminal_conflict_remains_blocking_until_exact_broker_evidence(self):
        changed,_=reconcile({KEY:BASE},[row(status="Cancelled",filled_verified=False)])
        terminal=changed[KEY]
        changed,summary=reconcile({KEY:terminal},[row(status="Filled",filled="10")])
        conflict=changed[KEY]
        self.assertEqual(conflict["monitor_issue"],"terminal_conflict")
        self.assertEqual(summary["unresolved"],1)
        _,summary=reconcile({KEY:conflict},[])
        self.assertEqual(summary["unresolved"],1)
        changed,summary=reconcile({KEY:conflict},[row(status="Cancelled",filled="2")])
        self.assertEqual(changed[KEY]["filled"],"2")
        self.assertEqual(summary["state"],"verified")

    def test_limit_and_malformed_snapshot_fail_closed(self):
        records={str(i):BASE for i in range(MAX_TRACKED+1)}
        changes,summary=reconcile(records,[])
        self.assertFalse(changes);self.assertEqual(summary["alerts"][0]["code"],"monitor_limit")
        self.assertEqual(summary["unresolved"],MAX_TRACKED+1)
        for data in (None,{},[None]):
            with self.assertRaises(Rejected):reconcile({},data)

class ServiceMonitor(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory();self.addCleanup(root.cleanup)
        self.journal=ManualJournal(Path(root.name)/"orders.json")
        self.now=1000
        self.broker=Mock(paper=True)
        self.broker.manual_orders_snapshot.side_effect=lambda:{"authenticated":True,"timestamp":str(self.now),"orders":[row()]}
        self.service=ManualTrade(self.broker,self.journal,clock=lambda:self.now)

    def test_background_monitor_has_no_requests_without_records_or_when_throttled(self):
        self.service.background_monitor()
        self.broker.manual_orders_snapshot.assert_not_called()
        self.journal.put(KEY,BASE)
        self.service.background_monitor()
        self.assertTrue(self.journal.data["requests"][KEY]["reconciled"])
        self.service.background_monitor()
        self.broker.manual_orders_snapshot.assert_called_once()
        self.now+=30
        self.service.background_monitor()
        self.assertEqual(self.broker.manual_orders_snapshot.call_count,2)
        for action in ("manual_submit","manual_cancel","manual_whatif"):
            getattr(self.broker,action).assert_not_called()

    def test_disconnect_preserves_durable_fence_and_reconnect_reconciles(self):
        self.journal.put(KEY,BASE)
        self.broker.manual_orders_snapshot.side_effect=Rejected("Private broker error")
        result=self.service.monitor()
        self.assertEqual(result["monitor"]["state"],"unavailable")
        self.assertEqual(result["orders"],[])
        self.assertNotIn("Private broker error",str(result))
        self.assertEqual(self.journal.data["requests"][KEY]["state"],"unknown")
        self.service.note_monitor_unavailable()
        self.now+=31
        self.broker.manual_orders_snapshot.side_effect=None
        self.broker.manual_orders_snapshot.return_value={"authenticated":True,"timestamp":str(self.now),"orders":[row(filled="3")]}
        self.service.background_monitor()
        restarted=ManualJournal(self.journal.path)
        self.assertEqual(restarted.data["requests"][KEY]["filled"],"3")
        self.broker.manual_submit.assert_not_called()
        self.broker.manual_cancel.assert_not_called()

    def test_cancel_failure_fenced_and_never_replayed(self):
        self.journal.put(KEY,{**BASE,"state":"accepted","order_id":"101","status":"Submitted"})
        self.broker.manual_snapshot.return_value={"open_orders":[row()]}
        self.broker.manual_cancel.side_effect=RuntimeError("unknown")
        with self.assertRaisesRegex(Rejected,"result unknown"):self.service.cancel("101","CANCEL PAPER ORDER")
        self.assertTrue(self.journal.data["requests"][KEY]["cancel_pending"])
        with self.assertRaisesRegex(Rejected,"already pending"):self.service.cancel("101","CANCEL PAPER ORDER")
        self.broker.manual_cancel.assert_called_once()
        self.broker.manual_orders_snapshot.side_effect=None
        self.broker.manual_orders_snapshot.return_value={"authenticated":True,"timestamp":str(self.now),"orders":[row(status="Cancelled",active=False,filled="2")]}
        self.service.monitor()
        self.assertFalse(self.journal.data["requests"][KEY]["cancel_pending"])
        self.assertTrue(self.journal.data["requests"][KEY]["terminal"])

class NativeSnapshot(unittest.TestCase):
    def test_order_window_observation_and_missing_fills_on_reconnect(self):
        reader,session,client=make_reader(manual_enabled=True)
        ticket=NS(orderId=101,orderRef=BASE["ref"],action="BUY",totalQuantity=10,account=reader.account,orderType="LMT",lmtPrice=20)
        def first():
            session.openOrder(101,contract(),ticket,NS(status="Submitted"))
            session.orderStatus(101,"Submitted",3,7,0,1,0,0,73,"",0)
            session.openOrderEnd()
        def no_orders():session.openOrderEnd()
        def complete(*_):session.completed_orders_end.set()
        with patch.object(client,"reqAllOpenOrders",side_effect=first),patch.object(client,"reqCompletedOrders",side_effect=complete):
            snapshot=reader.manual_orders_snapshot()
        found=next(r for r in snapshot["orders"] if r["id"]=="101")
        self.assertTrue(found["observed"]);self.assertTrue(found["filled_verified"])
        self.assertEqual(found["filled"],"3")
        with patch.object(client,"reqAllOpenOrders",side_effect=no_orders),patch.object(client,"reqCompletedOrders",side_effect=complete):
            snapshot=reader.manual_orders_snapshot()
        found=next(r for r in snapshot["orders"] if r["id"]=="101")
        self.assertFalse(found["observed"])
        self.assertEqual(client.placed,[]);self.assertEqual(client.cancelled,[])

class BackgroundHook(unittest.TestCase):
    def test_target_calls_only_verified_existing_service(self):
        app=object.__new__(App)
        app.manual_factory=object()
        app.manual_trade=Mock()
        app.history_account=Mock(return_value=None)
        app.manual_service=Mock(return_value=app.manual_trade)
        app.monitor_manual_background()
        app.manual_trade.note_monitor_unavailable.assert_called_once()
        app.manual_service.assert_not_called()
        app.history_account.return_value="DU123"
        app.monitor_manual_background()
        app.manual_trade.background_monitor.assert_called_once()

    def test_resident_worker_monitors_parked_account_even_without_ui(self):
        pool=object.__new__(ResidentPool)
        pool.reap=Mock();pool.warm=Mock();pool.lock=threading.RLock()
        bound=NS(account="DU123",snapshot=Mock())
        target=NS(engine=NS(broker=bound),monitor_manual_background=Mock())
        lease=NS(target=target,touched=1000)
        pool.parked=lease;pool.leases={};pool.expired=Mock(return_value=False)
        pool.clock=lambda:1000;pool.background_read_at=0
        pool.wake=Mock()
        stop=Mock();stop.is_set.side_effect=[False,True]
        pool.worker(stop)
        target.monitor_manual_background.assert_called_once()
        bound.snapshot.assert_not_called() # existing UI-maintenance throttle unaffected

class PermanentIdentity(unittest.TestCase):
    def test_host_id_allows_reconnect_id_change_only_with_exact_order_fields(self):
        record={**BASE,"order_id":"101","perm_id":"42","state":"accepted"}
        changes,summary=reconcile({KEY:record},[row(id="202",perm_id="42",filled="4")])
        self.assertEqual(summary["unresolved"],0)
        self.assertEqual(changes[KEY]["order_id"],"202")
        self.assertEqual(changes[KEY]["perm_id"],"42")
        for evidence in (row(id="202",perm_id="43"),row(id="101",perm_id="43"),
                         row(id="101"),row(id="202",perm_id="42",conid="999"),
                         row(id="202",perm_id="42",quantity="20"),
                         row(id="0",perm_id="42",status="Submitted")):
            changed,summary=reconcile({KEY:record},[evidence])
            self.assertEqual(summary["unresolved"],1)
            self.assertFalse(changed[KEY]["reconciled"])
        changed,summary=reconcile({KEY:record},[row(id="0",perm_id="42",status="Filled",filled_verified=False)])
        self.assertEqual(summary["unresolved"],0)
        self.assertEqual(changed[KEY]["order_id"],"101")
        self.assertTrue(changed[KEY]["terminal"])
        self.assertEqual(changed[KEY]["filled"],"10")

    def test_host_id_is_enriched_but_not_guessed(self):
        changed,_=reconcile({KEY:BASE},[row(perm_id="42")])
        self.assertEqual(changed[KEY]["perm_id"],"42")
        for invalid in (True,0,-1,"",2**63-1):
            changed,_=reconcile({KEY:BASE},[row(perm_id=invalid)])
            self.assertNotIn("perm_id",changed[KEY])
        _,summary=reconcile({KEY:BASE},[row(id="0",status="Cancelled",filled_verified=False)])
        self.assertEqual(summary["unresolved"],1)

    def test_completed_orders_with_zero_api_id_keep_distinct_host_records(self):
        reader,session,client=make_reader(manual_enabled=True)
        a=NS(orderId=0,permId=42,orderRef=BASE["ref"],action="BUY",totalQuantity=10,
             filledQuantity=10,account=reader.account,orderType="LMT",lmtPrice=20)
        b=NS(**{**vars(a),"permId":43,"orderRef":"rad-manual-"+"b"*32})
        def no_orders():session.openOrderEnd()
        def completed(*_):
            session.completedOrder(contract(),a,NS(status="Filled"))
            session.completedOrder(contract(),b,NS(status="Filled"))
            session.completedOrdersEnd()
        with patch.object(client,"reqAllOpenOrders",side_effect=no_orders),patch.object(client,"reqCompletedOrders",side_effect=completed):
            result=reader.manual_orders_snapshot()
        self.assertEqual({r["perm_id"] for r in result["orders"]},{"42","43"})
        self.assertTrue(all(r["id"]=="0" and not r["active"] and r["filled_verified"] for r in result["orders"]))
        self.assertEqual(client.placed,[]);self.assertEqual(client.cancelled,[])

    def test_cancel_uses_current_api_id_and_expected_host_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal=ManualJournal(Path(tmp)/"orders.json")
            record={**BASE,"state":"accepted","order_id":"101","perm_id":"42","status":"Submitted"}
            journal.put(KEY,record)
            broker=Mock(paper=True)
            broker.manual_snapshot.return_value={"open_orders":[row(id="202",perm_id="99")]}
            service=ManualTrade(broker,journal)
            with self.assertRaisesRegex(Rejected,"identity changed"):service.cancel("202","CANCEL PAPER ORDER")
            broker.manual_cancel.assert_not_called()
            broker.manual_snapshot.return_value={"open_orders":[row(id="202",perm_id="42")]}
            broker.manual_cancel.return_value={"status":"Cancel requested"}
            self.assertEqual(service.cancel("202","CANCEL PAPER ORDER"),{"status":"Cancel requested"})
            broker.manual_cancel.assert_called_once_with("202",BASE["ref"],"42")
            self.assertTrue(journal.data["requests"][KEY]["cancel_pending"])
            self.assertEqual(journal.data["requests"][KEY]["order_id"],"202")

    def test_sdk_reused_api_id_does_not_attach_old_host_identity(self):
        reader,session,client=make_reader(manual_enabled=True)
        a=NS(orderId=101,permId=42,orderRef=BASE["ref"],action="BUY",totalQuantity=10,
             account=reader.account,orderType="LMT",lmtPrice=20)
        new=NS(**{**vars(a),"permId":0,"orderRef":"rad-manual-"+"c"*32})
        session.openOrder(101,contract(),a,NS(status="Submitted"))
        session.openOrder(101,contract(),new,NS(status="Submitted"))
        self.assertNotIn("perm_id",session.order_state[101])
        self.assertEqual(session.order_state[101]["ref"],new.orderRef)

    def test_sdk_conflicting_reference_for_same_host_id_is_not_verified(self):
        reader,session,client=make_reader(manual_enabled=True)
        a=NS(orderId=101,permId=42,orderRef=BASE["ref"],action="BUY",totalQuantity=10,
             account=reader.account,orderType="LMT",lmtPrice=20)
        bad=NS(**{**vars(a),"orderRef":"rad-manual-"+"c"*32})
        def opened():
            session.openOrder(101,contract(),a,NS(status="Submitted"))
            session.openOrder(101,contract(),bad,NS(status="Submitted"))
            session.openOrderEnd()
        def completed(*_):session.completedOrdersEnd()
        with patch.object(client,"reqAllOpenOrders",side_effect=opened),patch.object(client,"reqCompletedOrders",side_effect=completed):
            result=reader.manual_orders_snapshot()
        self.assertEqual(len(result["orders"]),2)
        self.assertTrue(all(not row["observed"] for row in result["orders"]))
