import json
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from expense_service import NZ, BudgetAlerts, consumption_budget, discord_budget_send

class BudgetAlertTest(unittest.TestCase):
    now = datetime(2026,12,20,12,tzinfo=NZ)
    p = {"holdingCost":1200,"nzLife":100,"fx":1.25,"usdfx":0.5,"rmbfx":4}
    def report(self, now=None):
        now = now or self.now
        def row(category, amount, currency="NZD", day=2):
            return {"category":category,"date":now.replace(day=day).date().isoformat(),"amount":amount,"currency":currency}
        return {"year":now.year,"oldestRefresh":now.isoformat(),"transactionAccounts":1,
                "unreadyAccounts":0,"unsupportedAccounts":0,"inactiveAccounts":0,
                "cashFlows":[row("spend",-180),row("unknown_out",-40),row("spend",20),row("spend",-8,"AUD"),
                             row("spend",-5,"USD"),row("spend",-40,"RMB"),row("invest",-500),row("loan",-800),
                             row("tax",-1000),row("transfer_out",-1000),row("spend",-400,day=25)]}
    def test_threshold_and_currency(self):
        r=self.report()
        self.assertEqual(consumption_budget(r,self.p,self.now),("2026-12",Decimal("200.00"),Decimal("230.00")))
        self.assertEqual(consumption_budget(r,{**self.p,"holdingCost":None,"rates":600,"insurance":300,"repair":300},self.now)[1],Decimal("200.00"))
        for changes in ({"oldestRefresh":(self.now-timedelta(days=3)).isoformat()},{"unsupportedAccounts":1},{"transactionAccounts":0},{"year":2025}):
            self.assertIsNone(consumption_budget({**r,**changes},self.p,self.now))
        self.assertIsNone(consumption_budget(r,{**self.p,"nzLife":None},self.now))
        self.assertIsNone(consumption_budget(r,{**self.p,"usdfx":None},self.now))
    def test_dedupe_restart_and_equality(self):
        sent=[]
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"alert.sqlite3"
            first=BudgetAlerts(path,lambda:sent.append("alert"))
            self.assertFalse(first.evaluate(self.report(),{**self.p,"nzLife":130},self.now))
            self.assertTrue(first.evaluate(self.report(),self.p,self.now))
            next_one=BudgetAlerts(path,lambda:sent.append("alert"))
            self.assertFalse(next_one.evaluate(self.report(),self.p,self.now))
            jan=self.now.replace(year=2027,month=1)
            self.assertTrue(next_one.evaluate(self.report(jan),self.p,jan))
        self.assertEqual(sent,["alert","alert"])
    def test_uncertain_timeout_not_replayed(self):
        def fail(): raise TimeoutError("uncertain")
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"alert.sqlite3"
            a=BudgetAlerts(path,fail)
            with self.assertRaises(TimeoutError):a.evaluate(self.report(),self.p,self.now)
            self.assertFalse(BudgetAlerts(path,fail).evaluate(self.report(),self.p,self.now))
    def test_generic_no_private_data(self):
        class Reply:
            status=204
            def __enter__(self):return self
            def __exit__(self,*args):pass
        class Opener:
            def open(self,request,timeout):
                self.request=request;return Reply()
        mock=Opener()
        # Fully fictional ID/token, assembled only for the mocked opener.
        # Never use a real webhook URL or network transport in this fixture.
        valid="https://discord.com"+"/api/webhooks/"+str(123)+"/"+("a"*24)
        discord_budget_send(valid,mock)
        self.assertEqual(json.loads(mock.request.data),{"content":"本月消费已超预算，请查看财务自由计算器的现金流。","allowed_mentions":{"parse":[]}})
        for bad in (valid+"?leak=1", valid.replace("discord.com","discord.com.example.com"),valid.replace("https:","http:")):
            with self.assertRaises(ValueError):discord_budget_send(bad,mock)
