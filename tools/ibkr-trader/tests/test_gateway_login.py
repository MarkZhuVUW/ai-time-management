import io
import socket
import struct
import threading
import unittest
from unittest.mock import Mock, patch
from rad.gateway_login import GatewayLogin, response
from rad.risk import Rejected

BODY={'attempt_id':'a'*36,'username':'synthetic-user','password':' Bookkeeper1122!$汉😀 '}


class GatewayLoginTests(unittest.TestCase):
    def test_busy_preflight_does_not_claim_submission_or_consume_the_attempt(self):
        login=GatewayLogin()
        with patch.object(login,'exchange',side_effect=[response('awaiting_confirmation'),response('login_ready'),response('awaiting_confirmation')]) as call:
            self.assertIs(login.login(BODY)['submitted'],False)
            call.assert_called_once_with('STATUS')
            self.assertFalse(login.attempts)
            self.assertEqual(login.login(BODY)['state'],'awaiting_confirmation')
            self.assertEqual(call.call_count,3)

    def test_native_pre_submit_return_is_not_a_login_attempt_confirmation(self):
        for state in ("window_starting","unsupported_layout","invalid_request","rate_limited"):
            login=GatewayLogin()
            with patch.object(login,"exchange",side_effect=[response("login_ready"),response(state)]) as call:
                self.assertIs(login.login(BODY)["submitted"],False)
                self.assertIs(login.login(BODY)["submitted"],False)
                self.assertEqual(call.call_count,2)

    def test_explicit_transfer_preserves_password_and_deduplicates_without_storing_credentials(self):
        login=GatewayLogin(clock=lambda:1000)
        with patch.object(login,'exchange',side_effect=[response('login_ready'),response('awaiting_confirmation')]) as call:
            self.assertEqual(login.login(BODY)['state'],'awaiting_confirmation')
            self.assertEqual(login.login({**BODY,'password':'different'})['state'],'awaiting_confirmation')
        self.assertEqual(call.call_count,2)
        self.assertEqual(call.call_args.args,('LOGIN',BODY['attempt_id'],BODY['username'],BODY['password']))
        self.assertNotIn(BODY['username'],repr(login.__dict__))
        self.assertNotIn(BODY['password'],repr(login.__dict__))

    def test_invalid_body_never_contacts_window(self):
        login=GatewayLogin()
        invalid=[{},dict(BODY,extra='value'),dict(BODY,attempt_id='bad'),dict(BODY,attempt_id=None)]
        for name in ('username','password'):
            invalid.extend(dict(BODY,**{name:value}) for value in ('',None,42,'x'*257,'a\nb','a\x00b','a\x7fb','\ud800'))
        with patch.object(login,'exchange') as call:
            for body in invalid:
                with self.subTest(keys=list(body)):
                    with self.assertRaises(Rejected):login.login(body)
            call.assert_not_called()

    def test_unknown_result_and_timeout_are_uncertain_and_never_retried(self):
        for error in (OSError(),ValueError(),UnicodeError()):
            login=GatewayLogin()
            with patch.object(login,'exchange',side_effect=[response('login_ready'),error]) as call:
                self.assertEqual(login.login(BODY)['state'],'uncertain')
                self.assertEqual(login.login(BODY)['state'],'uncertain')
                self.assertEqual(call.call_count,2)

    def test_rate_lock_and_unrecognised_window_fail_closed(self):
        login=GatewayLogin(clock=lambda:1000)
        with patch.object(login,'exchange',return_value=response('unsupported_layout')) as call:
            self.assertFalse(login.login(BODY)['can_submit']);self.assertEqual(call.call_count,1)
        login.lock.acquire()
        with self.assertRaises(Rejected):login.login(BODY)
        login.lock.release()
        with patch.object(login,'exchange',side_effect=lambda *args:response('login_ready' if args==('STATUS',) else 'awaiting_confirmation')) as call:
            for nonce in 'abc':login.login({**BODY,'attempt_id':nonce*36})
            self.assertEqual(login.login({**BODY,'attempt_id':'d'*36})['state'],'rate_limited')
            self.assertEqual(call.call_count,6)
        login.clock=lambda:1400
        with patch.object(login,'exchange',side_effect=[response('login_ready'),response('awaiting_confirmation')]):
            self.assertEqual(login.login(BODY)['state'],'awaiting_confirmation')

    def test_socket_reply_is_bounded_and_fragmentation_is_handled(self):
        for wire,expected in ((struct.pack('>I',11)+b'login_ready','login_ready'),
                              (struct.pack('>I',0),'unavailable'),(struct.pack('>I',1000),'unavailable'),
                              (struct.pack('>I',3)+b'bad','unavailable'),(struct.pack('>I',1)+b'\xff','unavailable'),
                              (b'','unavailable')):
            local,remote=socket.socketpair()
            def send():
                try:
                    count=struct.unpack('>I',GatewayLogin.read(remote,4))[0]
                    GatewayLogin.read(remote,count)
                    for value in wire:remote.sendall(bytes([value]))
                finally:remote.close()
            thread=threading.Thread(target=send);thread.start()
            proxy=Mock(wraps=local);proxy.__enter__=lambda _:proxy;proxy.__exit__=lambda *args:local.close()
            proxy.connect=Mock()
            with patch('rad.gateway_login.socket.socket',return_value=proxy):
                self.assertEqual(GatewayLogin().status()['state'],expected)
            thread.join()

    def test_session_restart_requires_verified_native_readback_and_never_replays_login(self):
        login=GatewayLogin()
        with patch.object(login,"exchange",side_effect=[response("session_restart_pending"),response("session_restart_ready")]) as call, patch("rad.gateway_login.time.sleep"):
            self.assertTrue(login.configure_auto_restart("DU123"))
            self.assertEqual([c.args for c in call.call_args_list],[("SESSION_RESTART","DU123")]*2)
        with patch.object(login,"exchange",side_effect=[response("session_restart_blocked"),response("session_restart_blocked")]) as call:
            self.assertFalse(login.configure_auto_restart("U123"))
            self.assertEqual([c.args for c in call.call_args_list],[("SESSION_RESTART","U123"),("SESSION_RESTART_CANCEL","U123")])
        with patch.object(login,"exchange") as call:
            self.assertFalse(login.configure_auto_restart("invalid"))
            call.assert_not_called()

    def test_paper_native_configuration_is_bounded_and_only_accepts_exact_success(self):
        login=GatewayLogin()
        with patch.object(login,"exchange",side_effect=[response("paper_api_pending"),response("paper_api_ready")]) as call, patch("rad.gateway_login.time.sleep"):
            self.assertTrue(login.configure_paper_api())
            self.assertEqual([c.args for c in call.call_args_list],[("PAPER_API_SETTINGS",)]*2)
        for state in ("invalid_request","paper_api_blocked","login_ready"):
            with patch.object(login,"exchange",return_value=response(state)) as call:
                self.assertFalse(login.configure_paper_api())
                call.assert_called_once()
        with patch.object(login,"exchange",return_value=response("paper_api_pending")) as call, patch("rad.gateway_login.time.sleep"):
            self.assertFalse(login.configure_paper_api())
            self.assertEqual(call.call_count,12)
        with patch.object(login,"exchange",side_effect=OSError("private")):
            self.assertFalse(login.configure_paper_api())
        login.lock.acquire()
        try:
            with patch.object(login,"exchange") as call:
                self.assertFalse(login.configure_paper_api())
                call.assert_not_called()
        finally:login.lock.release()
        with patch("rad.gateway_login.time.monotonic",side_effect=[0,19]):
            self.assertFalse(login.configure_paper_api())

    def test_live_settings_is_exact_account_and_dedicated_protocol(self):
        bridge=GatewayLogin()
        with patch.object(bridge,"exchange",side_effect=[response("live_api_pending"),response("live_api_ready")]) as call, patch("rad.gateway_login.time.sleep"):
            self.assertTrue(bridge.configure_live_manual_api("U123"))
            self.assertEqual([c.args for c in call.call_args_list],[("LIVE_API_SETTINGS","U123")]*2)
        with patch.object(bridge,"exchange") as call:
            for account in ("DU123","DUR123","U123 ",None,"UABC"):
                self.assertFalse(bridge.configure_live_manual_api(account))
            call.assert_not_called()
        with patch.object(bridge,"exchange",return_value=response("paper_api_ready")):
            self.assertFalse(bridge.configure_live_manual_api("U123"))

    def test_unavailable_service_returns_no_details(self):
        with patch('rad.gateway_login.socket.socket',side_effect=OSError('sensitive diagnostic')):
            result=GatewayLogin().status()
        self.assertEqual(result['state'],'unavailable');self.assertNotIn('sensitive',str(result))
