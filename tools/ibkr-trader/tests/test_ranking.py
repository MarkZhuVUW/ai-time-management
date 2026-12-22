import unittest
import tempfile
from pathlib import Path
from rad.history_import import parse_flex, PrivateHistory
from test_sources import XML

def daily():
    report=XML.replace('fromDate="20260101"','fromDate="20260103"').replace('startingValue="0"','startingValue="100"').replace('depositsWithdrawals="200"','depositsWithdrawals="100"')
    return report.replace('reportDate="20260101" total="100"','reportDate="20260102" total="100"')

def report(rows):
    return daily().replace('</FlexStatement>','<MTMPerformanceSummaryInBase>'+rows+'</MTMPerformanceSummaryInBase></FlexStatement>')

def stock(conid="1",symbol="ABC",amount="20",account="U123",asset="STK",d="20260103"):
    return f'<MTMPerformanceSummaryUnderlying accountId="{account}" assetCategory="{asset}" conid="{conid}" symbol="{symbol}" reportDate="{d}" total="{amount}"/>'

class RankingTests(unittest.TestCase):
    def test_broker_totals_include_closed_stocks_and_cash_fx(self):
        xml=report(stock()+stock("2","DEF","-12")+stock("3","USD","999",asset="CASH"))
        data=parse_flex(xml,"U123")
        self.assertEqual(data["ranking_days"],[{"date":"2026-01-03","rows":[{"conid":"1","symbol":"ABC","amount":"20"},{"conid":"2","symbol":"DEF","amount":"-12"},{"conid":"fx:USD","symbol":"FX cash MTM USD","amount":"999"}]}])
        with tempfile.TemporaryDirectory() as path:
            store=PrivateHistory(Path(path));store.write("U123",xml)
            self.assertEqual(store.read("U123")["ranking_days"],data["ranking_days"])
            self.assertFalse(store.read("U999").get("ranking_days"))
            store.write("U123",daily())
            self.assertEqual(store.read("U123")["ranking_days"],data["ranking_days"])
    def test_bad_optional_ranking_never_breaks_nav(self):
        for bad in (stock(account="U999"),stock(amount="NaN"),stock(conid=""),stock(symbol=""),stock(d="20260104"),stock()+stock()):
            with self.subTest(bad=bad):
                data=parse_flex(report(bad),"U123")
                self.assertEqual(data["ranking_days"],[])
                self.assertEqual(len(data["portfolio"]),2)
        self.assertEqual(parse_flex(XML,"U123")["ranking_days"],[])
        self.assertEqual(parse_flex(report(stock(symbol="BADSYMBOL",asset="CASH")),"U123")["ranking_days"],[]) # not a currency symbol
        self.assertEqual(parse_flex(report(stock(conid="",symbol="USD",asset="CASH")),"U123")["ranking_days"][0]["rows"],[{"conid":"fx:USD","symbol":"FX cash MTM USD","amount":"20"}])

    def test_multiday_period_is_retained_with_exact_boundaries(self):
        xml=XML.replace('</FlexStatement>','<MTMPerformanceSummaryInBase>'+stock()+'</MTMPerformanceSummaryInBase></FlexStatement>')
        with tempfile.TemporaryDirectory() as path:
            store=PrivateHistory(path);data=store.write("U123",xml)
            self.assertEqual(data["ranking_days"][0]["start"],"2026-01-01")
            self.assertEqual(data["ranking_days"][0]["date"],"2026-01-03")
            self.assertEqual(data["ranking_days"][0]["rows"][0]["amount"],"20")
            store.write("U123",report(stock()))
            self.assertEqual(len(store.read("U123")["ranking_days"]),2)

    def test_archive_replay_enriches_previously_excluded_cash_fx(self):
        import json
        from rad.history_import import atomic_json
        xml=report(stock()+stock(conid="",symbol="USD",asset="CASH",amount="15"))
        with tempfile.TemporaryDirectory() as path:
            store=PrivateHistory(path);store.write("U123",xml)
            ledger=json.loads(store.path("U123").read_text())
            ledger["ranking_days"][0]["rows"]=[r for r in ledger["ranking_days"][0]["rows"] if not r["conid"].startswith("fx:")]
            atomic_json(store.path("U123"),ledger)
            restored=store.replay_archive("U123")
            self.assertEqual(restored["ranking_days"][0]["rows"],[
                {"conid":"1","symbol":"ABC","amount":"20"},
                {"conid":"fx:USD","symbol":"FX cash MTM USD","amount":"15"}])
