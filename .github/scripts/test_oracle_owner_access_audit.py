import base64
import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from oracle_owner_access_audit import REMOTE


class OwnerAuditTests(unittest.TestCase):
    def setUp(self):
        self.ns={"__name__":"remote_test"}
        exec(compile(REMOTE,"audit","exec"),self.ns)
        self.expected={"operator":"owner","ci":"machine","arm":"10.0.0.2"}

    def test_never_treats_machine_key_as_human_shell_key(self):
        p=self.ns["permitted"]
        self.assertTrue(p("ubuntu","owner","",self.expected))
        self.assertFalse(p("ubuntu","machine","",self.expected))
        self.assertFalse(p("root","owner","",self.expected))
        self.assertFalse(p("unexpected","owner","",self.expected))

    def test_machine_keys_must_remain_restricted(self):
        p=self.ns["permitted"]
        self.assertTrue(p("rad-deploy","machine","restrict,command=sudo -n /usr/local/sbin/rad-trader-deploy",self.expected))
        self.assertFalse(p("rad-deploy","machine","restrict,port-forwarding,command=sudo -n /usr/local/sbin/rad-trader-deploy",self.expected))
        self.assertFalse(p("rad-jump","machine","restrict,port-forwarding",self.expected))
        self.assertFalse(p("rad-jump","machine","restrict,port-forwarding,permitopen=10.0.0.2:22",self.expected,"/bin/bash"))
        self.assertTrue(p("rad-jump","machine","restrict,port-forwarding,permitopen=10.0.0.2:22",self.expected,"/usr/sbin/nologin"))
        self.assertFalse(p("rad-jump","machine","restrict,port-forwarding,permitopen=10.0.0.2:22,permitopen=*:22",self.expected,"/usr/sbin/nologin"))

    def test_https_checker_only_exact_authorized_key_and_guarded_relay(self):
        p=self.ns["permitted"]
        opts="restrict,command=/usr/bin/python3 -I /usr/local/libexec/rad-trader-https-relay.py"
        enabled={**self.expected,"allow_check":True}
        self.assertTrue(p("rad-check","machine",opts,enabled,check_guarded=True))
        self.assertFalse(p("rad-check","machine",opts,self.expected,check_guarded=True))
        self.assertFalse(p("rad-check","machine",opts,enabled,check_guarded=False))
        self.assertFalse(p("rad-check","other",opts,enabled,check_guarded=True))
        self.assertFalse(p("rad-check","machine",opts+",port-forwarding",enabled,check_guarded=True))
        self.assertFalse(p("rad-check","machine","restrict,command=/bin/sh",enabled,check_guarded=True))

    def test_key_fingerprint_parsing_does_not_return_key_material(self):
        fake=base64.b64encode(b"fixture").decode()
        rows=list(self.ns["keys"]('restrict,command="/bin/example arg" ssh-ed25519 '+fake+' test'))
        self.assertEqual(rows,[(hashlib.sha256(b"fixture").hexdigest(),"restrict,command=/bin/example arg")])


    def test_root_recovery_entry_only_ignored_if_ssh_really_disables_root(self):
        with TemporaryDirectory() as tmp:
            home=Path(tmp)
            accounts=[]
            for role,data in (("root",b"root"),("ubuntu",b"owner")):
                folder=home/role/".ssh"
                folder.mkdir(parents=True)
                (folder/"authorized_keys").write_text("ssh-ed25519 "+base64.b64encode(data).decode())
                accounts.append(SimpleNamespace(pw_dir=str(home/role),pw_name=role,pw_shell="/bin/bash"))
            group=SimpleNamespace(gr_mem=["ubuntu"])
            fake=("passwordauthentication no\nkbdinteractiveauthentication no\n"
                  "hostbasedauthentication no\nauthorizedkeysfile .ssh/authorized_keys\n")
            params={"operator":hashlib.sha256(b"owner").hexdigest(),"ci":"ci","arm":"10.0.0.2"}
            with patch.object(self.ns["pwd"],"getpwall",return_value=accounts), \
                 patch.object(self.ns["grp"],"getgrnam",return_value=group), \
                 patch.object(self.ns["subprocess"],"check_output",side_effect=[
                    fake+"permitrootlogin prohibit-password",fake+"permitrootlogin no"]):
                self.assertEqual(self.ns["audit"](params),102)
                self.assertEqual(self.ns["audit"](params),0)

    def test_matched_jump_policy_denies_shell_and_limits_forwarding(self):
        guarded=self.ns["jump_guarded"]
        opts=self.ns["jump_settings"](self.expected)
        self.assertEqual(opts["permitopen"],"10.0.0.2:22")
        self.assertEqual(opts["maxsessions"],"0")
        self.assertEqual(opts["allowtcpforwarding"],"local")
        self.assertEqual(opts["allowstreamlocalforwarding"],"no")
        state=lambda rows: "".join(f"{k} {v}\n" for k,v in rows.items())
        widened={**opts,"allowtcpforwarding":"yes"}
        with patch.object(self.ns["subprocess"],"check_output",side_effect=[state(opts),state(widened)]):
            self.assertTrue(guarded(self.expected))
            self.assertFalse(guarded(self.expected))
        p=self.ns["permitted"]
        self.assertTrue(p("rad-jump","machine","",self.expected,jump_guarded=True))
        self.assertFalse(p("rad-jump","other","",self.expected,jump_guarded=True))
