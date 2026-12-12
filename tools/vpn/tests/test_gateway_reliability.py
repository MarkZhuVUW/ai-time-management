import base64,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.gateway import plan,parse_transfer,reconcile_counters
from control.reliability import summary
from control.store import Invalid
A=base64.b64encode(bytes(range(1,33))).decode()
B=base64.b64encode(bytes(range(2,34))).decode()
C=base64.b64encode(bytes(range(3,35))).decode()
DESIRED={"mode":"desired_only","applied":False,"peers":[{"public_key":A,"address":"10.66.0.2/32","id":"a","user_id":"u"},{"public_key":B,"address":"10.66.0.3/32","id":"b","user_id":"u"}]}
def row(**kw):
    return dict(timestamp="2026-12-08T12:00:00+08:00",region="fixture",carrier="telecom",access="fixed",window="peak",protocol="wireguard",version="fixture",source="fixture",success="yes",connect_s="3",reconnect_s="",rtt_ms="10",loss_pct="0",down_mbps="5",up_mbps="1",dns_leak="unknown",ipv6_leak="unknown",**{}) | kw
class TestGateway(unittest.TestCase):
    def test_diff(self):
        p=plan(DESIRED,A+" 10.66.0.4/32\n"+C+" 10.66.0.5/32")
        self.assertFalse(p["applied"]);self.assertEqual(p["add"][0]["public_key"],B);self.assertEqual(p["replace"][0]["public_key"],A);self.assertEqual(p["remove"][0]["public_key"],C)
        self.assertEqual(plan(DESIRED,A+" 10.66.0.2/32\n"+B+" 10.66.0.3/32")["unchanged"],sorted([A,B]))
        for bad in ({**DESIRED,"applied":True},{**DESIRED,"peers":[DESIRED["peers"][0]]*2}):
            with self.assertRaises(Invalid): plan(bad,"")
    def test_counter_reconciliation(self):
        prev=parse_transfer(A+" 10 20\n"+B+" 8 2","boot",100)
        now=parse_transfer(A+" 15 30\n"+C+" 5 2","boot",200)
        result=reconcile_counters(prev,now,DESIRED)
        self.assertEqual(result["known"][0]["rx"],5);self.assertEqual(len(result["unknown"]),2)
        reset=parse_transfer(A+" 1 2","new",201)
        self.assertFalse(reconcile_counters(now,reset,DESIRED)["known"])
        with self.assertRaises(Invalid): parse_transfer(A+" -1 2","boot",200)
class TestReliability(unittest.TestCase):
    def test_fixture_is_not_measured(self):
        data=summary([row(),row(timestamp="2026-12-08T13:00:00+08:00",success="no")])
        self.assertEqual(data["measured_coverage_cells"],0)
        self.assertEqual(data["groups"][0]["success_rate"],.5)
        self.assertFalse(data["acceptance_ready"])
        self.assertEqual(data["groups"][0]["metrics"]["rtt_ms"]["n"],1)
    def test_measured_coverage(self):
        rows=[row(timestamp=f"2026-12-{d:02}T{h:02}:00:00+08:00",source="measured",region=f"region{h}") for d in range(1,8) for h in (12,13)]
        s=summary(rows);self.assertEqual(s["measured_coverage_cells"],1);self.assertEqual(s["required_cells"],36)
        self.assertEqual(s["groups"][0]["metrics"]["rtt_ms"]["median"],10)
    def test_invalid(self):
        for bad in (row(loss_pct="101"),row(rtt_ms="NaN"),row(timestamp="2026-12-08T10:00:00"),row(source="invented")):
            with self.assertRaises(Invalid): summary([bad])
        with self.assertRaises(Invalid): summary([row(),row()])
