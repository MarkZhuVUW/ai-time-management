import json
import os
import tempfile
import unittest
from pathlib import Path
from rad.live_api_approval import claim_live_api_approval, CONFIRMATION

class LiveApprovalTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"approval.json"
        self.revision="a"*40
        self.value={"account":"U123","revision":self.revision,
                    "expires":1100,"confirmation":CONFIRMATION}
    def write(self,value=None):
        self.path.write_text(json.dumps(value if value is not None else self.value))
        self.path.chmod(0o600)
    def test_exact_live_approval_consumed_once(self):
        self.write()
        self.assertTrue(claim_live_api_approval(self.path,self.revision,"U123",1000))
        self.assertFalse(self.path.exists())
        self.assertFalse(claim_live_api_approval(self.path,self.revision,"U123",1000))
    def test_paper_wrong_identity_and_wrong_release_are_never_consumed(self):
        self.write()
        for account,revision in (("DU123",self.revision),("U999",self.revision),("U123","b"*40)):
            self.assertFalse(claim_live_api_approval(self.path,revision,account,1000))
        self.assertTrue(self.path.exists())
    def test_stale_malformed_or_insecure_and_symbolic_link_fail_closed(self):
        for data in ({**self.value,"expires":999}, {**self.value,"expires":4000},
                     {**self.value,"confirmation":"unknown"}, {**self.value,"extra":True}):
            self.write(data)
            self.assertFalse(claim_live_api_approval(self.path,self.revision,"U123",1000))
        self.write();self.path.chmod(0o644)
        self.assertFalse(claim_live_api_approval(self.path,self.revision,"U123",1000))
        self.path.unlink()
        target=self.path.with_name("target.json");target.write_text(json.dumps(self.value));target.chmod(0o600)
        self.path.symlink_to(target)
        self.assertFalse(claim_live_api_approval(self.path,self.revision,"U123",1000))
        self.assertTrue(target.exists())
