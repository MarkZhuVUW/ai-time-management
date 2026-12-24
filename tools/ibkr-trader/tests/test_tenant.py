import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from rad.tenant import BoundBroker,Slot,TenantPool,ResidentPool,ResetClient,port_closed,provision_slot
from rad.tenant_flex import AccountFlex
from rad.history_import import PrivateHistory
from rad.flex_sync import FlexSync
from rad.gateway_login import response
from rad.risk import Rejected

def fixture():
    broker=Mock(paper=False)
    broker.snapshot.return_value={"authenticated":True}
    broker.history_identity.return_value="U123"
    bridge=Mock()
    bridge.status.return_value=response("login_ready")
    bridge.login.return_value=response("awaiting_confirmation")
    bound=BoundBroker(broker,bridge)
    return SimpleNamespace(engine=SimpleNamespace(broker=bound)),broker,bridge

class TenantTests(unittest.TestCase):
    def test_gate_and_identity(self):
        target,broker,bridge=fixture()
        b=target.engine.broker
        self.assertIsNone(b.history_identity())
        self.assertFalse(b.paper)
        self.assertEqual(b.status()["state"],"login_ready")
        with self.assertRaises(Rejected):b.snapshot()
        broker.snapshot.assert_not_called()
        self.assertEqual(b.diagnostics()["session_ready"],False)
        bridge.login.return_value=response("login_rejected")
        b.login({})
        with self.assertRaises(Rejected):b.snapshot()
        bridge.login.return_value=response("awaiting_confirmation")
        b.login({})
        broker.history_identity.return_value=None
        with self.assertRaises(Rejected):b.snapshot()
        broker.history_identity.return_value="U123"
        b.snapshot()
        self.assertEqual(b.history_identity(),"U123")
        self.assertEqual(b.diagnostics()["session_ready"],True)
        self.assertFalse(b.paper)
        self.assertEqual(b.status()["state"],"awaiting_confirmation")
        with self.assertRaises(Rejected):b.login({})
        broker.history_identity.return_value="U999"
        self.assertIsNone(b.history_identity())
        with self.assertRaises(Rejected):b.snapshot()
        b.close()
        broker.close.assert_called_once()
        self.assertIsNone(b.account)
    def test_auto_restart_requires_resident_verified_identity_and_is_once_per_runtime(self):
        target,broker,bridge=fixture()
        b=target.engine.broker
        bridge.configure_auto_restart.return_value=True
        self.assertIsNone(b.ensure_auto_restart())
        b.resident=True;b.submitted=b.verified_session=True;b.account="U123"
        broker.history_identity.return_value="U999"
        self.assertIsNone(b.ensure_auto_restart())
        broker.history_identity.return_value="U123";b.reauth_required=True
        self.assertIsNone(b.ensure_auto_restart())
        bridge.configure_auto_restart.assert_not_called()
        b.reauth_required=False
        self.assertTrue(b.ensure_auto_restart())
        self.assertTrue(b.ensure_auto_restart())
        bridge.configure_auto_restart.assert_called_once_with("U123")
        b._form_ready(response("login_ready"))
        b.account="DU123"; b.submitted=b.verified_session=True
        broker.history_identity.return_value="DU123"
        bridge.configure_auto_restart.return_value=False
        self.assertFalse(b.ensure_auto_restart())
        self.assertFalse(b.ensure_auto_restart())
        self.assertEqual(bridge.configure_auto_restart.call_count,2)

    def test_paper_native_configuration_requires_verified_opted_in_paper_identity(self):
        target,broker,bridge=fixture()
        b=target.engine.broker
        bridge.configure_paper_api.return_value=True
        broker.configure_paper_api.side_effect=lambda configure: configure()
        self.assertFalse(b.configure_paper_api())
        b.account="DU123"; b.submitted=b.verified_session=True
        broker.account="DU123"; broker.paper=True
        broker.execution_enabled.return_value=True
        broker.history_identity.return_value="DU123"
        self.assertTrue(b.configure_paper_api())
        bridge.configure_paper_api.assert_called_once()
        broker.configure_paper_api.assert_called_once_with(bridge.configure_paper_api)
        bridge.configure_paper_api.reset_mock()
        broker.history_identity.return_value="DU999"
        self.assertFalse(b.configure_paper_api())
        broker.history_identity.return_value="DU123";broker.execution_enabled.return_value=False
        self.assertFalse(b.configure_paper_api())
        broker.execution_enabled.return_value=True; b.reauth_required=True
        self.assertFalse(b.configure_paper_api())
        b.reauth_required=False; b.account="U123";broker.account="U123";broker.paper=False
        self.assertFalse(b.configure_paper_api())
        bridge.configure_paper_api.assert_not_called()
        b.account="DU123";broker.account="DU123";broker.paper=True
        bridge.configure_paper_api=None
        self.assertFalse(b.configure_paper_api())

    def test_live_native_requires_verified_owner_scope(self):
        target,broker,bridge=fixture()
        b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        broker.manual_enabled=True
        broker.configure_live_manual_api.return_value=True
        self.assertFalse(b.configure_live_manual_api(consent))
        b.account=broker.account="U123"
        b.submitted=b.verified_session=True
        self.assertFalse(b.configure_live_manual_api("other"))
        broker.history_identity.return_value="U456"
        self.assertFalse(b.configure_live_manual_api(consent))
        broker.configure_live_manual_api.assert_not_called()
        broker.history_identity.return_value="U123"
        broker.manual_api_state.return_value="enabled"
        self.assertTrue(b.configure_live_manual_api(consent))
        broker.configure_live_manual_api.assert_called_once_with(bridge.configure_live_manual_api,consent)
        broker.manual_api_state.return_value="enabled"
        self.assertEqual(b.manual_api_state(),"enabled")
        b.reauth_required=True
        self.assertEqual(b.manual_api_state(),"unverified")
        self.assertFalse(b.configure_live_manual_api(consent))

    def test_default_live_permission_requires_confirmed_owner_login_and_fresh_evidence(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.resident=True
        broker.account="U123";broker.manual_enabled=True;broker.authenticate.return_value="U123"
        broker.manual_api_state.return_value="unverified"
        def readonly(**kwargs):
            from rad.tws import failure
            broker.manual_api_state.return_value="read_only"
            raise failure("gateway_api_read_only","read only")
        broker.orders.side_effect=readonly
        def enable(*args):broker.manual_api_state.return_value="enabled";return True
        broker.configure_live_manual_api.side_effect=enable
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        b.login({"paper":False})
        self.assertTrue(b.verify_login()["default_live_permission_pending"])
        broker.configure_live_manual_api.assert_not_called() # GET identity verification only
        self.assertEqual(b.enable_default_live_manual_api(consent),{"manual_api_state":"enabled"})
        broker.orders.assert_called_once_with(force=True)
        broker.configure_live_manual_api.assert_called_once()
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called()
        broker.manual_cancel.assert_not_called()

    def test_default_live_does_not_arm_from_uncertain_paper_or_implicit_login(self):
        for data,state in [({"paper":False},"uncertain"),({"paper":True},"awaiting_confirmation"),({},"awaiting_confirmation")]:
            target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
            bridge.login.return_value=response(state)
            b.login(data)
            self.assertFalse(b.default_live_permission_pending())
            broker.configure_live_manual_api.assert_not_called()

    def test_default_live_reclaim_and_missing_evidence_fail_closed(self):
        target,broker,bridge=fixture();b=target.engine.broker
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_state.return_value="unverified"
        b.arm_default_live_permission()
        broker.orders.side_effect=Rejected("uncertain")
        with self.assertRaises(Rejected):b.enable_default_live_manual_api("ENABLE LIVE MANUAL API")
        self.assertFalse(b.default_live_permission_pending())
        broker.configure_live_manual_api.assert_not_called()
        b.arm_default_live_permission();b.reauth_required=True
        with self.assertRaises(Rejected):b.enable_default_live_manual_api("ENABLE LIVE MANUAL API")
        broker.configure_live_manual_api.assert_not_called()

    def test_authorized_live_default_recovers_only_a_new_verified_sdk_generation(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="enabled"
        b.arm_default_live_permission()
        self.assertEqual(b.enable_default_live_manual_api(consent),{"manual_api_state":"enabled"})
        broker.configure_live_manual_api.assert_not_called()
        # Do not undo a setting change in the very same native SDK session.
        broker.manual_api_state.return_value="read_only"
        self.assertFalse(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.configure_live_manual_api.assert_not_called()
        # A genuine same-account new SDK: a read-only probe can establish
        # permission without any native action when already enabled.
        broker.manual_api_generation.return_value=2
        broker.manual_api_state.return_value="unverified"
        broker.orders.side_effect=lambda **kwargs:setattr(broker.manual_api_state,"return_value","enabled")
        self.assertTrue(b.default_live_recovery_pending())
        broker.configure_live_manual_api.assert_not_called() # GET hint only
        self.assertEqual(b.enable_default_live_manual_api(consent),{"manual_api_state":"enabled"})
        broker.orders.assert_called_once_with(force=True)
        self.assertFalse(b.default_live_recovery_pending())
        # Explicit read-only evidence on a later genuine reconnect permits
        # exactly one native repair; the repair itself installs a fresh SDK.
        broker.manual_api_generation.return_value=3
        broker.manual_api_state.return_value="read_only"
        self.assertTrue(b.default_live_recovery_pending())
        def repair(*args):
            broker.manual_api_state.return_value="enabled"
            broker.manual_api_generation.return_value=4
            return True
        broker.configure_live_manual_api.side_effect=repair
        self.assertEqual(b.enable_default_live_manual_api(consent),{"manual_api_state":"enabled"})
        self.assertEqual(b.default_live_generation,4)
        broker.configure_live_manual_api.assert_called_once()
        self.assertFalse(b.default_live_recovery_pending())
        self.assertEqual(b.enable_default_live_manual_api(consent),{"manual_api_state":"enabled"})
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_live_recovery_probe_is_bounded_and_uncertain_native_action_revokes_grant(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="enabled"
        b.arm_default_live_permission();b.enable_default_live_manual_api(consent)
        broker.manual_api_generation.return_value=2
        broker.manual_api_state.return_value="unverified"
        broker.orders.side_effect=Rejected("temporary read timeout")
        self.assertTrue(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        self.assertFalse(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.orders.assert_called_once_with(force=True)
        broker.configure_live_manual_api.assert_not_called()
        # A later ordinary broker read can supply actual read-only evidence.
        broker.manual_api_state.return_value="read_only"
        self.assertTrue(b.default_live_recovery_pending())
        broker.configure_live_manual_api.side_effect=OSError("uncertain setting change")
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        self.assertIsNone(b.default_live_account)
        for generation in (2,3,4):
            broker.manual_api_generation.return_value=generation
            self.assertFalse(b.default_live_recovery_pending())
            with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.configure_live_manual_api.assert_called_once()
        # Fresh explicit owner reclaim, not reload/SDK rotation, permits
        # one more operation after verifying the same pinned account.
        b.arm_default_live_permission()
        def verified(*args):
            broker.manual_api_state.return_value="enabled";return True
        broker.configure_live_manual_api.side_effect=verified
        self.assertEqual(b.enable_default_live_manual_api(consent),{"manual_api_state":"enabled"})
        self.assertEqual(broker.configure_live_manual_api.call_count,2)
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_compatibility_attended_uncertain_change_also_revokes_default_recovery(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="enabled"
        b.arm_default_live_permission();b.enable_default_live_manual_api(consent)
        broker.manual_api_generation.return_value=2
        broker.manual_api_state.return_value="read_only"
        broker.configure_live_manual_api.side_effect=OSError("uncertain")
        with self.assertRaises(Rejected):b.enable_attended_live_manual_api(consent)
        self.assertIsNone(b.default_live_account)
        broker.manual_api_generation.return_value=3
        self.assertFalse(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_live_default_recovery_fails_closed_after_passive_restart_or_different_identity(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="read_only"
        # Restoring a backend lease does not restore memory-only authority.
        self.assertFalse(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.configure_live_manual_api.assert_not_called()
        broker.manual_api_state.return_value="enabled"
        b.arm_default_live_permission();b.enable_default_live_manual_api(consent)
        broker.manual_api_generation.return_value=2
        broker.manual_api_state.return_value="read_only"
        b.lost_since=1
        self.assertFalse(b.default_live_recovery_pending())
        b.lost_since=None
        broker.history_identity.return_value="U456"
        self.assertFalse(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.snapshot()
        self.assertIsNone(b.default_live_account)
        broker.history_identity.return_value="U123"
        self.assertFalse(b.default_live_recovery_pending())
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        broker.configure_live_manual_api.assert_not_called()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_owner_default_recovers_verified_live_lease_without_memory_grant(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="read_only"
        # A web service restart loses the former grant, but an authenticated
        # owner device retains the verified same-account lease. The hint may
        # now advertise default-on; a generic or background dashboard may not.
        self.assertFalse(b.default_live_recovery_pending())
        self.assertTrue(b.default_live_recovery_pending(owner_default=True))
        broker.configure_live_manual_api.assert_not_called()
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent)
        def repair(*args):
            broker.manual_api_state.return_value="enabled"
            broker.manual_api_generation.return_value=2
            return True
        broker.configure_live_manual_api.side_effect=repair
        self.assertEqual(b.enable_default_live_manual_api(consent,owner_default=True),{"manual_api_state":"enabled"})
        self.assertFalse(b.default_live_recovery_pending(owner_default=True))
        self.assertEqual(b.enable_default_live_manual_api(consent,owner_default=True),{"manual_api_state":"enabled"})
        broker.configure_live_manual_api.assert_called_once()
        # The verified native generation stays fenced if the same SDK reports
        # a further permission error, rather than repeating a settings write.
        broker.manual_api_state.return_value="read_only"
        self.assertFalse(b.default_live_recovery_pending(owner_default=True))
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent,owner_default=True)
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_owner_default_probe_and_native_failure_never_loop(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="unverified"
        broker.orders.side_effect=Rejected("temporary read busy")
        self.assertTrue(b.default_live_recovery_pending(owner_default=True))
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent,owner_default=True)
        self.assertFalse(b.default_live_recovery_pending(owner_default=True))
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent,owner_default=True)
        broker.orders.assert_called_once_with(force=True)
        broker.configure_live_manual_api.assert_not_called()
        # A genuine read-only response may now allow one native repair.
        broker.manual_api_state.return_value="read_only"
        self.assertTrue(b.default_live_recovery_pending(owner_default=True))
        broker.configure_live_manual_api.side_effect=OSError("uncertain")
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent,owner_default=True)
        broker.manual_api_generation.return_value=2
        self.assertFalse(b.default_live_recovery_pending(owner_default=True))
        with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent,owner_default=True)
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_owner_default_never_authorizes_unverified_different_or_paper_accounts(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_generation.return_value=1
        broker.manual_api_state.return_value="read_only"
        for identity,reauth,lost,paper in [("U456",False,None,False),("U123",True,None,False),("U123",False,1,False),("U123",False,None,True)]:
            broker.history_identity.return_value=identity;b.reauth_required=reauth;b.lost_since=lost;broker.paper=paper
            self.assertFalse(b.default_live_recovery_pending(owner_default=True))
            with self.assertRaises(Rejected):b.enable_default_live_manual_api(consent,owner_default=True)
        broker.configure_live_manual_api.assert_not_called()
        broker.manual_submit.assert_not_called();broker.manual_cancel.assert_not_called()

    def test_attended_live_enable_once_on_verified_current_account(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_state.return_value="read_only"
        def enable(*args):
            broker.manual_api_state.return_value="enabled"
            return True
        broker.configure_live_manual_api.side_effect=enable
        with self.assertRaises(Rejected):b.enable_attended_live_manual_api("wrong")
        broker.history_identity.return_value="U456"
        with self.assertRaises(Rejected):b.enable_attended_live_manual_api(consent)
        broker.history_identity.return_value="U123"
        self.assertEqual(b.enable_attended_live_manual_api(consent),{"manual_api_state":"enabled"})
        self.assertEqual(b.enable_attended_live_manual_api(consent),{"manual_api_state":"enabled"})
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called()

    def test_attended_live_enable_does_not_repeat_uncertain_native_change(self):
        target,broker,bridge=fixture();b=target.engine.broker
        b.account=broker.account="U123";b.resident=b.submitted=b.verified_session=True
        broker.manual_enabled=True;broker.manual_api_state.return_value="read_only"
        broker.configure_live_manual_api.side_effect=OSError()
        for _ in range(2):
            with self.assertRaises(Rejected):b.enable_attended_live_manual_api("ENABLE LIVE MANUAL API")
        broker.configure_live_manual_api.assert_called_once()
        broker.manual_submit.assert_not_called()

    def test_pending_live_permission_read_only_reconnect_keeps_normal_outage_guard(self):
        target,broker,bridge=fixture();b=target.engine.broker
        consent="ENABLE LIVE MANUAL API"
        b.account=broker.account="U123"
        b.resident=b.submitted=b.verified_session=True
        b.lost_since=1
        broker.manual_enabled=True
        broker.history_identity.return_value=None
        broker.ready.side_effect=lambda:setattr(broker.history_identity,"return_value","U123")
        self.assertIsNone(b.live_permission_identity(consent))
        broker.ready.assert_not_called()
        self.assertEqual(b.live_permission_identity(consent,connect=True),"U123")
        broker.ready.assert_called_once()
        broker.snapshot.assert_not_called()
        self.assertIsNone(b.history_identity())
        broker.manual_api_state.return_value="enabled"
        broker.configure_live_manual_api.return_value=True
        self.assertTrue(b.configure_live_manual_api(consent))
        self.assertEqual(b.live_permission_state(consent),"enabled")
        self.assertIsNone(b.history_identity())
        broker.manual_submit.assert_not_called()
        b.reauth_required=True
        self.assertIsNone(b.live_permission_identity(consent,connect=True))
        self.assertFalse(b.configure_live_manual_api(consent))

    def test_paper_recovery_classification_does_not_grant_broker_access(self):
        from rad.tenant import TenantError
        target, broker, _ = fixture()
        b = target.engine.broker
        broker.account = "DU123"
        broker.paper = True
        b.account = "DU123"
        b.resident = b.submitted = b.verified_session = True
        b.lost_since = b.clock()
        for operation in (b.ready, b.orders, b.strategy_trades, b.strategy_snapshot,
                          lambda: b.submit_strategy_order({}), lambda: b.cancel_strategy_order("123")):
            with self.assertRaises(TenantError) as exc:
                operation()
            self.assertEqual(exc.exception.code, "broker_session_recovering")
        broker.ready.assert_not_called()
        broker.orders.assert_not_called()
        broker.strategy_trades.assert_not_called()
        broker.strategy_snapshot.assert_not_called()
        broker.submit_strategy_order.assert_not_called()
        broker.cancel_strategy_order.assert_not_called()
        for field, value in (("reauth_required", True), ("verified_session", False),
                             ("submitted", False), ("account", "U123")):
            original = getattr(b, field)
            setattr(b, field, value)
            with self.assertRaises(TenantError) as exc:
                b.ready()
            self.assertEqual(exc.exception.code, "broker_identity_changed" if field == "account" else "broker_login_required")
            setattr(b, field, original)
        broker.account = "DU999"
        with self.assertRaises(TenantError) as exc:
            b.ready()
        self.assertEqual(exc.exception.code, "broker_identity_changed")
        broker.ready.assert_not_called()

    def test_close_revokes_before_joining_strategy_worker_without_holding_broker_lock(self):
        target,broker,_=fixture()
        bound=target.engine.broker;bound.login({});bound.snapshot()
        broker.account="U123";broker.execution_enabled.return_value=True
        finished=threading.Event()
        observed=[]
        def late_tick():
            # Simulate a runner exiting after the owner has disconnected.
            observed.append(bound.login_info()["broker_submitted"])
            for action in (lambda:bound.submit_strategy_order({"synthetic":True}),
                           lambda:bound.cancel_strategy_order("123")):
                try:action()
                except Rejected:observed.append("denied")
            finished.set()
        def join_worker():
            worker=threading.Thread(target=late_tick);worker.start()
            self.assertTrue(finished.wait(5))
            worker.join(5)
        bound.on_close=join_worker
        bound.close()
        self.assertEqual(observed,[False,"denied","denied"])
        broker.submit_strategy_order.assert_not_called()
        broker.cancel_strategy_order.assert_not_called()
        broker.close.assert_called_once()

    def test_position_observer_only_receives_verified_account(self):
        target,broker,_=fixture()
        bound=target.engine.broker;observer=Mock()
        bound.snapshot_observer=observer
        with self.assertRaises(Rejected):bound.snapshot()
        observer.assert_not_called()
        bound.login({})
        bound.snapshot()
        observer.assert_called_once_with("U123",{"authenticated":True})
        broker.history_identity.return_value="U999"
        with self.assertRaises(Rejected):bound.snapshot()
        self.assertEqual(observer.call_count,1)

    def test_resident_outage_does_not_require_reauth_and_preserves_owner(self):
        from rad.tenant import TenantError
        now=[0]
        target,broker,bridge=fixture()
        b=target.engine.broker;b.resident=True;b.clock=lambda:now[0]
        b.login({});b.snapshot()
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_upstream_unavailable","offline")
        bridge.status.return_value=response("window_starting")
        with self.assertRaisesRegex(Rejected,"offline"):b.snapshot()
        now[0]=59
        with self.assertRaisesRegex(Rejected,"offline"):b.snapshot()
        now[0]=600
        with self.assertRaisesRegex(Rejected,"offline"):b.snapshot()
        self.assertFalse(b.reauth_required)
        self.assertIsNone(b.history_identity())
        broker.close.assert_not_called()
        broker.snapshot.side_effect=None
        broker.history_identity.return_value="U123"
        self.assertTrue(b.snapshot()["authenticated"])
        self.assertIsNone(b.lost_since)
        # A confirmed native login form, unlike elapsed time, requires reauth.
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_disconnected","offline")
        bridge.status.return_value=response("login_ready")
        with self.assertRaises(TenantError) as error:b.snapshot()
        self.assertEqual(error.exception.code,"reauth_required")
        # Explicit owner reset remains available if the form subsequently disappears.
        bridge.status.return_value=response("window_starting")
        self.assertEqual(b.status()["state"],"reauth_required")
        fresh,new_broker,new_bridge=fixture()
        self.assertEqual(b.reset_login(lambda:fresh)["state"],"login_ready")
        self.assertEqual(b.account,"U123")
        self.assertFalse(b.submitted)
        new_broker.history_identity.return_value=None
        with self.assertRaises(Rejected):b.snapshot()
        b.login({})
        new_broker.history_identity.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):b.snapshot()
        new_broker.history_identity.return_value="U123"
        b.snapshot()
        self.assertEqual(b.history_identity(),"U123")
        with self.assertRaises(Rejected):b.reset_login(lambda:fresh)

    def test_resident_reprobes_after_native_login_warning(self):
        from rad.tenant import TenantError
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_disconnected","offline")
        bridge.status.return_value=response("login_ready")
        with self.assertRaisesRegex(Rejected,"重新登录"):b.snapshot()
        self.assertTrue(b.reauth_required)
        bridge.status.return_value=response("window_starting")
        with self.assertRaisesRegex(Rejected,"重新登录"):b.snapshot()
        # An automatic restart has restored the socket. Even if the SDK
        # has not yet learned the identity, snapshot must drive its handshake.
        broker.snapshot.side_effect=None
        broker.history_identity.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):b.snapshot()
        self.assertTrue(b.reauth_required)
        self.assertIsNone(b.history_identity())
        broker.history_identity.return_value="U123"
        self.assertTrue(b.snapshot()["authenticated"])
        self.assertFalse(b.reauth_required)
        self.assertIsNone(b.lost_since)
        self.assertEqual(b.history_identity(),"U123")
        bridge.login.assert_called_once()
        broker.close.assert_not_called()

    def test_explicit_relogin_available_during_outage_without_automatic_reset(self):
        from rad.tenant import TenantError
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        fresh,_,_=fixture();prepare=Mock(return_value=fresh)
        with self.assertRaises(Rejected):b.reset_login(prepare)
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_upstream_unavailable","offline")
        bridge.status.return_value=response("window_starting")
        with self.assertRaises(Rejected):b.snapshot()
        self.assertTrue(b.status()["can_relogin"])
        self.assertFalse(b.reauth_required)
        prepare.assert_not_called()
        broker.close.assert_not_called()
        # Recovery racing the explicit action must not restart a healthy session.
        broker.history_identity.return_value="U123"
        broker.snapshot.side_effect=None
        self.assertEqual(b.reset_login(prepare)["state"],"awaiting_confirmation")
        prepare.assert_not_called()
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_upstream_unavailable","offline")
        with self.assertRaises(Rejected):b.snapshot()
        self.assertEqual(b.reset_login(prepare)["state"],"login_ready")
        prepare.assert_called_once()
        self.assertEqual(b.account,"U123")
        self.assertFalse(b.submitted)

    def test_explicit_relogin_prepares_clean_runtime_after_sdk_close(self):
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        b.lost_since=b.clock()
        broker.history_identity.return_value=None
        bridge.status.side_effect=[response("window_starting"),response("login_ready")]
        fresh,_,_=fixture()
        prepare=Mock(return_value=fresh)
        result=b.reset_login(prepare)
        self.assertTrue(result["can_submit"])
        self.assertTrue(result["relogin_ready"])
        prepare.assert_called_once()
        broker.close.assert_called_once()
        self.assertEqual(b.account,"U123")
        self.assertFalse(b.submitted)

    def test_explicit_relogin_replaces_native_form_when_it_appears(self):
        from rad.tenant import TenantError
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        broker.history_identity.return_value=None
        broker.authenticate.side_effect=TenantError("broker_upstream_unavailable","offline")
        bridge.status.return_value=response("window_starting")
        with self.assertRaises(Rejected):b.verify_login()
        self.assertTrue(b.status()["can_relogin"])
        bridge.status.return_value=response("login_ready")
        fresh,_,_=fixture()
        prepare=Mock(return_value=fresh)
        result=b.reset_login(prepare)
        self.assertTrue(result["can_submit"])
        self.assertTrue(result["relogin_ready"])
        prepare.assert_called_once()
        broker.close.assert_called_once()
        self.assertEqual(b.account,"U123")

    def test_native_relogin_requires_clean_runtime_and_preserves_account_pin(self):
        from rad.tenant import TenantError
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_disconnected","offline")
        bridge.status.return_value=response("login_ready")
        with self.assertRaisesRegex(Rejected,"重新登录"):b.snapshot()
        self.assertEqual(b.status()["state"],"reauth_required")
        self.assertTrue(b.submitted)
        self.assertTrue(b.verified_session)
        broker.close.assert_not_called()
        fresh,new_broker,new_bridge=fixture()
        self.assertEqual(b.reset_login(lambda:fresh)["state"],"login_ready")
        self.assertFalse(b.submitted)
        self.assertFalse(b.verified_session)
        self.assertEqual(b.account,"U123")
        broker.close.assert_called_once()
        with self.assertRaises(Rejected):b.snapshot()
        new_broker.history_identity.return_value=None
        b.login({})
        bridge.login.assert_called_once()
        new_bridge.login.assert_called_once()
        new_broker.history_identity.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):b.snapshot()
        new_broker.history_identity.return_value="U123"
        self.assertTrue(b.snapshot()["authenticated"])

    def test_leases_capacity_expiry_quarantine(self):
        now=[0];a=Mock(side_effect=lambda:fixture()[0]);b=Mock(side_effect=lambda:fixture()[0])
        release_a=Mock();release_b=Mock()
        pool=TenantPool([Slot("a",a,release_a),Slot("b",b,release_b)],clock=lambda:now[0],pending_ttl=5)
        x,cx=pool.start();y,cy=pool.start()
        self.assertNotEqual(x,y);self.assertNotEqual(cx,cy)
        with self.assertRaises(Rejected):pool.start()
        with pool.access(x) as first:
            with pool.access(y) as second:self.assertIsNot(first.target,second.target)
        with self.assertRaises(PermissionError):
            with pool.access("forged"):pass
        pool.logout(x);release_a.assert_called_once()
        with self.assertRaises(PermissionError):
            with pool.access(x):pass
        z,_=pool.start()
        self.assertNotIn(z,(x,y));self.assertEqual(a.call_count,2)
        release_b.side_effect=OSError()
        now[0]=6;pool.reap()
        self.assertTrue(pool.slots[1].quarantined)
        self.assertFalse(pool.leases)
        self.assertFalse(pool.slots[0].occupied)
        pool.logout("unknown")
        with self.assertRaises(ValueError):TenantPool([])
        with self.assertRaises(ValueError):TenantPool([Slot("a",a,release_a),Slot("a",b,release_b)])
    def test_reset_failure_rate_and_reaper(self):
        now=[0];release=Mock(side_effect=OSError())
        pool=TenantPool([Slot("a",Mock(side_effect=OSError()),release)],clock=lambda:now[0])
        with self.assertRaises(Rejected):pool.start()
        self.assertTrue(pool.slots[0].quarantined)
        with self.assertRaises(Rejected):pool.start()
        pool=TenantPool([Slot("a",lambda:fixture()[0],Mock())],clock=lambda:now[0])
        for _ in range(8):
            token,_=pool.start();pool.logout(token)
        with self.assertRaises(Rejected):pool.start()
        now[0]=61
        token,_=pool.start();pool.logout(token)
        stop=Mock();stop.wait.side_effect=[False,True];pool.worker(stop)
        with patch("rad.tenant.threading.Thread") as thread:
            pool.start_reaper();thread.return_value.start.assert_called_once()
    def test_provision_requires_clean_port_and_native_window(self):
        reset=Mock();factory=Mock(side_effect=lambda bound:SimpleNamespace(engine=SimpleNamespace(broker=bound)))
        with patch("rad.tenant.GatewayLogin") as bridge,patch("rad.tenant.port_closed",return_value=True):
            bridge.return_value.status.return_value=response("login_ready")
            slot=provision_slot("a",4101,"/run/test.sock",reset,factory)
            target=slot.prepare()
            self.assertFalse(target.engine.broker.submitted)
            slot.release()
            self.assertEqual(reset.call.call_args_list[0].args,("prepare","a"))
            self.assertEqual(reset.call.call_args_list[-1].args,("release","a"))
            target=slot.ensure_ready()
            self.assertFalse(target.engine.broker.submitted)
            self.assertEqual(reset.call.call_args.args,("ensure","a"))
        with patch("rad.tenant.port_closed",return_value=False):
            with self.assertRaises(RuntimeError):slot.prepare()
        with patch("rad.tenant.port_closed",return_value=True),patch("rad.tenant.GatewayLogin") as bridge:
            bridge.return_value.status.return_value=response("window_starting")
            now=[0]
            slot=provision_slot("a",4101,"/run/test.sock",reset,factory,lambda:now[0],lambda _:now.__setitem__(0,50))
            with self.assertRaises(RuntimeError):slot.prepare()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",0));port=listener.getsockname()[1];listener.listen()
            self.assertFalse(port_closed(port))
        self.assertTrue(port_closed(port))
        with patch("rad.tenant.socket.socket") as sock:
            channel=sock.return_value.__enter__.return_value;channel.recv.return_value=b"ok\n"
            ResetClient().call("prepare","a")
            channel.sendall.assert_called_once_with(b"prepare a\n")
            channel.recv.return_value=b"no\n"
            with self.assertRaises(RuntimeError):ResetClient().call("release","a")
        with self.assertRaises(ValueError):ResetClient().call("bad","a")
    def test_native_readiness_must_remain_stable(self):
        reset=Mock()
        factory=Mock(side_effect=lambda bound:SimpleNamespace(engine=SimpleNamespace(broker=bound)))
        now=[0.]
        with patch("rad.tenant.GatewayLogin") as bridge,patch("rad.tenant.port_closed",return_value=True):
            states=iter(["login_ready","window_starting","login_ready"])
            bridge.return_value.status.side_effect=lambda:response(next(states,"login_ready"))
            slot=provision_slot("a",4101,"/run/test.sock",reset,factory,lambda:now[0],lambda duration:now.__setitem__(0,now[0]+duration))
            slot.prepare()
            self.assertEqual(now[0],1.5)
            self.assertEqual(bridge.return_value.status.call_count,7)

    def test_unknown_cookie_does_not_block_on_active_broker_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool=ResidentPool([Slot("primary",lambda:fixture()[0],Mock())],Path(tmp)/"resident.json")
            completed=threading.Event()
            def probe():
                try:
                    with pool.access("unknown"):pass
                except PermissionError:completed.set()
            with pool.lock:
                worker=threading.Thread(target=probe)
                worker.start()
                self.assertTrue(completed.wait(30))
            worker.join(30)
            self.assertFalse(worker.is_alive())

    def test_resident_start_does_not_wait_for_slow_warm(self):
        from rad.tenant import TenantError
        with tempfile.TemporaryDirectory() as tmp:
            entered=threading.Event();finish=threading.Event()
            def ensure():
                entered.set()
                if not finish.wait(30):raise RuntimeError("test blocked")
                return fixture()[0]
            pool=ResidentPool([Slot("primary",Mock(),Mock(),ensure_ready=ensure)],Path(tmp)/"resident.json")
            worker=threading.Thread(target=pool.warm);worker.start()
            try:
                self.assertTrue(entered.wait(30))
                self.assertTrue(pool.lock.acquire(timeout=.2))
                pool.lock.release()
                with self.assertRaises(TenantError) as error:pool.start(reauthenticated=True)
                self.assertEqual(error.exception.code,"tenant_starting")
                pool.warm()
            finally:finish.set();worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertIsNotNone(pool.warmed)
    def test_resident_rewarm_waits_for_revoked_requests_and_native_release(self):
        from rad.tenant import TenantError
        with tempfile.TemporaryDirectory() as folder:
            prepare=Mock(side_effect=lambda:fixture()[0])
            entered=threading.Event();finish=threading.Event()
            def release():
                entered.set()
                if not finish.wait(5):raise RuntimeError("test release blocked")
            slot=Slot("primary",prepare,Mock(side_effect=release))
            pool=ResidentPool([slot],Path(folder)/"resident.json")
            pool.warm();old,_=pool.start()
            reading=threading.Event();drain=threading.Event()
            def active_request():
                with pool.access(old):
                    reading.set()
                    if not drain.wait(5):raise RuntimeError("test request blocked")
            worker=threading.Thread(target=active_request);worker.start()
            try:
                self.assertTrue(reading.wait(5))
                pool.logout(old)
                with self.assertRaises(PermissionError):
                    with pool.access(old):pass
                pool.warm();prepare.assert_called_once();slot.release.assert_not_called()
                self.assertIsNone(pool.warmed);self.assertTrue(slot.occupied)
                with self.assertRaises(TenantError) as error:pool.start()
                self.assertEqual(error.exception.code,"tenant_starting")
                drain.set();self.assertTrue(entered.wait(5))
                pool.warm();prepare.assert_called_once()
                self.assertIsNone(pool.warmed);self.assertTrue(slot.occupied)
            finally:
                drain.set();finish.set();worker.join(5)
            self.assertFalse(worker.is_alive())
            slot.release.assert_called_once();self.assertFalse(slot.occupied)
            pool.warm();self.assertEqual(prepare.call_count,2)
            new,_=pool.start();self.assertNotEqual(new,old)

    def test_expired_parked_gateway_waits_for_old_request_before_rewarm(self):
        with tempfile.TemporaryDirectory() as folder:
            now=[1000];prepare=Mock(side_effect=lambda:fixture()[0]);release=Mock()
            pool=ResidentPool([Slot("primary",prepare,release)],Path(folder)/"resident.json",
                              clock=lambda:now[0],wall=lambda:now[0])
            pool.warm();token,_=pool.start()
            with pool.access(token) as lease:
                lease.target.engine.broker.login({});lease.target.engine.broker.snapshot()
                self.assertTrue(pool.lock_session(token))
                now[0]+=pool.cookie_age+1
                stop=Mock();stop.is_set.side_effect=[False,True]
                pool.worker(stop)
                self.assertIsNone(pool.parked);self.assertFalse(pool.state.exists())
                self.assertTrue(lease.releasing);release.assert_not_called()
                pool.warm();prepare.assert_called_once()
            release.assert_called_once();pool.warm()
            self.assertEqual(prepare.call_count,2)

    def test_idle_live_permission_is_checked_before_dashboard_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            now=[1000]
            target,broker,bridge=fixture()
            pool=ResidentPool([Slot("primary",lambda:target,Mock())],Path(folder)/"resident.json",
                              clock=lambda:now[0],wall=lambda:now[0])
            pool.warm();token,_=pool.start()
            with pool.access(token) as lease:
                bound=lease.target.engine.broker
                bound.login({});bound.snapshot()
            sequence=[]
            probe=Mock(ongoing=False)
            probe.apply_permission.side_effect=lambda _:sequence.append("permission") or True
            def fail_dashboard():
                sequence.append("dashboard")
                raise Rejected("Synthetic account download timeout")
            bound.snapshot=Mock(side_effect=fail_dashboard)
            pool.live_dry_run=probe
            now[0]+=31
            stop=Mock();stop.is_set.side_effect=[False,True]
            pool.worker(stop)
            self.assertEqual(sequence,["permission","dashboard"])
            probe.apply_permission.assert_called_once_with(bound)
            probe.run.assert_not_called()

    def test_resident_warm_is_nondestructive_and_retries_after_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            now=[0]
            prepare=Mock();release=Mock()
            ensure=Mock(side_effect=[RuntimeError("not ready"),fixture()[0]])
            pool=ResidentPool([Slot("primary",prepare,release,ensure_ready=ensure)],Path(tmp)/"resident.json",clock=lambda:now[0])
            pool.warm();self.assertIsNone(pool.warmed)
            for second in (1,15,59):
                now[0]=second;pool.warm()
            ensure.assert_called_once()
            now[0]=60;pool.warm()
            self.assertIsNotNone(pool.warmed)
            self.assertEqual(ensure.call_count,2)
            prepare.assert_not_called();release.assert_not_called()
    def test_resident_prewarm_and_restore_after_web_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)/"resident.json";now=[1000]
            prepare=Mock(side_effect=lambda:fixture()[0]);release=Mock()
            def resume(account):
                target,_,_=fixture()
                target.engine.broker.account=account;target.engine.broker.submitted=True;target.engine.broker.resident=True
                return target
            slot=Slot("primary",prepare,release,resume=Mock(side_effect=resume))
            pool=ResidentPool([slot],state,clock=lambda:now[0],wall=lambda:now[0])
            pool.warm();prepare.assert_called_once()
            token,csrf=pool.start()
            self.assertFalse(state.exists())
            with pool.access(token) as lease:
                lease.target.engine.broker.login({})
                lease.target.engine.broker.snapshot()
            self.assertTrue(state.exists());self.assertNotIn(token,state.read_text())
            now[0]+=86400;pool.reap()
            with pool.access(token) as lease:self.assertEqual(lease.csrf,csrf)
            with self.assertRaises(Rejected):pool.start()
            restored=ResidentPool([Slot("primary",prepare,release,resume=slot.resume)],state,clock=lambda:now[0],wall=lambda:now[0])
            restored.warm();slot.resume.assert_called_once_with("U123")
            prepare.assert_called_once()
            with restored.access(token) as lease:self.assertEqual(lease.target.engine.broker.account,"U123")
            with self.assertRaises(PermissionError):
                with restored.access("forged"):pass
            restored.logout(token);self.assertFalse(state.exists())
            release.assert_called_once()
            restored.warm();self.assertEqual(prepare.call_count,2)
            pending,_=restored.start();now[0]+=301;restored.reap()
            with self.assertRaises(PermissionError):
                with restored.access(pending):pass
            stop=Mock();stop.is_set.side_effect=[False,True];stop.wait.return_value=True
            restored.worker(stop)
            self.assertIsNotNone(restored.warmed)
    def test_account_flex_isolation_and_migration(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);store=PrivateHistory(root/"history");legacy=FlexSync(root/"legacy.json",store)
            legacy.configure("U123","synthetic-token","11")
            registry=AccountFlex(root/"accounts",store,legacy=legacy.path)
            self.assertEqual(registry.status("U123")["status"],"configured")
            self.assertEqual(registry.status("U999")["status"],"not_configured")
            registry.configure("U999","another-token","22")
            self.assertNotEqual(registry.path("U123"),registry.path("U999"))
            registry.disable("U123")
            registry=AccountFlex(root/"accounts",store,legacy=legacy.path)
            self.assertEqual(registry.status("U123")["status"],"not_configured")
            self.assertEqual(registry.status("U999")["status"],"configured")
            registry.disable("U123")
            with self.assertRaises(Rejected):registry.path("../bad")
            stop=Mock();stop.is_set.side_effect=[False,True];stop.wait.return_value=True
            registry.jobs["U999"].run_once=Mock(side_effect=OSError())
            registry.worker(stop)
            with patch("rad.tenant_flex.threading.Thread") as thread:
                registry.start();thread.return_value.start.assert_called_once()


class ResidentLockTests(unittest.TestCase):
    def test_locked_owner_requires_fresh_proof_and_rotates_session_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)/"resident.json";now=[1000]
            prepare=Mock(side_effect=lambda:fixture()[0]);release=Mock()
            def resume(account):
                target,_,_=fixture()
                bound=target.engine.broker;bound.account=account;bound.submitted=True;bound.resident=True;bound.verified_session=True
                return target
            slot=Slot("primary",prepare,release,resume=Mock(side_effect=resume))
            pool=ResidentPool([slot],state,clock=lambda:now[0],wall=lambda:now[0])
            pool.warm();old,csrf=pool.start()
            with pool.access(old) as lease:
                lease.target.engine.broker.login({});lease.target.engine.broker.snapshot()
                self.assertTrue(pool.lock_session(old))
            self.assertTrue(json.loads(state.read_text())["locked"])
            self.assertNotIn("key",json.loads(state.read_text()))
            release.assert_not_called()
            with self.assertRaises(PermissionError):
                with pool.access(old):pass
            with self.assertRaises(Rejected):pool.start()
            restored=ResidentPool([Slot("primary",prepare,release,resume=slot.resume)],state,clock=lambda:now[0],wall=lambda:now[0])
            restored.warm();prepare.assert_called_once()
            with self.assertRaises(Rejected):restored.start()
            new,new_csrf=restored.start(reauthenticated=True)
            self.assertNotEqual(old,new);self.assertNotEqual(csrf,new_csrf)
            with restored.access(new) as lease:self.assertEqual(lease.target.engine.broker.account,"U123")
            with self.assertRaises(PermissionError):
                with restored.access(old):pass
            restored.logout(new);release.assert_called_once()
            self.assertFalse(state.exists())

    def test_pending_and_expired_parked_sessions_cannot_be_reclaimed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)/"resident.json";now=[1000]
            prepare=Mock(side_effect=lambda:fixture()[0]);release=Mock()
            pool=ResidentPool([Slot("primary",prepare,release)],state,clock=lambda:now[0],wall=lambda:now[0])
            pool.warm();pending,_=pool.start()
            self.assertFalse(pool.lock_session(pending))
            release.assert_called_once()
            with self.assertRaises(PermissionError):pool.lock_session(pending)
            pool.warm();token,_=pool.start()
            with pool.access(token) as lease:
                lease.target.engine.broker.login({});lease.target.engine.broker.snapshot()
                self.assertTrue(pool.lock_session(token))
            now[0]+=pool.cookie_age+1
            with self.assertRaises(Rejected):pool.start(reauthenticated=True)
            stop=Mock();stop.is_set.side_effect=[False,True]
            pool.worker(stop)
            self.assertIsNone(pool.parked)
            self.assertFalse(state.exists())
            self.assertEqual(release.call_count,2)



class ResidentOwnerRecoveryTests(unittest.TestCase):
    def make_pool(self,state):
        prepare=Mock(side_effect=lambda:fixture()[0]);release=Mock()
        def resume(account):
            target,_,_=fixture();bound=target.engine.broker
            bound.account=account;bound.submitted=True;bound.resident=True;bound.verified_session=True
            return target
        slot=Slot("primary",prepare,release,resume=Mock(side_effect=resume))
        pool=ResidentPool([slot],state,clock=lambda:1000,wall=lambda:1000)
        pool.warm();token,csrf=pool.start()
        return pool,slot,token,csrf

    def test_new_owner_proof_rotates_live_lease_and_survives_web_restart_without_gateway_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)/"resident.json"
            pool,slot,old,old_csrf=self.make_pool(state)
            with pool.access(old) as lease:
                target=lease.target;bound=target.engine.broker
                bound.login({});bound.snapshot()
            with self.assertRaises(Rejected) as denied:pool.start()
            self.assertEqual(denied.exception.code,"tenant_capacity")
            with pool.access(old) as current:self.assertIs(current.target,target)
            new,csrf=pool.start(reauthenticated=True)
            self.assertNotEqual(new,old);self.assertNotEqual(csrf,old_csrf)
            with self.assertRaises(PermissionError):
                with pool.access(old):pass
            with pool.access(new) as current:
                self.assertIs(current.target,target);self.assertEqual(current.csrf,csrf)
                self.assertEqual(current.target.engine.broker.account,"U123")
            saved=json.loads(state.read_text())
            self.assertEqual(saved["key"],pool.key(new));self.assertEqual(saved["csrf"],csrf)
            self.assertNotIn(new,state.read_text());self.assertNotIn(old,state.read_text())
            restored=ResidentPool([slot],state,clock=lambda:1000,wall=lambda:1000)
            restored.warm()
            with restored.access(new) as current:self.assertEqual(current.target.engine.broker.account,"U123")
            with self.assertRaises(PermissionError):
                with restored.access(old):pass
            slot.prepare.assert_called_once();slot.release.assert_not_called()
            bound.broker.close.assert_not_called()

    def test_owner_can_recover_pending_login_without_persisting_an_unverified_account(self):
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)/"resident.json"
            pool,slot,old,_=self.make_pool(state)
            target=next(iter(pool.leases.values())).target
            new,_=pool.start(reauthenticated=True)
            self.assertFalse(state.exists())
            with self.assertRaises(PermissionError):
                with pool.access(old):pass
            with pool.access(new) as lease:
                self.assertIs(lease.target,target);self.assertIsNone(lease.target.engine.broker.account)
            slot.prepare.assert_called_once();slot.release.assert_not_called()

    def test_failed_state_write_preserves_old_ownership_and_csrf(self):
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)/"resident.json"
            pool,slot,old,csrf=self.make_pool(state)
            with pool.access(old) as lease:
                lease.target.engine.broker.login({});lease.target.engine.broker.snapshot()
            saved=state.read_bytes()
            with patch("rad.tenant.atomic_json",side_effect=OSError("synthetic write failure")):
                with self.assertRaises(OSError):pool.start(reauthenticated=True)
            self.assertEqual(state.read_bytes(),saved);self.assertEqual(list(pool.leases),[pool.key(old)])
            with pool.access(old) as current:self.assertEqual(current.csrf,csrf)
            slot.release.assert_not_called();slot.prepare.assert_called_once()

    def test_ambiguous_resident_ownership_is_not_reassigned(self):
        with tempfile.TemporaryDirectory() as folder:
            pool,slot,old,_=self.make_pool(Path(folder)/"resident.json")
            lease=next(iter(pool.leases.values()));pool.leases["unexpected"]=lease
            with self.assertRaises(Rejected) as denied:pool.start(reauthenticated=True)
            self.assertEqual(denied.exception.code,"tenant_unavailable")
            self.assertIs(pool.leases[pool.key(old)],lease)
            slot.release.assert_not_called()

class AttendedRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now=100
        target,self.broker,self.bridge=fixture()
        self.bound=target.engine.broker
        self.bound.resident=True
        self.bound.clock=lambda:self.now
        self.broker.history_identity.return_value=None
        fresh,self.replacement,self.new_bridge=fixture()
        self.replacement.history_identity.return_value=None
        self.prepare=Mock(return_value=fresh)
    def connect(self):
        self.bound.login({})
        self.broker.history_identity.return_value="U123"
        self.bound.snapshot()
        self.bridge.status.return_value=response("awaiting_confirmation")
    def test_stalled_first_login_deadline_and_clean_retry_with_no_replay(self):
        from rad.tenant import TenantError
        b=self.bound
        self.assertEqual(b.login({})["retry_in"],15)
        self.broker.authenticate.side_effect=TenantError("handshake_timeout","pending")
        self.bridge.status.return_value=response("window_starting")
        with self.assertRaises(Rejected):b.verify_login()
        self.now+=14
        self.assertEqual(b.status()["expires_in"],76)
        self.assertEqual(b.login({})["retry_in"],1)
        with self.assertRaises(Rejected):b.reset_login(self.prepare)
        self.now+=1
        self.assertEqual(b.status()["retry_in"],0)
        self.now+=80
        self.assertEqual(b.login_info()["expires_in"],0)
        self.prepare.assert_not_called()
        self.bridge.login.assert_called_once()
        self.broker.close.assert_not_called()
        self.bridge.status.return_value=response("login_ready")
        self.assertTrue(b.reset_login(self.prepare)["can_submit"])
        self.assertFalse(b.login_info()["broker_pending"])
        self.prepare.assert_called_once()
        self.new_bridge.login.assert_not_called()
        with self.assertRaises(Rejected):b.reset_login(self.prepare)
        with self.assertRaises(Rejected):b.verify_login()
        b.login({});self.replacement.authenticate.return_value="U123"
        self.assertTrue(b.verify_login()["identity_verified"])
        self.assertFalse(b.login_info()["broker_pending"])
        self.new_bridge.login.assert_called_once()

    def test_recovery_submission_is_atomic_and_does_not_replay(self):
        self.connect(); b=self.bound
        self.broker.history_identity.return_value=None
        self.broker.snapshot.side_effect=Rejected("offline")
        with self.assertRaises(Rejected):b.snapshot()
        request={"attempt_id":"a"*36,"username":"mock-user","password":"mock-pass","paper":False}
        with self.assertRaises(Rejected):b.recover_and_login(self.prepare,{**request,"password":""})
        self.prepare.assert_not_called()
        result=b.recover_and_login(self.prepare,request)
        self.assertTrue(result["broker_pending"])
        self.prepare.assert_called_once()
        self.new_bridge.login.assert_called_once_with(request)
        self.now+=30
        b.recover_and_login(self.prepare,request)
        self.prepare.assert_called_once()
        self.new_bridge.login.assert_called_once_with(request)
        self.assertEqual(b.account,"U123")

    def test_recovery_submission_does_not_forward_if_session_recovers(self):
        self.connect(); b=self.bound
        self.broker.snapshot.return_value={"authenticated":False}
        with self.assertRaises(Rejected):b.snapshot()
        self.broker.snapshot.return_value={"authenticated":True}
        result=b.recover_and_login(self.prepare,{"attempt_id":"b"*36,"username":"mock-user","password":"mock-pass"})
        self.assertTrue(result["check_session"])
        self.prepare.assert_not_called()
        self.new_bridge.login.assert_not_called()

    def test_paper_sdk_timeout_and_returned_form_requires_explicit_recovery(self):
        from rad.tenant import TenantError
        b=self.bound
        b.login({"paper":True})
        self.broker.authenticate.side_effect=TenantError("handshake_timeout","pending")
        self.bridge.status.return_value=response("login_ready")
        with self.assertRaises(Rejected):b.verify_login()
        self.now+=10
        self.assertEqual(b.status()["state"],"awaiting_confirmation")
        self.now+=15
        self.assertEqual(b.status()["state"],"reauth_required")
        self.assertIn("返回登录窗口",b.status()["message"])
        self.bridge.login.assert_called_once()
        self.prepare.assert_not_called()
        self.broker.close.assert_not_called()
        self.assertTrue(b.reset_login(self.prepare)["can_submit"])
        self.prepare.assert_called_once()
        self.new_bridge.login.assert_not_called()

    def test_paper_returned_form_cannot_block_an_already_verified_sdk_identity(self):
        from rad.tenant import TenantError
        b=self.bound
        b.login({"paper":True})
        self.broker.authenticate.side_effect=TenantError("handshake_timeout","pending")
        with self.assertRaises(Rejected):b.verify_login()
        self.now+=45
        self.broker.history_identity.return_value="DU123"
        self.bridge.status.return_value=response("login_ready")
        self.assertEqual(b.status()["state"],"awaiting_confirmation")
        self.broker.authenticate.side_effect=None
        self.broker.authenticate.return_value="DU123"
        self.assertTrue(b.verify_login()["identity_verified"])
        self.bridge.login.assert_called_once()
        self.prepare.assert_not_called()
    def test_busy_window_without_submit_never_claims_phone_challenge(self):
        b=self.bound
        self.bridge.status.return_value=response("awaiting_confirmation")
        self.bridge.login.return_value={**response("awaiting_confirmation"),"submitted":False}
        result=b.login({})
        self.assertFalse(result["submitted"])
        self.assertFalse(b.submitted)
        self.assertEqual(b.status()["state"],"window_starting")
        self.assertFalse(b.status()["can_relogin"])
        with self.assertRaises(Rejected):b.verify_login()
        with self.assertRaises(Rejected):b.reset_login(self.prepare)
        self.now+=15
        self.assertTrue(b.status()["can_relogin"])
        self.assertTrue(b.reset_login(self.prepare)["can_submit"])
        self.assertIsNone(b.account)
        self.broker.authenticate.assert_not_called()
        self.new_bridge.login.assert_not_called()
        self.new_bridge.status.return_value=response("unavailable")
        self.assertFalse(b.status()["can_relogin"])
        self.new_bridge.status.return_value=response("login_ready")
        self.assertTrue(b.status()["can_submit"])

    def test_stale_identity_cannot_mask_loss_or_override_account_pin(self):
        self.connect();b=self.bound
        self.broker.snapshot.side_effect=Rejected("stale")
        with self.assertRaises(Rejected):b.snapshot()
        self.now+=65
        self.assertEqual(b.login_info()["recovery_seconds"],65)
        self.assertIsNone(b.history_identity())
        self.assertTrue(b.status()["can_relogin"])
        with self.assertRaises(Rejected):b.verify_login()
        self.broker.authenticate.assert_not_called()
        self.broker.history_identity.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):b.reset_login(self.prepare)
        self.prepare.assert_not_called()
        self.broker.history_identity.return_value="U123"
        self.assertTrue(b.reset_login(self.prepare)["can_submit"])
        self.assertEqual(b.account,"U123")
        b.login({})
        self.replacement.authenticate.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):b.verify_login()
        self.assertIsNone(b.history_identity())
        self.now+=16
        self.replacement.history_identity.return_value="U123"
        self.assertTrue(b.reset_login(self.prepare)["check_session"])
        self.assertTrue(b.snapshot()["authenticated"])
        self.assertEqual(b.history_identity(),"U123")
        self.prepare.assert_called_once()

    def test_actual_recovery_beats_reset_and_clears_the_outage(self):
        self.connect();b=self.bound
        self.assertTrue(b.status()["check_session"])
        for via in ("ready","reset"):
            self.broker.snapshot.return_value={"authenticated":False}
            with self.assertRaises(Rejected):b.snapshot()
            self.broker.snapshot.return_value={"authenticated":True}
            if via=="ready":self.assertTrue(b.verify_login()["identity_verified"])
            else:self.assertTrue(b.reset_login(self.prepare)["check_session"])
            self.assertIsNone(b.lost_since)
            self.assertFalse(b.login_info()["broker_pending"])
        self.prepare.assert_not_called()
        self.broker.close.assert_not_called()

    def test_native_rejection_and_failed_preparation_leave_manual_exit(self):
        b=self.bound
        self.bridge.login.return_value=response("uncertain")
        self.assertTrue(b.login({})["uncertain"])
        self.bridge.status.return_value=response("login_rejected")
        self.assertTrue(b.status()["can_submit"])
        self.assertFalse(b.login_info()["broker_pending"])
        with self.assertRaises(Rejected):b.snapshot()
        b.login({})
        self.now+=20
        self.bridge.status.return_value=response("unavailable")
        with self.assertRaisesRegex(Rejected,"重置失败"):b.reset_login(Mock(side_effect=OSError()))
        self.assertEqual(b.status()["state"],"reauth_required")
        with self.assertRaises(Rejected):b.login({})
        self.assertTrue(b.reset_login(self.prepare)["can_submit"])
        self.new_bridge.login.assert_not_called()

    def test_pending_retry_is_resident_only(self):
        b=self.bound
        b.login({})
        self.now+=100
        b.resident=False
        with self.assertRaises(Rejected):b.reset_login(self.prepare)
        self.prepare.assert_not_called()

class FastIdentityTests(unittest.TestCase):
    def test_identity_precedes_full_account_download_and_requires_own_login(self):
        target,broker,bridge=fixture();bound=target.engine.broker
        with self.assertRaises(Rejected):bound.verify_login()
        broker.authenticate.assert_not_called()
        bound.login({})
        broker.authenticate.return_value=None
        with self.assertRaises(Rejected):bound.verify_login()
        broker.authenticate.return_value="U123"
        self.assertEqual(bound.verify_login(),{"identity_verified":True})
        broker.snapshot.assert_not_called()
        self.assertEqual(bound.account,"U123")
        broker.authenticate.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):bound.verify_login()
        bound.reauth_required=True
        with self.assertRaises(Rejected):bound.verify_login()
