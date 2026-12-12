from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch
from rad.tws import Session, TWSReader, sdk_session, CALLBACKS, us_market_session
from rad.risk import Rejected
from rad.server import configured_broker
from rad.diagnostics import diagnose_runtime


def contract(conid=100, currency='USD'):
    return SimpleNamespace(conId=conid,currency=currency,symbol='TEST',localSymbol='',exchange='',secType='STK')


class ReadClient:
    def __init__(self,session):self.s=session;self.alive=True;self.subscribed=[];self.cancelled=[];self.account_requests=0;self.summary_requests=0
    def isConnected(self):return self.alive
    def disconnect(self):self.alive=False
    def reqAccountSummary(self,req,group,tags):
        self.summary_requests+=1
        self.s.accountSummary(req,'U123','NetLiquidation','4000','NZD')
        self.s.accountSummary(req,'U123','GrossPositionValue','2000','NZD')
        self.s.accountSummary(req,'OTHER','NetLiquidation','999','USD')
        self.s.accountSummaryEnd(req)
    def cancelAccountSummary(self,req):pass
    def reqAccountUpdates(self,subscribe,account):
        if not subscribe:return
        self.account_requests+=1
        for ccy in ('NZD','USD'):
            for tag,value in [('CashBalance','100'),('SettledCash','90'),('ExchangeRate','1' if ccy=='NZD' else '2')]:
                self.s.updateAccountValue(tag,value,ccy,account)
        self.s.updateAccountValue('CashBalance','500','BASE',account)
        self.s.updatePortfolio(contract(),10,100,1000,90,100,0,account)
        self.s.accountDownloadEnd(account)
    def reqMktData(self,req,c,ticks,snapshot,regulatory,options):
        self.subscribed.append((req,c,ticks,snapshot,regulatory))
        self.s.marketDataType(req,1);self.s.tickPrice(req,4,101,None)
    def cancelMktData(self,req):self.cancelled.append(req)
    def reqCurrentTime(self):self.s.currentTime(123)


def session():
    s=Session(clock=lambda:100,timeout=.01);s.client=ReadClient(s)
    s.nextValidId(1);s.managedAccounts('U123,');return s


class TWSReadTests(unittest.TestCase):
    def reader(self):
        self.s=session()
        return TWSReader(factory=lambda port,clock:self.s,clock=lambda:100)

    def test_extended_market_schedule_and_early_routing(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        def stamp(day,hour,minute=0):
            return datetime(2026,12,day,hour,minute,tzinfo=ZoneInfo("America/New_York")).timestamp()
        for day,hour,minute,expected in ((6,17,59,"Closed"),(6,18,0,"Early"),(6,21,0,"Overnight"),(7,4,0,"Pre-market"),(7,9,30,"Regular"),(7,16,0,"After-hours"),(7,20,0,"Early"),(7,21,0,"Overnight"),(11,20,0,"Closed"),(12,12,0,"Closed")):
            self.assertEqual(us_market_session(stamp(day,hour,minute)),expected)
        reader=self.reader()
        self.s.clock=reader.clock=lambda:stamp(7,19)
        reader.snapshot()
        first=self.s.client.subscribed[-1][0]
        self.assertEqual(self.s.client.subscribed[-1][1].exchange,"SMART")
        self.s.clock=reader.clock=lambda:stamp(7,20)
        reader.snapshot()
        self.assertIn(first,self.s.client.cancelled)
        self.assertEqual(self.s.client.subscribed[-1][1].exchange,"EARLY")
        self.s.clock=reader.clock=lambda:stamp(7,21)
        reader.snapshot()
        self.assertEqual(self.s.client.subscribed[-1][1].exchange,"SMART")

    def test_indicative_nav_updates_without_mutating_official_nav(self):
        reader=self.reader()
        data=reader.snapshot()
        self.assertEqual(data["nav_nzd"],"4000")
        self.assertEqual(data["estimated_nav_nzd"],"4020")
        req=next(iter(self.s.quotes))
        self.s.tickPrice(req,4,105,None)
        data=reader.snapshot()
        self.assertEqual(data["estimated_nav_nzd"],"4100")
        self.assertEqual(data["nav_nzd"],"4000")
        self.s.marketDataType(req,3)
        self.assertIsNone(reader.snapshot()["estimated_nav_nzd"])
        self.s.tickPrice(req,68,106,None)
        self.assertEqual(reader.snapshot()["estimated_nav_nzd"],"4120")

    def test_quote_retry_is_bounded(self):
        reader=self.reader()
        reader.snapshot()
        first=next(iter(self.s.quotes))
        self.s.error(first,0,354,"no data")
        self.s.clock=reader.clock=lambda:219
        reader.snapshot()
        self.assertEqual(len(self.s.client.subscribed),1)
        self.s.clock=reader.clock=lambda:220
        reader.snapshot()
        self.assertIn(first,self.s.client.cancelled)
        self.assertEqual(len(self.s.client.subscribed),2)

    def test_daily_pnl_is_optional_base_currency_fresh_and_read_only(self):
        reader=self.reader()
        self.s.client.reqPnLSingle=Mock()
        self.s.client.cancelPnLSingle=Mock()
        self.assertIsNone(reader.snapshot()["holdings"][0]["daily_pnl_nzd"])
        req=next(iter(self.s.pnl_requests))
        self.s.client.reqPnLSingle.assert_called_once_with(req,"U123","",100)
        self.s.pnlSingle(req,10,37.5,100,0,1000)
        self.assertEqual(reader.snapshot()["holdings"][0]["daily_pnl_nzd"],"37.5")
        self.s.client.reqPnLSingle.assert_called_once()
        self.s.pnlSingle(req,10,1.7976931348623157e308,100,0,1000)
        self.assertIsNone(reader.snapshot()["holdings"][0]["daily_pnl_nzd"])
        self.s.pnlSingle(req,10,-5,100,0,1000)
        self.s.clock=lambda:161
        self.assertEqual(self.s.daily_pnl_values("U123"),{})
        self.assertEqual(self.s.daily_pnl_values("OTHER"),{})
        self.s.subscribe_daily_pnl("U123",{})
        self.s.client.cancelPnLSingle.assert_called_once_with(req)
        self.s.pnlSingle(req,10,9,100,0,1000)
        self.assertEqual(self.s.pnl_requests,{})

    def test_independent_regular_close_and_extended_quotes(self):
        from rad.tws import quote_session_details
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now=datetime(2026,12,10,5,0,tzinfo=ZoneInfo("America/New_York")).timestamp()
        daily={"20261208":"100","20261209":"110","20261210":"999"}
        detail=quote_session_details(now,"108",now,1,daily,{})
        self.assertEqual(detail["regular_price"],"110")
        self.assertEqual(float(detail["regular_change_percent"]),10)
        self.assertEqual(detail["extended_price"],"108")
        self.assertAlmostEqual(float(detail["extended_change_percent"]),-100*2/110)
        self.assertEqual(detail["extended_session"],"Pre-market")
        fallback=quote_session_details(now,None,None,None,daily,{str(int(now-120)):"109"})
        self.assertEqual(fallback["extended_price"],"109")
        self.assertEqual(fallback["extended_source"],"Historical")
        self.assertIsNone(quote_session_details(now,None,None,None,daily,{})["extended_price"])

    def test_historical_close_request_nonblocking_and_paced(self):
        reader=self.reader()
        self.s.client.reqHistoricalData=Mock()
        self.s.client.cancelHistoricalData=Mock()
        reader.snapshot()
        req=next(iter(self.s.history_requests))
        self.s.client.reqHistoricalData.assert_called_once()
        self.assertEqual(self.s.client.reqHistoricalData.call_args.args[6],1)
        self.s.historicalData(req,SimpleNamespace(date="19691230",close=100))
        self.s.historicalData(req,SimpleNamespace(date="19691231",close=110))
        self.s.historicalDataEnd(req,"","")
        self.assertEqual(reader.snapshot()["holdings"][0]["regular_price"],"110")
        self.s.client.reqHistoricalData.assert_called_once()

    def test_watchlist_session_transitions_keep_close_and_intraday_separate(self):
        from rad.tws import quote_session_details
        from datetime import datetime
        from zoneinfo import ZoneInfo
        def t(day,h,m=0):return datetime(2026,12,day,h,m,tzinfo=ZoneInfo("America/New_York")).timestamp()
        d={"20261208":"100","20261209":"110","20261210":"115"}
        for hour,phase in ((2,"Overnight"),(5,"Pre-market"),(17,"After-hours"),(20,"Early"),(22,"Overnight")):
            now=t(10,hour,5)
            r=quote_session_details(now,"112",now,1,d,{})
            self.assertEqual(r["extended_session"],phase)
            self.assertEqual(r["regular_price"],"110" if hour<9 else "115")
            self.assertEqual(r["extended_price"],"112")
        r=quote_session_details(t(10,10),"114",t(10,10),1,d,{})
        self.assertEqual(r["regular_price"],"114")
        self.assertAlmostEqual(float(r["regular_change_percent"]),100*4/110)
        self.assertIsNone(r["extended_session"])
        self.assertEqual(quote_session_details(t(10,10),"114",t(10,10),1,{},{},"110")["regular_change_percent"],r["regular_change_percent"])
        self.assertIsNone(quote_session_details(t(10,10),None,None,1,d,{})["regular_price"])
        self.assertIsNone(quote_session_details(t(10,9,30),"112",t(10,9,30),1,d,{})["regular_price"])
        self.assertIsNone(quote_session_details(t(10,4,1),"112",t(10,4,1),3,d,{})["extended_price"])
        self.assertEqual(quote_session_details(t(10,5),"112",t(10,5),3,d,{})["extended_source"],"Delayed")
        self.assertIsNone(quote_session_details(t(10,5),"112",t(10,5),2,d,{})["extended_price"])
        self.assertIsNone(quote_session_details(t(10,5),"112",t(10,4,58),1,d,{})["extended_price"])
        self.assertIsNone(quote_session_details(t(10,5),"112",t(10,5),1,{}, {})["extended_change_percent"])
        self.assertIsNone(quote_session_details(t(12,12),None,None,None,d,{})["extended_session"])
        self.assertEqual(quote_session_details(t(12,12),None,None,None,d,{})["regular_price"],"115")

    def test_quote_history_error_timeout_validation_and_intraday_fallback(self):
        reader=self.reader()
        self.s.client.reqHistoricalData=Mock()
        self.s.client.cancelHistoricalData=Mock()
        reader.snapshot()
        req=next(iter(self.s.history_requests))
        self.s.historicalData(999,SimpleNamespace(date="bad",close=1))
        self.s.historicalData(req,SimpleNamespace(date="bad",close=1))
        self.s.historicalData(req,SimpleNamespace(date="19691231",close=-1))
        self.assertEqual(self.s.history_requests[req]["bars"],{})
        self.s.error(req,0,162,"not available")
        self.assertNotIn(req,self.s.history_requests)
        self.s.clock=reader.clock=lambda:101
        q=next(iter(self.s.quotes))
        self.s.error(q,0,354,"no stream")
        reader.snapshot()
        req=next(iter(self.s.history_requests))
        self.assertEqual(self.s.history_requests[req]["kind"],"intraday")
        self.s.historicalData(req,SimpleNamespace(date="102",close=1))
        self.s.historicalData(req,SimpleNamespace(date="bad",close=1))
        self.s.historicalData(req,SimpleNamespace(date="40",close=109))
        self.s.historicalDataEnd(req,"","")
        self.assertEqual(self.s.history_cache[("100","intraday")],{"40":"109"})
        self.s.historicalDataEnd(999,"","")
        self.s.clock=reader.clock=lambda:222
        reader.snapshot()
        req=next(iter(self.s.history_requests))
        self.s.clock=reader.clock=lambda:283
        self.s.request_quote_history({})
        self.s.client.cancelHistoricalData.assert_called_with(req)
        self.assertEqual(self.s.history_cache,{})
        self.assertEqual(self.s.history_attempts,{})
        self.s.client.reqHistoricalData.side_effect=RuntimeError()
        self.s.request_quote_history(self.s.positions)
        self.assertEqual(self.s.history_requests,{})

    def test_daily_pnl_error_and_account_change(self):
        reader=self.reader()
        self.s.client.reqPnLSingle=Mock()
        self.s.client.cancelPnLSingle=Mock(side_effect=RuntimeError())
        reader.snapshot()
        req=next(iter(self.s.pnl_requests))
        self.s.pnlSingle(req,10,-4,0,0,1)
        self.assertEqual(self.s.daily_pnl_values("OTHER"),{})
        self.s.error(req,0,354,"unavailable")
        self.assertEqual(self.s.daily_pnl_values("U123"),{})
        self.s.client.reqPnLSingle.side_effect=RuntimeError()
        self.s.subscribe_daily_pnl("OTHER",self.s.positions)
        self.s.client.cancelPnLSingle.assert_called_once_with(req)
        self.assertNotIn(req,self.s.pnl_requests)
        self.assertEqual(self.s.daily_pnl_values("OTHER"),{})

    def test_identity_handshake_does_not_download_positions(self):
        reader=self.reader()
        self.assertEqual(reader.authenticate(),'U123')
        self.assertEqual(self.s.client.account_requests,0)
        self.assertEqual(self.s.client.summary_requests,0)
        self.assertEqual(reader.snapshot()['nav_nzd'],'4000')
        self.assertEqual(self.s.client.account_requests,1)

    def test_leverage_uses_broker_aggregate_not_per_position_fx(self):
        reader=self.reader()
        reader.snapshot()
        self.s.values[("GrossPositionValue","NZD")]="3998"
        self.assertEqual(reader.snapshot()["leverage"],"0.9995")
        self.s.values[("Leverage","")]="1.0"
        self.s.values[("GrossPositionValue","NZD")]="3000"
        self.assertEqual(reader.snapshot()["leverage"],"1.0")
        # An invalid direct value falls back to the broker gross total.
        self.s.values[("Leverage","")]="NaN"
        self.assertEqual(reader.snapshot()["leverage"],"0.75")
        self.s.values.pop(("GrossPositionValue","NZD"))
        self.s.summary.pop(("GrossPositionValue","NZD"))
        self.s.values[("GrossPositionValue-S","NZD")]="4000"
        self.s.values[("GrossPositionValue","USD")]="3999"
        self.s.values[("Leverage-S","")]="1.0"
        self.assertIsNone(reader.snapshot()["leverage"])

    def test_official_leverage_optional_summary_does_not_block_nav(self):
        reader=self.reader()
        original=self.s.client.reqAccountUpdates
        def with_nav(subscribe,account):
            if subscribe:self.s.updateAccountValue("NetLiquidation","4000","NZD",account)
            original(subscribe,account)
        self.s.client.reqAccountUpdates=with_nav
        self.s.client.reqAccountSummary=Mock()
        result=reader.snapshot()
        self.assertEqual(result["nav_nzd"],"4000")
        self.assertIsNone(result["leverage"])
        self.s.client.reqAccountSummary.assert_called_once_with(self.s.summary_id,"All","NetLiquidation,GrossPositionValue,Leverage")
        self.s.accountSummary(self.s.summary_id,"OTHER","Leverage","9","")
        self.assertIsNone(reader.snapshot()["leverage"])
        self.s.accountSummary(self.s.summary_id,"U123","Leverage","1.0","")
        self.assertEqual(reader.snapshot()["leverage"],"1.0")
        self.assertEqual(self.s.client.reqAccountSummary.call_count,1)

    def test_leverage_rejects_invalid_aggregate_values_and_nonpositive_nav(self):
        from rad.tws import account_leverage
        from decimal import Decimal
        for raw in ("NaN","Infinity","-1","bad"):
            self.assertIsNone(account_leverage({}, {("Leverage",""):raw},Decimal("4000")))
        self.assertIsNone(account_leverage({}, {("Leverage",""):"1"},Decimal("0")))
        self.assertEqual(account_leverage({}, {("GrossPositionValue","NZD"):"0"},Decimal("4000")),"0")
        self.assertIsNone(account_leverage({}, {("Leverage",""):"1",("Leverage","NZD"):"2"},Decimal("4000")))

    def test_real_sdk_callback_adapter_and_no_order_interface(self):
        reader=self.reader();data=reader.snapshot()
        self.assertEqual(reader.account,'U123');self.assertFalse(reader.paper)
        self.assertEqual(data['nav_nzd'],'4000');self.assertEqual(data['cash']['USD']['fx_nzd'],'2')
        self.assertEqual(data['holdings'][0]['value_nzd'],'2000')
        self.assertEqual(data['holdings'][0]['unrealized_pnl_nzd'],'200')
        self.assertEqual(data['holdings'][0]['last_price'],'101')
        self.assertEqual(data['holdings'][0]['quote_status'],'实时行情')
        self.assertEqual(data['leverage'],'0.5')
        self.assertFalse(self.s.client.subscribed[0][3]);self.assertFalse(self.s.client.subscribed[0][4])
        self.assertEqual(self.s.client.subscribed[0][1].exchange,'SMART')
        reader.snapshot();self.assertEqual(len(self.s.client.subscribed),1)
        self.assertEqual(self.s.client.account_requests,1)
        self.assertEqual(self.s.client.summary_requests,1)
        for method in ('submit','cancel','whatif','reply'):
            self.assertFalse(hasattr(reader,method));self.assertFalse(hasattr(self.s,method))
        self.assertTrue(diagnose_runtime(reader)['read_only'])

    def test_delayed_or_stale_prices_are_not_labelled_realtime(self):
        reader=self.reader();reader.snapshot();req=next(iter(self.s.quotes))
        self.s.marketDataType(req,3);self.s.tickPrice(req,68,88,None)
        self.assertEqual(reader.snapshot()['holdings'][0]['quote_status'],'延迟行情')
        self.assertEqual(reader.snapshot()['holdings'][0]['last_price'],'88')
        self.s.marketDataType(req,1);self.s.error(req,0,354,'private account data')
        self.assertIsNone(reader.snapshot()['holdings'][0]['last_price'])
        self.s.quotes[req].pop('error');reader.clock=lambda:200
        self.assertNotEqual(reader.snapshot()['holdings'][0]['quote_status'],'实时行情')
        self.s.tickPrice(req,4,-1,None);self.s.tickPrice(999,4,12,None)
        self.s.marketDataType(999,1)

    def test_missing_fx_does_not_fabricate_valuation_and_empty_positions_unsubscribe(self):
        reader=self.reader();reader.snapshot()
        self.s.values.pop(('ExchangeRate','USD'),None)
        self.s.values.pop(('SettledCash','USD'),None)
        data=reader.snapshot();self.assertIsNone(data['holdings'][0]['value_nzd'])
        self.assertIsNone(data['holdings'][0]['unrealized_pnl_nzd'])
        # Official account-wide leverage does not depend on an individual FX quote.
        self.assertEqual(data['leverage'],'0.5');self.assertIsNone(data['cash']['USD']['settled'])
        self.s.subscribe({});self.assertEqual(self.s.quotes,{})
        self.assertEqual(len(self.s.client.cancelled),1)

    def test_scope_base_currency_and_invalid_config_rejected(self):
        for account,port in [('invalid',4001),(None,443),(None,True)]:
            with self.assertRaises(Rejected):TWSReader(account,port)
        reader=self.reader();self.s.accounts=['U1','U2']
        with self.assertRaises(Rejected):reader.ready()
        self.s.accounts=['NOT-AN-ACCOUNT']
        with self.assertRaises(Rejected):reader.ready()
        reader.account='U2';self.s.accounts=['U1']
        with self.assertRaises(Rejected):reader.ready()
        reader=self.reader();self.s.client.reqAccountSummary=lambda req,g,t:(
            self.s.accountSummary(req,'U123','NetLiquidation','1','USD'),self.s.accountSummaryEnd(req))
        with self.assertRaises(Rejected):reader.snapshot()
        reader=self.reader();reader.snapshot()
        self.s.values.pop(('CashBalance','NZD'),None)
        self.assertNotIn('NZD',reader.snapshot()['cash'])
        self.s.values.pop(('CashBalance','USD'),None)
        data=reader.snapshot()
        self.assertTrue(data['authenticated'])
        self.assertEqual(data['cash'],{})
        self.assertIsNone(data['cash_total_nzd'])
        self.assertIsInstance(configured_broker({'broker_kind':'tws','gateway_port':4002}),TWSReader)

    def test_prefixed_ledger_and_account_cash_total(self):
        reader=self.reader()
        reader.snapshot()
        self.s.values={
            ("CashBalance","NZD"):"9999",
            ("TotalCashValue","NZD"):"-150",
            ("$LEDGER-CashBalance","USD"):"-100",
            ("$LEDGER-TotalCashBalance","USD"):"-900",
            ("$LEDGER-TotalCashBalance","NZD"):"50",
            ("$LEDGER-CashBalance","BASE"):"-150",
            ("$LEDGER-ExchangeRate","USD"):"2",
            ("$LEDGER-SettledCash","USD"):"-110",
        }
        data=reader.snapshot()
        self.assertEqual(data["cash"]["USD"],{"balance":"-100","settled":"-110","fx_nzd":"2"})
        self.assertEqual(data["cash"]["NZD"]["balance"],"50")
        self.assertEqual(set(data["cash"]),{"NZD","USD"})
        self.assertEqual(data["cash_total_nzd"],"-150")
        self.assertEqual(data["holdings"][0]["value_nzd"],"2000")
        self.s.values.pop(("TotalCashValue","NZD"))
        self.assertEqual(reader.snapshot()["cash_total_nzd"],"-150")
        self.s.values={("TotalCashBalance","USD"):"100",("ExchangeRate","USD"):"2"}
        self.assertEqual(reader.snapshot()["cash_total_nzd"],"200")
        self.s.values={("TotalCashValue","NZD"):"0"}
        data=reader.snapshot()
        self.assertEqual(data["cash"],{})
        self.assertEqual(data["cash_total_nzd"],"0")

    def test_live_stock_mark_and_timestamp_not_overwritten_by_other_tick(self):
        reader=self.reader()
        reader.snapshot()
        row=self.s.positions['100'];row['contract'].secType='STK'
        req=next(iter(self.s.quotes))
        data=reader.snapshot()
        self.assertEqual(data['positions_value_nzd'],'2020')
        self.assertEqual(data['live_mark_count'],1)
        self.assertEqual(data['nav_nzd'],'4000')
        self.s.marketDataType(req,3);self.s.tickPrice(req,68,103,None)
        data=reader.snapshot()
        self.assertEqual(data["positions_value_nzd"],"2060")
        self.assertEqual(data["delayed_mark_count"],1)
        self.assertEqual(data["live_mark_count"],0)
        self.s.marketDataType(req,1);self.s.tickPrice(req,4,101,None)
        self.assertEqual(reader.history_identity(),'U123')
        reader.clock=lambda:200
        self.s.clock=lambda:200
        self.s.tickPrice(req,1,99,None)
        data=reader.snapshot()
        self.assertEqual(data['live_mark_count'],0)
        self.assertEqual(data['positions_value_nzd'],'2020')
        self.assertEqual(data['last_mark_count'],1)
        self.assertEqual(data['holdings'][0]['quote_status'],'最近成交价')
        self.s.marketDataType(req,4);self.s.tickPrice(req,68,104,None)
        data=reader.snapshot()
        self.assertEqual(data['positions_value_nzd'],'2080')
        self.assertEqual(data['last_mark_count'],1)
        self.assertEqual(data['holdings'][0]['quote_status'],'收盘行情')
        self.s.marketDataType(req,1);self.s.tickPrice(req,4,105,None)
        data=reader.snapshot()
        self.assertEqual(data['positions_value_nzd'],'2100')
        self.assertEqual(data['live_mark_count'],1)
        self.s.connectionClosed()
        self.assertIsNone(reader.history_identity())

    def test_position_change_requires_real_close_and_last(self):
        reader=self.reader();reader.snapshot()
        req=next(iter(self.s.quotes))
        self.assertIsNone(reader.snapshot()['holdings'][0]['change_percent'])
        self.s.tickPrice(req,9,100,None)
        self.assertEqual(float(reader.snapshot()['holdings'][0]['change_percent']),1.0)
        self.s.marketDataType(req,3);self.s.tickPrice(req,68,95,None)
        self.assertIsNone(reader.snapshot()['holdings'][0]['change_percent'])
        self.s.tickPrice(req,75,100,None)
        self.assertEqual(float(reader.snapshot()['holdings'][0]['change_percent']),-5.0)

    def test_new_broker_position_value_supersedes_stale_trade(self):
        reader=self.reader()
        reader.snapshot()
        row=self.s.positions["100"]
        row["contract"].secType="STK"
        req=next(iter(self.s.quotes))
        self.s.marketDataType(req,1);self.s.tickPrice(req,4,101,None)
        self.assertEqual(reader.snapshot()["holdings"][0]["marked_value_nzd"],"2020")
        reader.clock=lambda:200;self.s.clock=lambda:200
        self.s.updatePortfolio(row["contract"],10,109,1090,100,90,0,"U123")
        data=reader.snapshot()["holdings"][0]
        self.assertEqual(data["marked_value_nzd"],"2180")
        self.assertEqual(data["quote_status"],"券商市值")
        self.assertEqual(data["market_price"],"109")
        self.assertIsNone(data["last_price"])
        self.assertIsNone(data["change_percent"])
        self.s.tickPrice(req,4,110,None)
        data=reader.snapshot()["holdings"][0]
        self.assertEqual(data["marked_value_nzd"],"2200")
        self.assertEqual(data["market_price"],"110")
        self.assertEqual(data["last_price"],"110")

    def test_missing_quote_uses_broker_price_without_inventing_change(self):
        reader=self.reader()
        reader.snapshot()
        row=self.s.positions["100"]
        row["contract"].secType="STK"
        req=next(iter(self.s.quotes))
        self.s.marketDataType(req,3)
        self.s.updatePortfolio(row["contract"],10,125.5,1255,100,255,0,"U123")
        data=reader.snapshot()["holdings"][0]
        self.assertEqual(data["market_price"],"125.5")
        self.assertEqual(data["marked_value_nzd"],"2510")
        self.assertIsNone(data["last_price"])
        self.assertIsNone(data["change_percent"])
        self.s.updatePortfolio(row["contract"],10,-1,1255,100,255,0,"U123")
        self.assertIsNone(reader.snapshot()["holdings"][0]["market_price"])

    def test_callbacks_filter_other_accounts_and_connection_loss(self):
        s=session();s.selected='U123'
        s.accountSummaryEnd(0);s.accountDownloadEnd('OTHER')
        s.updateAccountValue('CashBalance','99','USD','OTHER')
        s.updatePortfolio(contract(),1,1,1,1,1,1,'OTHER')
        self.assertEqual(s.values,{});self.assertEqual(s.positions,{})
        s.error(-1,0,1100,'private details');self.assertFalse(s.connected())
        with self.assertRaises(Rejected):s.wait(s.handshake)
        reader=TWSReader(factory=lambda *args:(_ for _ in ()).throw(Rejected('private')))
        self.assertEqual(reader.diagnostics()['code'],'gateway_unavailable')
        s=session();s.account_end.clear()
        with self.assertRaises(Rejected):s.wait(s.account_end)

    def test_heartbeat_detects_silent_socket_and_upstream_loss(self):
        now=[100]
        s=Session(clock=lambda:now[0],timeout=.01)
        s.client=ReadClient(s)
        s.nextValidId(1);s.managedAccounts("U123,")
        reader=TWSReader(factory=lambda *_:s,clock=lambda:now[0])
        reader.snapshot()
        self.assertEqual(s.heartbeat_reply,100)
        now[0]=101;s.client.reqCurrentTime=Mock()
        reader.snapshot();s.client.reqCurrentTime.assert_called_once()
        now[0]=103;reader.snapshot();s.client.reqCurrentTime.assert_called_once()
        now[0]=104
        with self.assertRaisesRegex(Rejected,"断开连接"):reader.snapshot()
        self.assertIsNone(reader.history_identity())
        s=session();s.error(-1,0,1100,"private")
        self.assertFalse(s.connected());self.assertTrue(s.upstream_down)
        s.error(-1,0,1102,"private")
        self.assertFalse(s.upstream_down);self.assertTrue(s.dead)

    def test_upstream_2110_invalidates_cached_account_and_market_farm_loss(self):
        reader=self.reader();reader.snapshot()
        self.s.positions["100"]["contract"].secType="STK"
        req=next(iter(self.s.quotes))
        self.assertEqual(reader.snapshot()["positions_value_nzd"],"2020")
        self.s.error(-1,0,2103,"private farm")
        data=reader.snapshot()
        self.assertTrue(data["market_data_down"])
        self.assertEqual(data["live_mark_count"],0)
        self.assertEqual(data["positions_value_nzd"],"2000")
        self.s.error(-1,0,2104,"private farm")
        self.assertFalse(reader.snapshot()["market_data_down"])
        self.assertEqual(reader.snapshot()["live_mark_count"],0)
        self.s.tickPrice(req,4,108,None)
        self.assertEqual(reader.snapshot()["positions_value_nzd"],"2160")
        self.s.error(-1,0,2110,"private")
        self.assertIsNone(reader.history_identity())
        self.assertFalse(self.s.dead)
        with self.assertRaises(Rejected) as error:reader.snapshot()
        self.assertEqual(error.exception.code,"broker_upstream_unavailable")
        self.assertTrue(self.s.client.isConnected())
        self.s.error(-1,0,1102,"private")
        self.assertTrue(self.s.dead)
        s=session();s.error(-1,0,2100,"private")
        self.assertFalse(s.connected())

    def test_upstream_outage_retries_local_sdk_with_cooldown(self):
        from rad.tws import failure
        now=[100]
        factory=Mock(side_effect=failure("broker_upstream_unavailable","upstream unavailable"))
        reader=TWSReader(factory=factory,clock=lambda:now[0])
        for _ in range(3):
            with self.assertRaises(Rejected):reader.snapshot()
        self.assertEqual(factory.call_count,1)
        now[0]=131
        with self.assertRaises(Rejected):reader.snapshot()
        self.assertEqual(factory.call_count,2)

    def test_attended_initial_upstream_retry_does_not_wait_thirty_seconds(self):
        from rad.tws import failure
        now=[100]
        factory=Mock(side_effect=[failure("broker_upstream_unavailable","upstream unavailable"),session()])
        reader=TWSReader(factory=factory,clock=lambda:now[0])
        with self.assertRaises(Rejected):reader.authenticate()
        now[0]=101
        with self.assertRaises(Rejected):reader.authenticate()
        self.assertEqual(factory.call_count,1)
        now[0]=102
        self.assertEqual(reader.authenticate(),"U123")
        self.assertEqual(factory.call_count,2)

    def test_attended_initial_upstream_socket_recovers_without_long_grace(self):
        now=[100]
        old=Session(clock=lambda:now[0])
        old.client=ReadClient(old)
        fresh=session()
        factory=Mock(side_effect=[old,fresh])
        reader=TWSReader(factory=factory,clock=lambda:now[0])
        with self.assertRaises(Rejected):reader.authenticate()
        old.error(-1,0,1100,"private")
        now[0]=102
        with self.assertRaises(Rejected):reader.authenticate()
        self.assertEqual(factory.call_count,1)
        now[0]=103
        self.assertEqual(reader.authenticate(),"U123")
        self.assertFalse(old.client.alive)
        self.assertEqual(factory.call_count,2)

    def test_slow_mobile_approval_callbacks_reuse_socket_until_identity_verified(self):
        now=[100]
        s=session();s.handshake.clear();s.managed.clear()
        s.client.disconnect=Mock(wraps=s.client.disconnect)
        factory=Mock(return_value=s)
        reader=TWSReader(factory=factory,clock=lambda:now[0])
        for t in (100,105,110,125):
            now[0]=t
            with self.assertRaises(Rejected) as error:reader.authenticate()
            self.assertEqual(error.exception.code,"handshake_timeout")
            self.assertIsNone(reader.history_identity())
        s.managedAccounts("U123,")
        with self.assertRaises(Rejected):reader.authenticate()
        self.assertIsNone(reader.history_identity())
        s.nextValidId(1)
        self.assertEqual(reader.authenticate(),"U123")
        factory.assert_called_once()
        s.client.disconnect.assert_not_called()
        self.assertEqual(s.client.account_requests,0)
        self.assertEqual(s.client.summary_requests,0)

    def test_pending_handshake_has_bounded_lifetime_and_retries_cleanly(self):
        now=[100]
        s=session();s.managed.clear()
        fresh=session()
        factory=Mock(side_effect=[s,fresh])
        reader=TWSReader(factory=factory,clock=lambda:now[0])
        for t in (100,129,130):
            now[0]=t
            with self.assertRaises(Rejected) as error:reader.authenticate()
            self.assertEqual(error.exception.code,"account_auth_timeout")
        self.assertFalse(s.client.alive)
        self.assertIsNone(reader.session)
        with self.assertRaises(Rejected):reader.authenticate()
        self.assertEqual(factory.call_count,1)
        now[0]=131
        self.assertEqual(reader.authenticate(),"U123")
        self.assertEqual(factory.call_count,2)

    def test_handshake_retry_cooldown_preserves_error_code(self):
        from rad.tws import failure
        now=[100]
        factory=Mock(side_effect=failure("handshake_timeout","handshake"))
        reader=TWSReader(factory=factory,clock=lambda:now[0])
        for _ in range(3):
            with self.assertRaises(Rejected) as error:reader.authenticate()
            self.assertEqual(error.exception.code,"handshake_timeout")
        self.assertEqual(factory.call_count,1)
        now[0]=101
        with self.assertRaises(Rejected):reader.authenticate()
        self.assertEqual(factory.call_count,2)

    def test_expired_shared_handshake_deadline_does_not_wait_again(self):
        import time
        s=session();s.timeout=10;s.managed.clear()
        started=time.monotonic()
        with self.assertRaises(Rejected) as error:
            s.wait(s.managed,"账户授权",started-1)
        self.assertEqual(error.exception.code,"account_auth_timeout")
        self.assertLess(time.monotonic()-started,0.5)

    def test_initial_download_timeout_discards_partial_session(self):
        s=session()
        s.client.reqAccountUpdates=lambda *args:None
        with self.assertRaisesRegex(Rejected,"账户及持仓下载"):
            s.fetch('U123')
        self.assertFalse(s.connected())
        self.assertIsNone(s.subscribed_account)

    def test_completed_account_download_with_nzd_nav_never_waits_for_summary(self):
        reader=self.reader()
        original=self.s.client.reqAccountUpdates
        def with_nav(subscribe,account):
            if subscribe:
                self.s.updateAccountValue("NetLiquidation","4000","NZD",account)
                self.s.updateAccountValue("GrossPositionValue","2000","NZD",account)
                self.s.updateAccountValue("NetLiquidation-S","9999","NZD",account)
                self.s.updateAccountValue("NetLiquidationByCurrency","9999","USD",account)
            original(subscribe,account)
        self.s.client.reqAccountUpdates=with_nav
        self.s.client.reqAccountSummary=Mock(side_effect=AssertionError("unnecessary summary request"))
        self.assertEqual(reader.snapshot()["nav_nzd"],"4000")
        self.s.updateAccountValue("NetLiquidation","4100","NZD","U123")
        self.assertEqual(reader.snapshot()["nav_nzd"],"4100")
        self.s.client.reqAccountSummary.assert_not_called()

    def test_disconnected_sdk_wait_fails_without_full_timeout(self):
        import time
        s=session();s.timeout=10
        s.connectionClosed();s.handshake.clear()
        started=time.monotonic()
        with self.assertRaisesRegex(Rejected,"API 握手"):s.wait(s.handshake,"API 握手")
        self.assertLess(time.monotonic()-started,1)
    def test_summary_timeout_is_distinct_and_disconnects(self):
        s=session()
        s.client.reqAccountSummary=lambda *args:None
        with self.assertRaisesRegex(Rejected,"净值下载"):
            s.fetch('U123')
        self.assertFalse(s.connected())

    def test_official_sdk_is_pinned_and_callbacks_support_current_protobuf_decoder(self):
        from ibapi.wrapper import EWrapper
        from ibapi.client import EClient
        from ibapi.decoder import Decoder
        from ibapi.protobuf.NextValidId_pb2 import NextValidId
        s=session();s.handshake.clear();wrapper=EWrapper()
        for name in CALLBACKS:setattr(wrapper,name,getattr(s,name))
        payload=NextValidId(orderId=42).SerializeToString()
        Decoder(wrapper,200).processNextValidIdMsgProtoBuf(payload)
        self.assertTrue(s.handshake.is_set())
        fake=Mock();fake.connect.side_effect=OSError('test socket unavailable')
        with patch('ibapi.client.EClient',return_value=fake),patch('rad.tws.threading.Thread'):
            with self.assertRaises(Rejected):sdk_session(4001)
            fake.disconnect.assert_called_once()
