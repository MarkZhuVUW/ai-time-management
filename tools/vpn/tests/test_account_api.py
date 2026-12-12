import json,sys,tempfile,threading,unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from control.store import Store
from control.server import handler
class TestAccountAPI(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.store=Store(Path(t.name)/"db")
        self.token="fixture-admin-token"*3
        self.server=ThreadingHTTPServer(("127.0.0.1",0),None);self.port=self.server.server_port
        self.server.RequestHandlerClass=handler(self.store,self.token,self.port)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
    def call(self,path,d=None,token=None,origin=True):
        h={"Content-Type":"application/json"}
        if token:h["Authorization"]="Bearer "+token
        if origin:h["Origin"]=f"http://127.0.0.1:{self.port}"
        c=HTTPConnection("127.0.0.1",self.port,timeout=5)
        try:
            c.request("GET" if d is None else "POST",path,None if d is None else json.dumps(d),h)
            r=c.getresponse();return r.status,json.loads(r.read())
        finally:c.close()
    def test_flow(self):
        d={"email":"test@example.org","purpose":"invite"}
        self.assertEqual(self.call("/api/account/code",d)[0],401)
        code=self.call("/api/account/code",d,self.token)[1]["code"]
        self.assertEqual(self.call("/api/account/redeem",{"code":code,"password":"fixture password"},origin=False)[0],403)
        self.assertEqual(self.call("/api/account/redeem",{"code":code,"password":"fixture password"})[0],200)
        status,data=self.call("/api/account/login",{"email":d["email"],"password":"fixture password"})
        self.assertEqual(status,200);user_token=data["token"]
        self.assertEqual(self.call("/api/customer/state",token=user_token)[1]["email"],d["email"])
        self.assertEqual(self.call("/api/state",token=user_token)[0],401)
        self.assertEqual(self.call("/api/nodes",{},user_token)[0],401)
        state=self.call("/api/state",token=self.token)[1]
        self.assertIn("nodes",state);self.assertIn("accounting",state);self.assertIn("reminders",state)
        self.assertNotIn("fixture password",json.dumps(state));self.assertNotIn(code,json.dumps(state))
    def test_failed_login_throttle(self):
        for _ in range(12):
            self.assertEqual(self.call("/api/account/login",{"email":"unknown@example.org","password":"fixture password"})[0],400)
        self.assertEqual(self.call("/api/account/login",{"email":"unknown@example.org","password":"fixture password"})[0],429)

    def test_privacy_and_logout(self):
        uid=self.store.add_user({"email":"privacy@example.org"})
        other=self.store.add_user({"email":"other@example.org"})
        tok=self.store.issue_customer_token(uid)["token"]
        status,data=self.call("/api/customer/export",token=tok)
        self.assertEqual(status,200);self.assertNotIn("other@example.org",json.dumps(data))
        self.assertNotIn(tok,json.dumps(data))
        status,result=self.call("/api/customer/privacy",{"kind":"closure","user_id":other},tok)
        self.assertEqual(status,200)
        self.assertEqual(self.call("/api/privacy/review",{"id":result["id"],"decision":"close_account","confirm":True},tok)[0],401)
        cases=self.call("/api/state",token=self.token)[1]["privacy_cases"]
        self.assertEqual(cases[0]["user_id"],uid)
        self.assertEqual(self.call("/api/privacy/review",{"id":result["id"],"decision":"reviewed"},self.token)[0],200)
        self.assertEqual(self.call("/api/customer/logout",{},tok)[0],200)
        self.assertEqual(self.call("/api/customer/state",token=tok)[0],401)

    def test_dual_product_api(self):
        from control.products import GLOBAL,CHINA
        uid=self.store.add_user({"email":"product@example.org"})
        tok=self.store.issue_customer_token(uid)["token"]
        status,state=self.call("/api/state",token=self.token)
        self.assertEqual(status,200)
        self.assertEqual(state["active_product_id"],GLOBAL)
        self.assertEqual({p["id"] for p in state["products"]},{GLOBAL,CHINA})
        self.assertFalse(state["global_capacity"]["applied"])
        self.assertEqual(self.call("/api/customer/state",token=tok)[1]["active_product_id"],GLOBAL)
        for path,token in (("/api/plans",self.token),("/api/nodes",self.token),("/api/device",self.token),("/api/config",self.token),("/api/customer/device",tok),("/api/customer/config",tok),("/api/customer/checkout",tok)):
            self.assertEqual(self.call(path,{"product_id":CHINA},token)[0],400,path)
