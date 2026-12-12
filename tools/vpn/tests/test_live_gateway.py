"""Policy/accounting failures; real kernel/browser acceptance is a separate lab."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store,Invalid
from control.operations import Operations
from control.metering import Metering
from control.live_gateway import Gateway

KEY=base64.b64encode(bytes(range(1,33))).decode()
CLIENT=base64.b64encode(bytes(range(2,34))).decode()
OTHER=base64.b64encode(bytes(range(3,35))).decode()


class Helper:
    def __init__(self,clock):self.clock=clock;self.nano=0;self.epoch="boot:1";self.peers={};self.broken=False;self.checkpoint=None
    def snapshot(self):
        self.nano+=1000000;stamp=self.clock()*1000000000+self.nano
        return {"ok":True,"server_public_key":KEY,"epoch":self.epoch,"observed":stamp//1000000000,"observed_ns":stamp,
            "allowed_ips":"".join(k+"\t"+p["address"]+"\n" for k,p in self.peers.items()),
            "transfer":"".join(k+"\t"+str(p["rx"])+"\t"+str(p["tx"])+"\n" for k,p in self.peers.items()),
            "handshakes":"".join(k+"\t"+str(p.get("handshake",0))+"\n" for k,p in self.peers.items()),
            **({"watchdog_snapshot":self.checkpoint} if self.checkpoint else {})}
    def __call__(self,d):
        if self.broken:raise OSError("sensitive internal failure must not leak")
        if d["action"]=="snapshot":return self.snapshot()
        if d["action"]=="confirm":self.checkpoint=None;return {"ok":True,"confirmed":True}
        before=self.snapshot();activation=before["observed_ns"]+1
        self.peers={p["public_key"]:self.peers.get(p["public_key"],{"rx":0,"tx":0,"handshake":0})|{"address":p["address"]} for p in d["peers"]}
        return self.snapshot()|{"activation_ns":activation,"previous_snapshot":before}


class LiveGatewayTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.t=1000000
        self.store=Store(Path(temp.name)/"db",lambda:self.t);self.ops=Operations(self.store);self.meter=Metering(self.store)
        self.uid=self.store.add_user({"email":"gateway@fixture.example"})
        self.pid=self.store.add_plan(dict(name="Gateway",price_cents=0,currency="NZD",days=30,quota_gb=1,device_limit=2))
        self.receipt=dict(reference="free-fixture",user_id=self.uid,plan_id=self.pid,amount_cents=0,currency="NZD")
        self.store.record_receipt(self.receipt)
        self.nid=self.ops.add_node(dict(name="Actual fixture",region="lab",endpoint="192.0.2.1:51820",public_key=KEY,capacity=20))
        self.did=self.store.add_device(dict(user_id=self.uid,name="Phone",public_key=CLIENT))
        self.gateway=Gateway(self.store);self.helper=Helper(lambda:self.t);self.gateway.call=self.helper
    def test_apply_measure_readback_and_revoke(self):
        self.assertTrue(self.gateway.tick()["applied"]);self.assertIn(CLIENT,self.helper.peers)
        self.helper.peers[CLIENT].update(rx=120,tx=80,handshake=self.t)
        report=self.gateway.tick();self.assertTrue(report["peers"][0]["connected"])
        self.assertEqual(self.meter.report(self.uid)["gateway_bytes"],200)
        self.store.revoke(self.did);self.assertTrue(self.gateway.tick()["applied"]);self.assertEqual(self.helper.peers,{})
        self.assertEqual(self.meter.report(self.uid)["gateway_bytes"],200)
    def test_actual_quota_exhaustion_removes_peer_and_blocks_config(self):
        self.gateway.tick()
        with self.store.db(True) as c:c.execute("UPDATE plans SET quota_bytes=100")
        self.helper.peers[CLIENT].update(rx=101)
        self.assertTrue(self.gateway.tick()["applied"]);self.assertEqual(self.helper.peers,{})
        with self.assertRaises(Invalid):self.meter.config(self.did,KEY,"192.0.2.1:51820",self.uid)
    def test_reset_is_unknown_and_requires_explicit_operator_review(self):
        self.gateway.tick();self.helper.peers[CLIENT].update(rx=50);self.gateway.tick()
        self.helper.epoch="boot:2";self.helper.peers[CLIENT].update(rx=0)
        self.gateway.tick();self.assertTrue(self.meter.report(self.uid)["usage_uncertain"]);self.assertEqual(self.helper.peers,{})
        with self.assertRaises(Invalid):self.meter.acknowledge_gap(self.uid,False)
        self.meter.acknowledge_gap(self.uid,True);self.gateway.tick()
        report=self.meter.report(self.uid);self.assertFalse(report["usage_uncertain"]);self.assertFalse(report["measurement_complete"])
        self.assertEqual(report["gateway_bytes"],50);self.assertIn(CLIENT,self.helper.peers)
    def test_disappearing_peer_requires_review_without_fabricating_missing_bytes(self):
        self.gateway.tick();self.helper.peers[CLIENT].update(rx=50);self.gateway.tick()
        self.helper.peers.clear();self.helper.epoch="boot:2"
        self.gateway.tick();report=self.meter.report(self.uid)
        self.assertEqual(report["gateway_bytes"],50);self.assertTrue(report["usage_uncertain"]);self.assertEqual(self.helper.peers,{})
        self.meter.acknowledge_gap(self.uid,True);self.gateway.tick()
        self.assertIn(CLIENT,self.helper.peers);self.assertFalse(self.meter.report(self.uid)["measurement_complete"])
    def test_verified_final_watchdog_checkpoint_closes_absent_cursor(self):
        self.gateway.tick();self.helper.peers[CLIENT].update(rx=50);self.gateway.tick()
        self.helper.peers[CLIENT].update(rx=70);self.helper.checkpoint=self.helper.snapshot();self.helper.peers.clear()
        restarted=Gateway(self.store);restarted.call=self.helper
        self.assertTrue(restarted.tick()["applied"]);report=self.meter.report(self.uid)
        self.assertEqual(report["gateway_bytes"],70);self.assertFalse(report["usage_uncertain"]);self.assertTrue(report["measurement_complete"])
    def test_stale_checkpoint_cannot_hide_later_missing_counter_interval(self):
        self.gateway.tick();self.helper.peers[CLIENT].update(rx=50);old=self.helper.snapshot();self.gateway.tick()
        self.helper.peers[CLIENT].update(rx=80);self.gateway.tick()
        self.helper.checkpoint=old;self.helper.peers.clear();self.gateway.tick()
        self.assertEqual(self.meter.report(self.uid)["gateway_bytes"],80)
        self.assertTrue(self.meter.report(self.uid)["usage_uncertain"]);self.assertEqual(self.helper.peers,{})
    def test_disabled_node_and_expired_subscription_enforce_empty_peer_set(self):
        self.gateway.tick();self.ops.enable_node(self.nid,False);self.gateway.tick();self.assertEqual(self.helper.peers,{})
        self.ops.enable_node(self.nid,True);self.gateway.tick();self.assertIn(CLIENT,self.helper.peers)
        self.t+=30*86400;self.helper.nano=0;self.gateway.tick();self.assertEqual(self.helper.peers,{})
    def test_renewed_period_counts_actual_deltas_at_collection_without_interpolation(self):
        self.gateway.tick();self.helper.peers[CLIENT].update(rx=70);self.gateway.tick()
        self.store.record_receipt({**self.receipt,"reference":"renewal-fixture"})
        self.t+=30*86400+1;self.helper.nano=0;self.helper.peers[CLIENT].update(rx=80)
        self.gateway.tick();self.assertEqual(self.meter.report(self.uid)["gateway_bytes"],10)
    def test_customer_report_filters_other_devices_and_errors_are_redacted(self):
        other=self.store.add_user({"email":"other@fixture.example"})
        self.store.record_receipt({**self.receipt,"reference":"other-fixture","user_id":other})
        other_id=self.store.add_device(dict(user_id=other,name="Other",public_key=OTHER));self.gateway.tick()
        self.assertEqual({p["id"] for p in self.gateway.report(self.uid)["peers"]},{self.did})
        self.assertEqual({p["id"] for p in self.gateway.report(other)["peers"]},{other_id})
        self.helper.broken=True;state=self.gateway.tick();self.assertFalse(state["available"]);self.assertNotIn("sensitive",json.dumps(state))
    def test_stale_observations_and_wrong_node_identity_do_not_claim_enforcement(self):
        self.gateway.tick();self.t+=6;self.assertFalse(self.gateway.report()["available"])
        with self.store.db(True) as c:c.execute("UPDATE nodes SET public_key=? WHERE id=?",(OTHER,self.nid))
        self.assertFalse(self.gateway.tick()["applied"])
    def test_operator_interval_cannot_double_count_live_counters(self):
        self.gateway.tick();self.t+=2;self.helper.nano=0;self.helper.peers[CLIENT].update(rx=20);self.gateway.tick()
        with self.assertRaises(Invalid):self.meter.record(dict(id="overlap",device_id=self.did,start=self.t-2,end=self.t,rx=20,tx=0,source="operator-import"))


if __name__=="__main__":unittest.main()
