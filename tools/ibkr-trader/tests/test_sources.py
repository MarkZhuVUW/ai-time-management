import json
import gzip
import io
import zipfile
import tempfile
import unittest
from rad.history_import import parse_flex,PrivateHistory
from rad.benchmark import fetch_index,fetch_local_index,fetch_fx_rates,BenchmarkCache
from rad.risk import Rejected
from unittest.mock import patch

XML="""<FlexQueryResponse><FlexStatements><FlexStatement accountId="U123" fromDate="20260101" toDate="20260103"><AccountInformation accountId="U123" currency="NZD" dateOpened="20260101"/><EquitySummaryInBase><EquitySummaryByReportDateInBase accountId="U123" currency="NZD" reportDate="20260101" total="100"/><EquitySummaryByReportDateInBase accountId="U123" currency="NZD" reportDate="20260103" total="220"/></EquitySummaryInBase><ChangeInNAV accountId="U123" fromDate="20260101" toDate="20260103" startingValue="0" depositsWithdrawals="200" internalCashTransfers="0" assetTransfers="0" linkingAdjustments="0"/><CashTransactions><CashTransaction accountId="U123" type="Deposits &amp; Withdrawals" transactionID="a" dateTime="20260101;120000" currency="NZD" amount="100"/><CashTransaction accountId="U123" type="Deposits/Withdrawals" transactionID="b" reportDate="20260103" currency="USD" amount="50" fxRateToBase="2"/></CashTransactions></FlexStatement></FlexStatements></FlexQueryResponse>"""

class SourceTests(unittest.TestCase):
    def test_flex_and_private_isolation(self):
        data=parse_flex(XML,"U123")
        self.assertTrue(data["inception"])
        self.assertEqual(data["portfolio"][-1]["deposits"],"200")
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(tmp)
            self.assertEqual(store.read("U123")["portfolio"],[])
            result=store.write("U123",XML)
            self.assertEqual(result["portfolio"][-1]["value"],"220")
            self.assertEqual(store.read("U999")["portfolio"],[])
            self.assertEqual(store.path("U123").stat().st_mode & 0o777,0o600)
            self.assertNotIn("U123",store.path("U123").read_text())
            with self.assertRaises(Rejected):store.path("../bad")
    def test_actual_daily_flex_includes_prior_close(self):
        report=XML.replace('fromDate="20260101"','fromDate="20260103"').replace('startingValue="0"','startingValue="100"').replace('depositsWithdrawals="200"','depositsWithdrawals="100"')
        report=report.replace('reportDate="20260101" total="100"','reportDate="20260102" total="100"')
        start=report.index('<CashTransaction accountId="U123" type="Deposits &amp;')
        end=report.index('/>',start)+2
        report=report[:start]+report[end:]
        data=parse_flex(report,"U123")
        self.assertEqual(data["portfolio"],[{"date":"2026-01-02","value":"100","deposits":"0"},{"date":"2026-01-03","value":"220","deposits":"100"}])
        self.assertFalse(data["inception"])
        with self.assertRaises(Rejected):parse_flex(report.replace('startingValue="100"','startingValue="101"'),"U123")
        with self.assertRaises(Rejected):parse_flex(report.replace('reportDate="20260102"','reportDate="20251201"'),"U123")
    def test_real_multi_daily_statements_and_direct_deposit_totals(self):
        # Two actual report-style daily statements, each with a prior NAV.
        def daily(start,end,opening,closing,deposit):
            return f'<FlexStatement accountId="U123" fromDate="{end}" toDate="{end}"><AccountInformation accountId="U123" currency="NZD" dateOpened="20250101"/><EquitySummaryInBase><EquitySummaryByReportDateInBase accountId="U123" currency="NZD" reportDate="{start}" total="{opening}"/><EquitySummaryByReportDateInBase accountId="U123" currency="NZD" reportDate="{end}" total="{closing}"/></EquitySummaryInBase><ChangeInNAV accountId="U123" fromDate="{end}" toDate="{end}" startingValue="{opening}" depositsWithdrawals="{deposit}" internalCashTransfers="0" assetTransfers="0" linkingAdjustments="0"/></FlexStatement>'
        one=daily("20260102","20260103","100","220","100")
        two=daily("20260103","20260104","220","265","30")
        xml='<FlexQueryResponse><FlexStatements>'+two+one+'</FlexStatements></FlexQueryResponse>'
        result=parse_flex(xml,"U123")
        self.assertEqual([x["date"] for x in result["portfolio"]],["2026-01-02","2026-01-03","2026-01-04"])
        self.assertEqual([x["deposits"] for x in result["portfolio"]],["0","100","130"])
        self.assertEqual(result["confirmed_through"],"2026-01-04")
        with self.assertRaises(Rejected):parse_flex(xml.replace(two,two.replace("U123","U999")),"U123")
        with self.assertRaises(Rejected):parse_flex(xml.replace(two,two.replace("220","221")),"U123")
        with self.assertRaises(Rejected):parse_flex(xml.replace(two,two.replace("20260103","20260101")),"U123")
    def test_broker_reported_twr_preserves_exact_statement_interval_and_replay(self):
        report=XML.replace('depositsWithdrawals="200"','depositsWithdrawals="200" twr="17.25"')
        data=parse_flex(report,"U123")
        expected=[{"start":"2025-12-31","date":"2026-01-03","percent":"17.25"}]
        self.assertEqual(data["twr_intervals"],expected)
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(tmp)
            self.assertEqual(store.write("U123",report)["twr_intervals"],expected)
            store.write("U123",XML)  # report without optional field cannot erase archived TWR
            self.assertEqual(store.replay_archive("U123")["twr_intervals"],expected)
            self.assertEqual(store.read("U999")["twr_intervals"],[])
        self.assertEqual(parse_flex(report.replace('twr="17.25"','twr="bad"'),"U123")["twr_intervals"],[])
        self.assertEqual(parse_flex(report.replace('twr="17.25"','twr="-101"'),"U123")["twr_intervals"],[])
    def test_invalid_reports_are_rejected(self):
        for value in (None,"","<!DOCTYPE x>"+XML,"<bad/>",XML.replace("U123","U999"),XML.replace('currency="NZD"','currency="USD"'),XML.replace('total="220"','total="-1"'),XML.replace('assetTransfers="0"','assetTransfers="1"'),XML.replace('depositsWithdrawals="200"','depositsWithdrawals="300"'),XML.replace('transactionID="b"','transactionID="a"'),XML.replace('reportDate="20260103"','reportDate="20260104"'),XML.replace('dateOpened="20260101"','dateOpened="bad"')):
            with self.subTest(value=str(value)[:40]),self.assertRaises(Rejected):parse_flex(value,"U123")
    def test_opening_zero_nav_is_preserved_and_reconciles_from_archive(self):
        report=XML.replace('reportDate="20260101" total="100"','reportDate="20260101" total="0"')
        data=parse_flex(report,"U123")
        self.assertEqual(data["portfolio"][0]["value"],"0")
        self.assertTrue(data["inception"])
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(tmp)
            self.assertEqual(store.write("U123",report)["portfolio"][0]["value"],"0")
            self.assertEqual(store.replay_archive("U123")["portfolio"][-1]["deposits"],"200")

    def test_first_deposit_from_single_day_broker_statement(self):
        from rad.history_import import merge_history
        report="""<FlexQueryResponse><FlexStatements><FlexStatement accountId="U123" fromDate="20240109" toDate="20240109"><AccountInformation accountId="U123" currency="NZD" dateOpened="20240110"/><EquitySummaryInBase><EquitySummaryByReportDateInBase accountId="U123" currency="NZD" reportDate="20240109" total="1234"/></EquitySummaryInBase><ChangeInNAV accountId="U123" fromDate="20240109" toDate="20240109" startingValue="0" endingValue="1234" depositsWithdrawals="1234" internalCashTransfers="0" assetTransfers="0" linkingAdjustments="0"/></FlexStatement></FlexStatements></FlexQueryResponse>"""
        opening=parse_flex(report,"U123")
        self.assertTrue(opening["inception"])
        self.assertEqual(opening["portfolio"][0],{"date":"2024-01-08","value":"0","deposits":"0"})
        partial={**opening,"inception":False,"confirmed_through":"2024-02-01","portfolio":[{"date":"2024-01-09","value":"1234","deposits":"0"},{"date":"2024-02-01","value":"50000","deposits":"40000"}]}
        merged=merge_history(partial,opening)
        self.assertTrue(merged["inception"])
        self.assertEqual(merged["portfolio"][-1]["deposits"],"41234")
        self.assertEqual(merge_history(merged,opening)["portfolio"][-1]["deposits"],"41234")
        with self.assertRaises(Rejected):parse_flex(report.replace('startingValue="0"','startingValue="10"'),"U123")
        with self.assertRaises(Rejected):parse_flex(report.replace('endingValue="1234"','endingValue="1233"'),"U123")

    def test_csi300_independent_price_index_fallback(self):
        def download(url):
            if "finance.yahoo.com" in url:raise OSError("primary unavailable")
            self.assertIn("secid=1.000300",url)
            return json.dumps({"data":{"code":"000300","market":1,"klines":["2026-01-01,100,105,106,99,1,1,0","2026-01-02,105,110,112,104,1,1,0"]}})
        result=fetch_local_index("csi300",download)
        self.assertEqual(result["currency"],"CNY")
        self.assertEqual(result["points"][-1]["value"],"110")
        self.assertIn("Eastmoney",result["source"])
        with self.assertRaises(ValueError):
            fetch_local_index("csi300",lambda url:json.dumps({"data":{"code":"000001","market":1}}) if "eastmoney" in url else "{}")

    def test_csi300_tencent_exact_index_third_source(self):
        from datetime import date
        from urllib.parse import urlparse,parse_qs
        calls=[]
        def fetch(url):
            calls.append(url)
            if "gtimg.cn" not in url:raise OSError("unavailable")
            symbol,period,start,end,limit,adjust=parse_qs(urlparse(url).query)["param"][0].split(",")
            self.assertEqual((symbol,period,adjust),("sh000300","day",""))
            return json.dumps({"code":0,"data":{"sh000300":{"day":[[start,"100","101","102","99","10"],[end,"101","110","112","100","12"]]}}})
        result=fetch_local_index("csi300",fetch)
        self.assertIn("Tencent",result["source"])
        self.assertEqual(result["points"][-1]["value"],"110")
        self.assertGreaterEqual(len(calls),3)
        for bad in ({"code":1},{"code":0,"data":{"sh000001":{"day":[]}}}):
            with self.assertRaises(ValueError):
                fetch_local_index("csi300",lambda url:json.dumps(bad))
        with self.assertRaises(ValueError):
            fetch_local_index("csi300",lambda url:json.dumps({"code":0,"data":{"sh000300":{"day":[["2000-01-01","1","2"]]}}}))

    def test_published_index_does_not_require_fx_or_etf(self):
        calls=[]
        def fixture(url):
            calls.append(url)
            return "observation_date,SP500\n2026-01-01,100\n2026-01-02,110\n"
        result=fetch_index("sp500",fixture)
        self.assertEqual(result["method"],"INDEX_LEVEL_LOCAL")
        self.assertEqual(result["currency"],"USD")
        self.assertEqual(result["points"][-1]["value"],"110")
        self.assertEqual(len(calls),1)
        self.assertIn("fred.stlouisfed.org",calls[0])

    def test_benchmarks(self):
        data=fetch_local_index("sp500",lambda url:"observation_date,SP500\n2026-01-01,100\n2026-01-02,.\n2026-01-03,110\n")
        self.assertEqual(data["method"],"INDEX_LEVEL_LOCAL")
        self.assertEqual(len(data["points"]),2)
        fixture={"chart":{"result":[{"meta":{"symbol":"^GDAXI","currency":"EUR","exchangeTimezoneName":"Europe/Berlin"},"timestamp":[1767225600,1767312000],"indicators":{"quote":[{"close":[100,110]}]}}]}}
        self.assertEqual(fetch_local_index("dax",lambda url:json.dumps(fixture))["currency"],"EUR")
        with self.assertRaises(ValueError):fetch_local_index("dax",lambda url:json.dumps({"chart":{"result":[{**fixture["chart"]["result"][0],"meta":{"symbol":"wrong"}}]}}))
        with self.assertRaises(ValueError):fetch_local_index("sp500",lambda url:"observation_date,SP500\n")
        def fetch(key):
            if key=="sp500":return data
            raise OSError()
        cache=BenchmarkCache(fetch=fetch)
        cache.refresh()
        self.assertEqual(cache.read()[1],"ready")
        self.assertEqual(cache.read()[0],[data])
        with patch("rad.benchmark.threading.Thread") as thread:
            empty=BenchmarkCache(fetch=fetch)
            self.assertEqual(empty.read()[1],"loading")
            thread.return_value.start.assert_called_once()

    def test_fx_reference_rates_cover_all_markets_and_cache_survives_failure(self):
        payload=io.BytesIO()
        with zipfile.ZipFile(payload,"w") as archive:
            archive.writestr("eurofxref-hist.csv","Date,NZD,USD,JPY,CNY,HKD,KRW,AUD,\n2026-01-02,2,1,200,8,8,1600,1.8,\n2026-01-01,2,1.25,160,8,8,1600,1.6,\n")
        rates=fetch_fx_rates(lambda url:payload.getvalue())
        self.assertEqual(set(rates),{"USD","EUR","JPY","CNY","HKD","KRW","AUD"})
        self.assertEqual(rates["USD"],[{"date":"2026-01-01","value":"1.6"},{"date":"2026-01-02","value":"2"}])
        self.assertEqual(rates["EUR"][-1]["value"],"2")
        self.assertEqual(rates["JPY"][-1]["value"],"0.01")
        series=fetch_index("sp500",lambda url:"observation_date,SP500\n2026-01-01,100\n2026-01-02,110\n")
        cache=BenchmarkCache(fetch=lambda key:series,fx_fetch=lambda:rates)
        cache.refresh()
        self.assertEqual(cache.read()[0][0]["fx_points"],rates["USD"])
        def failed():raise OSError()
        cache.fx_fetch=failed
        cache.refresh()
        self.assertEqual(cache.read()[0][0]["fx_points"],rates["USD"])
        with self.assertRaises(zipfile.BadZipFile):fetch_fx_rates(lambda url:b"invalid")

    def test_benchmark_hourly_refresh_and_no_date_regression(self):
        now=[0]
        series=fetch_local_index("sp500",lambda url:"observation_date,SP500\n2026-12-07,100\n2026-12-09,110\n")
        older=fetch_local_index("sp500",lambda url:"observation_date,SP500\n2026-12-07,100\n2026-12-08,105\n")
        incoming=[series]
        def fetch(key):
            if key!="sp500":raise OSError()
            return incoming[0]
        cache=BenchmarkCache(fetch=fetch,clock=lambda:now[0])
        cache.refresh()
        with patch("rad.benchmark.threading.Thread") as thread:
            now[0]=3599
            self.assertEqual(cache.read()[1],"ready")
            thread.assert_not_called()
            now[0]=3600
            self.assertEqual(cache.read()[1],"loading")
            thread.return_value.start.assert_called_once()
            cache.read()
            thread.return_value.start.assert_called_once()
        incoming[0]=older
        cache.refresh()
        self.assertEqual(cache.read()[0],[series])
        incoming[0]=fetch_local_index("sp500",lambda url:"observation_date,SP500\n2026-12-07,100\n2026-12-09,110\n2026-12-10,111\n")
        cache.refresh()
        self.assertEqual(cache.read()[0],[incoming[0]])

class ArchiveTests(unittest.TestCase):
    def test_verified_reports_are_private_deduplicated_and_replayable(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(tmp)
            store.write("U123",XML);store.write("U123",XML)
            files=list(store.archive_dir("U123").glob("*.xml.gz"))
            self.assertEqual(len(files),1)
            self.assertEqual(files[0].stat().st_mode&0o777,0o600)
            self.assertEqual(files[0].parent.stat().st_mode&0o777,0o700)
            self.assertEqual(gzip.decompress(files[0].read_bytes()).decode(),XML)
            self.assertEqual(list(store.archive_dir("U999").glob("*.xml.gz")),[])
            with self.assertRaises(Rejected):store.write("U999",XML)
            store.path("U123").unlink()
            restored=store.replay_archive("U123")
            self.assertTrue(restored["inception"])
            self.assertEqual(restored["portfolio"][-1]["deposits"],"200")
            self.assertEqual(store.replay_archive("U999")["portfolio"],[])
            files[0].write_bytes(gzip.compress(b"corrupt"))
            store.path("U123").unlink()
            self.assertEqual(store.replay_archive("U123")["portfolio"],[])
