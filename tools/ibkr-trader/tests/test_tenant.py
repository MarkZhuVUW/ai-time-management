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
        self.assertEqual(b.reset_login(prepare)["state"],"awaiting_confirmation")
        prepare.assert_not_called()
        broker.history_identity.return_value=None
        with self.assertRaises(Rejected):b.snapshot()
        self.assertEqual(b.reset_login(prepare)["state"],"login_ready")
        prepare.assert_called_once()
        self.assertEqual(b.account,"U123")
        self.assertFalse(b.submitted)

    def test_explicit_relogin_rechecks_native_form_after_sdk_close(self):
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        b.lost_since=b.clock()
        broker.history_identity.return_value=None
        bridge.status.side_effect=[response("window_starting"),response("login_ready")]
        prepare=Mock()
        result=b.reset_login(prepare)
        self.assertTrue(result["can_submit"])
        self.assertTrue(result["relogin_ready"])
        prepare.assert_not_called()
        broker.close.assert_called_once()
        self.assertEqual(b.account,"U123")
        self.assertFalse(b.submitted)

    def test_explicit_relogin_reuses_native_form_when_it_appears(self):
        from rad.tenant import TenantError
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        broker.history_identity.return_value=None
        broker.authenticate.side_effect=TenantError("broker_upstream_unavailable","offline")
        bridge.status.return_value=response("window_starting")
        with self.assertRaises(Rejected):b.verify_login()
        self.assertTrue(b.status()["can_relogin"])
        bridge.status.return_value=response("login_ready")
        prepare=Mock()
        result=b.reset_login(prepare)
        self.assertTrue(result["can_submit"])
        self.assertTrue(result["relogin_ready"])
        prepare.assert_not_called()
        broker.close.assert_called_once()
        self.assertEqual(b.account,"U123")

    def test_native_relogin_reuses_gateway_and_preserves_account_pin(self):
        from rad.tenant import TenantError
        target,broker,bridge=fixture();b=target.engine.broker;b.resident=True
        b.login({});b.snapshot()
        broker.history_identity.return_value=None
        broker.snapshot.side_effect=TenantError("broker_disconnected","offline")
        bridge.status.return_value=response("login_ready")
        with self.assertRaisesRegex(Rejected,"重新登录"):b.snapshot()
        self.assertEqual(b.status()["state"],"login_ready")
        self.assertFalse(b.submitted)
        self.assertFalse(b.verified_session)
        self.assertEqual(b.account,"U123")
        broker.close.assert_called_once()
        with self.assertRaises(Rejected):b.snapshot()
        b.login({});broker.snapshot.side_effect=None
        broker.history_identity.return_value="U999"
        with self.assertRaisesRegex(Rejected,"身份发生变化"):b.snapshot()
        broker.history_identity.return_value="U123"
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
                self.assertTrue(completed.wait(1))
            worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_resident_start_does_not_wait_for_slow_warm(self):
        from rad.tenant import TenantError
        with tempfile.TemporaryDirectory() as tmp:
            entered=threading.Event();finish=threading.Event()
            def ensure():
                entered.set()
                if not finish.wait(5):raise RuntimeError("test blocked")
                return fixture()[0]
            pool=ResidentPool([Slot("primary",Mock(),Mock(),ensure_ready=ensure)],Path(tmp)/"resident.json")
            worker=threading.Thread(target=pool.warm);worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(pool.lock.acquire(timeout=.2))
                pool.lock.release()
                with self.assertRaises(TenantError) as error:pool.start(reauthenticated=True)
                self.assertEqual(error.exception.code,"tenant_starting")
                pool.warm()
            finally:finish.set();worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertIsNotNone(pool.warmed)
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
