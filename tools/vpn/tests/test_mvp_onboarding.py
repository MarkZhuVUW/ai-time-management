"""Single-node MVP: registered gateway, customer isolation and entitlement."""
import base64
import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store
from control.server import handler
from control.operations import Operations
from control.metering import Metering

KEY=base64.b64encode(bytes(range(1,33))).decode()
CLIENT=base64.b64encode(bytes(range(2,34))).decode()
NODE=dict(name="Sydney MVP",region="AU",endpoint="192.0.2.1:51820",public_key=KEY,capacity=10)


class MVPOnboardingTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.now=1000000
        self.store=Store(Path(temp.name)/"db",lambda:self.now)
        self.ops=Operations(self.store);self.meter=Metering(self.store)
        self.uid=self.store.add_user({"email":"mvp@example.org"})
        pid=self.store.add_plan(dict(name="MVP",price_cents=500,currency="NZD",days=30,quota_gb=1,device_limit=2))
        self.store.record_receipt(dict(reference="fixture",user_id=self.uid,plan_id=pid,amount_cents=500,currency="NZD"))
        self.did=self.store.add_device(dict(user_id=self.uid,name="Phone",public_key=CLIENT))
        self.customer=self.store.issue_customer_token(self.uid)["token"]
        self.admin="fixture-admin-token"*3
        self.server=ThreadingHTTPServer(("127.0.0.1",0),None)
        self.port=self.server.server_port
        self.server.RequestHandlerClass=handler(self.store,self.admin,self.port)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)

    def call(self,path,data=None,admin=False):
        headers={"Authorization":"Bearer "+(self.admin if admin else self.customer),
            "Origin":f"http://127.0.0.1:{self.port}","Content-Type":"application/json"}
        c=HTTPConnection("127.0.0.1",self.port,timeout=3)
        try:
            c.request("GET" if data is None else "POST",path,None if data is None else json.dumps(data),headers)
            response=c.getresponse()
            return response.status,json.loads(response.read())
        finally:c.close()

    def config(self,id=None):
        return self.call("/api/customer/config",{"id":id or self.did})

    def test_config_uses_registered_node_without_customer_settings(self):
        self.assertEqual(self.config()[0],409)
        self.assertEqual(self.call("/api/customer/state")[1]["connection"]["reason"],"no_node")
        nid=self.ops.add_node(NODE)
        status,result=self.config()
        self.assertEqual(status,200)
        self.assertIn("PublicKey = "+KEY,result["template"])
        self.assertIn("Endpoint = "+NODE["endpoint"],result["template"])
        self.assertIn("<LOCAL_PRIVATE_KEY>",result["template"])
        connection=self.call("/api/customer/state")[1]["connection"]
        self.assertEqual(connection["node_id"],nid)
        self.assertFalse(connection["gateway_connected"])
        for field,value in (("endpoint","198.51.100.1:1234"),("server_key",CLIENT)):
            self.assertEqual(self.call("/api/customer/config",{"id":self.did,field:value})[0],400)

    def test_disabled_ambiguous_and_reserved_nodes_do_not_issue_config(self):
        nid=self.ops.add_node(NODE)
        self.ops.enable_node(nid,False)
        self.assertEqual(self.config()[0],409)
        self.ops.enable_node(nid,True)
        other=self.ops.add_node({**NODE,"name":"Other","endpoint":"192.0.2.2:51820","public_key":CLIENT})
        self.assertEqual(self.config()[0],409)
        self.assertEqual(self.call("/api/customer/state")[1]["connection"]["reason"],"multiple_nodes")
        self.ops.enable_node(other,False)
        self.assertEqual(self.config()[0],200)
        with self.store.db(True) as c:
            c.execute("UPDATE nodes SET product_id='china_accelerator' WHERE id=?",(nid,))
        self.assertEqual(self.config()[0],409)

    def test_cross_account_device_does_not_disclose_node_configuration(self):
        other=self.store.add_user({"email":"other@example.org"})
        with self.store.db(True) as c:
            c.execute("UPDATE devices SET user_id=? WHERE id=?",(other,self.did))
        self.assertEqual(self.config()[0],404)
        self.ops.add_node(NODE)
        status,result=self.config()
        self.assertEqual(status,404)
        self.assertNotIn(KEY,json.dumps(result))

    def test_imported_quota_blocks_customer_and_admin_config(self):
        self.ops.add_node(NODE)
        self.now+=2
        interval=dict(id="fixture",device_id=self.did,start=self.now-2,end=self.now,
            rx=1000000000,tx=0,source="fixture")
        self.meter.record(interval)
        self.assertEqual(self.config()[0],200)
        self.assertEqual(len(self.meter.desired()["peers"]),1)
        self.meter.record({**interval,"id":"measured","source":"operator-import"})
        self.assertEqual(self.config()[0],400)
        self.assertEqual(self.call("/api/config",{"id":self.did,"server_key":KEY,"endpoint":NODE["endpoint"]},admin=True)[0],400)
        self.assertEqual(self.meter.desired()["peers"],[])

    def test_revoked_and_expired_devices_cannot_generate_config(self):
        self.ops.add_node(NODE)
        self.store.revoke(self.did)
        self.assertEqual(self.config()[0],400)
        self.store.set_enabled("devices",self.did,True)
        self.assertEqual(self.config()[0],200)
        self.now+=30*86400
        self.customer=self.store.issue_customer_token(self.uid)["token"]
        self.assertEqual(self.config()[0],400)
        self.assertEqual(self.meter.desired()["peers"],[])


if __name__=="__main__":unittest.main()
