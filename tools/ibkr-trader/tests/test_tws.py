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

    def test_manual_api_generation_requires_verified_sdk_and_advances_on_real_reconnect(self):
        sessions=[session(),session()]
        now=[100]
        reader=TWSReader(factory=lambda port,clock:sessions.pop(0),clock=lambda:now[0])
        self.assertIsNone(reader.manual_api_generation())
        reader.ready()
        original=reader.session
        first=reader.manual_api_generation()
        self.assertIs(type(first),int)
        original.error(-1,0,1100,"upstream disconnected")
        self.assertIsNone(reader.manual_api_generation())
        original.error(-1,0,1102,"upstream restored")
        with self.assertRaises(Rejected):reader.ready()
        self.assertIsNone(reader.manual_api_generation())
        self.assertFalse(original.client.alive)
        with self.assertRaises(Rejected):reader.ready()
        self.assertEqual(len(sessions),1)
        now[0]+=2
        reader.ready()
        self.assertGreater(reader.manual_api_generation(),first)
        self.assertEqual(reader.manual_api_state(),"unverified")
        self.assertIsNot(reader.session,original)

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
        self.s.clock=reader.clock=lambda:1001
        self.s.tickPrice(req,68,106,None)
        self.s.tickString(req,88,"101")
        self.assertEqual(reader.snapshot()["estimated_nav_nzd"],"4120")

    def test_mark_only_tick_and_secondary_summary_do_not_redate_official_nav(self):
        reader=self.reader()
        self.assertEqual(reader.snapshot()["nav_timestamp"],"100")
        self.s.clock=reader.clock=lambda:110
        self.s.updateAccountValue("NetLiquidation","4100","NZD","U123")
        self.s.clock=reader.clock=lambda:120
        self.s.accountSummary(self.s.summary_id,"U123","NetLiquidation","4000","NZD")
        self.s.clock=reader.clock=lambda:130
        self.s.tickPrice(next(iter(self.s.quotes)),4,105,None)
        data=reader.snapshot()
        self.assertEqual((data["nav_nzd"],data["nav_timestamp"]),("4100","110"))
        self.assertEqual((data["estimated_nav_nzd"],data["quote_timestamp"]),("4200","130"))
        self.assertEqual(data["timestamp"],"120")
        # A later callback during quote subscription belongs to the next poll.
        self.s.clock=reader.clock=lambda:140
        self.s.subscribe=lambda positions:self.s.updateAccountValue("NetLiquidation","4150","NZD","U123")
        first=reader.snapshot()
        self.assertEqual((first["nav_nzd"],first["nav_timestamp"]),("4100","110"))
        second=reader.snapshot()
        self.assertEqual((second["nav_nzd"],second["nav_timestamp"]),("4150","140"))

    def test_broker_pnl_mark_drives_value_price_and_change_instead_of_delayed_trade(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        reader=self.reader()
        now=int(datetime(2026,12,10,11,0,tzinfo=ZoneInfo("America/New_York")).timestamp())
        self.s.clock=reader.clock=lambda:now
        self.s.client.reqPnLSingle=Mock()
        self.s.client.reqMarketDataType=Mock()
        self.s.market_data_mode_pending=True
        reader.snapshot()
        self.s.client.reqMarketDataType.assert_called_once_with(3)
        q=next(iter(self.s.quotes))
        req=next(iter(self.s.pnl_requests))
        self.s.marketDataType(q,3)
        self.s.tickPrice(q,68,88,None)
        self.s.tickString(q,88,str(now-900))
        self.s.tickPrice(q,75,100,None)
        self.s.history_cache[("100","daily")]={"20261209":"105"}
        # Base currency P&L implies 1800 cost, consistent with ten shares
        # at 90 in local currency and an FX rate of 2.
        self.s.pnlSingle(req,10,-14,360,0,2160)
        data=reader.snapshot()
        p=data["holdings"][0]
        self.assertEqual((p["return_source"],p["return_timestamp"]),("IBKR P&L",now))
        self.assertEqual(float(p["marked_value_local"]),1080)
        self.assertEqual(float(p["marked_value_nzd"]),2160)
        self.assertEqual(float(p["unrealized_pnl_nzd"]),360)
        self.assertEqual(float(data["estimated_nav_nzd"]),4160)
        self.assertEqual((data["pnl_mark_count"],data["mark_timestamp"]),(1,now))
        self.assertEqual(p["regular_price"],"108")
        self.assertEqual(p["regular_reference"],"100")
        self.assertEqual(float(p["regular_change_percent"]),8)
        self.assertEqual((p["regular_source"],p["change_timestamp"],p["change_time_kind"]),("IBKR mark",now,"mark"))
        self.assertEqual(p["daily_pnl_nzd"],"-14")
        self.assertEqual(p["daily_pnl_date"],"2026-12-10")
        self.assertEqual(float(p["market_price"]),108)
        self.assertEqual(float(p["change_percent"]),8)
        # A price-only broker valuation still works during the daily reset.
        self.s.pnlSingle(req,10,1.7976931348623157e308,90,0,990)
        p=reader.snapshot()["holdings"][0]
        self.assertEqual(p["marked_value_local"],"990")
        self.assertIsNone(p["daily_pnl_nzd"])
        self.assertIsNone(p["daily_pnl_timestamp"])
        self.assertEqual(float(p["market_price"]),99)
        self.assertEqual(float(p["change_percent"]),-1)
        # No valid fresh P&L. A delayed trade from before the portfolio
        # callback must not overwrite the newer broker mark.
        self.s.clock=reader.clock=lambda:now+11
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["return_source"],p["marked_value_local"]),("IBKR portfolio","1000"))
        self.assertEqual(p["last_price"],"88")
        self.assertEqual(float(p["market_price"]),100)
        self.assertEqual(float(p["change_percent"]),0)
        self.s.client.reqMarketDataType.assert_called_once()

    def test_fresh_pnl_mark_beats_delayed_trade_and_history_in_active_sessions(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        for hour,phase,regular in ((5,"Pre-market","105"),(17,"After-hours","110"),(20,"Early","110"),(22,"Overnight","110")):
            with self.subTest(phase=phase):
                reader=self.reader()
                now=int(datetime(2026,12,10,hour,35,tzinfo=ZoneInfo("America/New_York")).timestamp())
                self.s.clock=reader.clock=lambda:now
                self.s.client.reqPnLSingle=Mock()
                reader.snapshot()
                q=next(iter(self.s.quotes));req=next(iter(self.s.pnl_requests))
                self.s.marketDataType(q,3)
                self.s.tickPrice(q,68,88,None)
                self.s.tickString(q,88,str(now-900))
                self.s.history_cache[("100","daily")]={"20261208":"100","20261209":"105","20261210":"110"}
                self.s.history_cache[("100","intraday")]={str(now-120):"103"}
                self.s.pnlSingle(req,10,-14,360,0,2160)
                p=reader.snapshot()["holdings"][0]
                self.assertEqual(p["quote_phase"],phase)
                self.assertEqual(p["regular_price"],regular)
                self.assertEqual((p["extended_price"],p["extended_source"]),("108","IBKR mark"))
                self.assertAlmostEqual(float(p["extended_change_percent"]),(108/float(regular)-1)*100)
                self.assertEqual(float(p["market_price"]),108)
                self.assertEqual(p["change_time_kind"],"mark")
                self.s.pnlSingle(req,9,-44,360,0,2160)
                p=reader.snapshot()["holdings"][0]
                self.assertIsNone(p["daily_pnl_nzd"])
                self.assertNotEqual(p["return_source"],"IBKR P&L")

    def test_daily_pnl_date_excludes_ambiguous_reset_and_stale_callbacks(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from rad.tws import daily_pnl_date
        def t(day,hour,minute):
            return datetime(2026,12,day,hour,minute,tzinfo=ZoneInfo("America/New_York")).timestamp()
        for now in (t(10,4,0),t(10,12,0),t(10,19,49)):
            self.assertEqual(daily_pnl_date(now,now,contract()),"2026-12-10")
        for now in (t(10,3,59),t(10,19,50),t(10,21,0),t(12,12,0)):
            self.assertIsNone(daily_pnl_date(now,now,contract()))
        self.assertIsNone(daily_pnl_date(t(10,4,0),t(10,3,59),contract()))
        self.assertIsNone(daily_pnl_date(t(10,12,0),t(10,11,58),contract()))
        self.assertIsNone(daily_pnl_date(t(10,12,0),t(10,12,0),contract(currency="NZD")))

    def test_portfolio_mark_rejects_mismatches_stale_values_and_unset_doubles(self):
        reader=self.reader()
        self.s.client.reqPnLSingle=Mock()
        reader.snapshot()
        req=next(iter(self.s.pnl_requests))
        for size,unrealized,value in ((9,100,1000),(10,-500,1000),(10,1000,1000),
                                      (10,1.7976931348623157e308,1000),(10,100,0),(10,100,float("nan"))):
            self.s.pnlSingle(req,size,10,unrealized,0,value)
            p=reader.snapshot()["holdings"][0]
            self.assertEqual((p["marked_value_local"],p["return_source"]),("1010","Streaming"))
        # A live session print is a better price observation than an account mark.
        self.s.pnlSingle(req,10,5,-100,0,800)
        self.assertEqual(reader.snapshot()["holdings"][0]["marked_value_local"],"1010")
        q=next(iter(self.s.quotes))
        self.s.marketDataType(q,3)
        self.assertEqual(reader.snapshot()["holdings"][0]["marked_value_local"],"800")
        self.s.marketDataType(q,1);self.s.tickPrice(q,4,101,None)
        self.s.error(req,0,354,"unavailable")
        self.assertEqual(reader.snapshot()["holdings"][0]["marked_value_local"],"1010")

    def test_trade_time_does_not_leak_between_price_ticks_or_feed_modes(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        reader=self.reader()
        now=int(datetime(2026,12,10,9,30,5,tzinfo=ZoneInfo("America/New_York")).timestamp())
        self.s.clock=reader.clock=lambda:now
        reader.snapshot()
        q=next(iter(self.s.quotes))
        self.s.tickPrice(q,9,100,None)
        self.s.tickString(q,45,str(now-30))
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["regular_price"],p["regular_source"],p["change_time_kind"]),(None,None,None))
        self.s.tickString(q,45,str(now-1))
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["regular_price"],p["change_timestamp"]),("101",now-1))
        self.s.marketDataType(q,3)
        self.s.tickPrice(q,68,99,None)
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["regular_price"],p["regular_source"],p["change_time_kind"]),("100","IBKR mark","mark"))
        self.s.marketDataType(q,1)
        self.s.clock=reader.clock=lambda:now+180
        self.s.tickPrice(q,4,102,None)
        self.s.tickString(q,45,str(now-300))
        self.assertIsNone(reader.snapshot()["holdings"][0]["regular_price"])
        self.s.clock=reader.clock=lambda:now+185
        self.s.tickPrice(q,4,104,None)
        for value in ("bad","0",str(now+200)):
            self.s.tickString(q,45,value)
        self.s.tickString(999,45,str(now))
        self.s.tickString(q,99,str(now))
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["regular_price"],p["change_timestamp"],p["change_time_kind"]),("104",now+185,"received"))

    def test_silent_position_subscription_recovers_without_restarting_gateway(self):
        reader=self.reader()
        self.s.client.reqPnLSingle=Mock(side_effect=[RuntimeError(),None])
        self.s.client.cancelPnLSingle=Mock()
        reader.snapshot()
        original=next(iter(self.s.pnl_requests))
        self.s.clock=reader.clock=lambda:219
        reader.snapshot()
        self.s.client.reqPnLSingle.assert_called_once()
        self.s.clock=reader.clock=lambda:220
        reader.snapshot()
        current=next(iter(self.s.pnl_requests))
        self.assertNotEqual(current,original)
        self.s.client.cancelPnLSingle.assert_called_once_with(original)
        self.s.pnlSingle(original,10,1,200,0,1100)
        self.assertNotIn(original,self.s.pnl_requests)
        self.s.pnlSingle(current,10,1,300,0,1200)
        self.assertEqual(reader.snapshot()["holdings"][0]["marked_value_local"],"1200")
        self.assertEqual(self.s.client.account_requests,1)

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
        self.assertEqual(quote_session_details(t(12,12),None,None,None,d,{})["extended_session"],"Closed")
        self.assertIsNone(quote_session_details(t(12,12),None,None,None,d,{})["regular_price"])
        self.assertEqual(quote_session_details(t(12,12),None,None,None,{**d,"20261211":"116"},{})["regular_price"],"116")

    def test_closed_market_retains_last_after_hours_trade_and_does_not_mix_bases(self):
        from rad.tws import quote_session_details
        from datetime import datetime
        from zoneinfo import ZoneInfo
        def t(day,h,m=0):return int(datetime(2026,12,day,h,m,tzinfo=ZoneInfo("America/New_York")).timestamp())
        closes={"20261217":"275.29","20261218":"278.61"}
        # Friday's actual last after-hours print remains meaningful on Saturday.
        closed=t(19,12)
        r=quote_session_details(closed,"280.379",t(18,19,59),3,closes,{},trade_time=t(18,19,44))
        self.assertEqual((r["quote_phase"],r["regular_price"],r["extended_session"],r["extended_price"],r["extended_source"]),
                         ("Closed","278.61","After-hours","280.379","Last trade"))
        self.assertAlmostEqual(float(r["regular_change_percent"]),(278.61/275.29-1)*100)
        self.assertAlmostEqual(float(r["extended_change_percent"]),(280.379/278.61-1)*100)
        # A newer, verified after-hours bar wins over an older delayed print.
        r=quote_session_details(closed,"280.379",t(18,19,59),3,closes,{str(t(18,19,58)):"280.5"},trade_time=t(18,19,44))
        self.assertEqual((r["extended_price"],r["extended_source"]),("280.5","Historical"))
        # Never assign a same-named session from an earlier day to today's phase.
        stale=quote_session_details(closed,"999",closed,1,closes,{},trade_time=t(17,19,59))
        self.assertIsNone(stale["extended_price"])
        self.assertEqual(stale["extended_session"],"Closed")
        self.assertIsNone(quote_session_details(closed,"999",closed,1,closes,{})["extended_change_percent"])
        # A missing Friday close cannot silently substitute Thursday's close.
        missing=quote_session_details(closed,None,None,None,{"20261217":"275.29"},{str(t(18,19,58)):"280.5"})
        self.assertIsNone(missing["extended_change_percent"])
        self.assertIsNone(missing["regular_price"])

    def test_closed_market_queries_last_trading_day_and_keeps_after_hours_print(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        def t(day,h,m=0):return int(datetime(2026,12,day,h,m,tzinfo=ZoneInfo("America/New_York")).timestamp())
        reader=self.reader();self.s.clock=reader.clock=lambda:t(18,19,59)
        reader.snapshot()
        self.s.history_cache[("100","daily")]={"20261217":"100","20261218":"105"}
        req=next(iter(self.s.quotes))
        self.s.tickPrice(req,4,106,None);self.s.tickString(req,45,str(t(18,19,58)))
        p=reader.snapshot()["holdings"][0]
        self.assertEqual(p["extended_price"],"106")
        # Frozen mode changes clear tick fields. Keep verified previous print.
        self.s.marketDataType(req,4)
        self.s.clock=reader.clock=lambda:t(19,12)
        self.s.client.reqHistoricalData=Mock()
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["regular_price"],p["extended_price"],p["extended_source"]),("105","106","Last trade"))
        self.s.clock=reader.clock=lambda:t(19,12,1)
        reader.snapshot()
        call=self.s.client.reqHistoricalData.call_args.args
        self.assertEqual((call[2],call[3],call[4],call[6]),("20261219 01:00:00 UTC","1 D","1 min",0))
        self.s.after_hours_trades.clear()
        p=reader.snapshot()["holdings"][0]
        self.assertEqual((p["extended_session"],p["extended_source"]),("Closed","Last mark"))
        self.assertAlmostEqual(float(p["extended_change_percent"]),(100/105-1)*100)

    def test_holiday_and_early_close_session_boundaries(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        def t(day,h):return datetime(2026,12,day,h,tzinfo=ZoneInfo("America/New_York")).timestamp()
        for day,h,phase in ((24,12,"Regular"),(24,13,"After-hours"),(24,17,"Closed"),
                            (24,22,"Closed"),(25,12,"Closed"),(27,18,"Early")):
            self.assertEqual(us_market_session(t(day,h)),phase)

    def test_partial_daily_bar_cannot_become_the_after_hours_reference(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from rad.tws import quote_session_details
        reader=self.reader()
        self.s.client.reqHistoricalData=Mock()
        t=datetime(2026,12,10,15,58,tzinfo=ZoneInfo("America/New_York")).timestamp()
        self.s.clock=reader.clock=lambda:t
        reader.snapshot()
        req=next(iter(self.s.history_requests))
        self.s.clock=reader.clock=lambda:t+300
        for day,close in (("20261209",100),("20261210",110)):
            self.s.historicalData(req,SimpleNamespace(date=day,close=close))
        self.s.historicalDataEnd(req,"","")
        bars=self.s.history_cache[("100","daily")]
        self.assertEqual(bars,{"20261209":"100"})
        pending=quote_session_details(t+300,"126",t+300,1,bars,{})
        self.assertIsNone(pending["regular_price"])
        self.assertIsNone(pending["extended_change_percent"])
        self.s.request_quote_history(self.s.positions)
        req=next(iter(self.s.history_requests))
        for day,close in (("20261209",100),("20261210",120)):
            self.s.historicalData(req,SimpleNamespace(date=day,close=close))
        self.s.historicalDataEnd(req,"","")
        final=quote_session_details(t+300,"126",t+300,1,self.s.history_cache[("100","daily")],{})
        self.assertEqual(float(final["extended_change_percent"]),5)
        self.assertEqual(float(final["regular_change_percent"]),20)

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
        # Model the broker returning its aggregate on the complete refresh,
        # rather than expecting a stale cached value to survive re-subscription.
        original=self.s.client.reqAccountUpdates
        def with_aggregate(subscribe,account):
            if subscribe:
                self.s.updateAccountValue("GrossPositionValue","3998","NZD",account)
            original(subscribe,account)
        self.s.client.reqAccountUpdates=with_aggregate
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
        self.assertEqual(data['holdings'][0]['unrealized_pnl_nzd'],'220')
        self.assertEqual(data['holdings'][0]['cost_basis_local'],'900')
        self.assertEqual(data['holdings'][0]['marked_value_local'],'1010')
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
        self.s.clock=reader.clock=lambda:1001
        self.s.marketDataType(req,3);self.s.tickPrice(req,68,103,None)
        self.s.tickString(req,88,"101")
        data=reader.snapshot()
        self.assertEqual(data["positions_value_nzd"],"2060")
        self.assertEqual(data["delayed_mark_count"],1)
        self.assertEqual(data["live_mark_count"],0)
        self.s.marketDataType(req,1);self.s.tickPrice(req,4,101,None)
        self.assertEqual(reader.history_identity(),'U123')
        reader.clock=lambda:1102
        self.s.clock=lambda:1102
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

    def test_position_change_requires_real_close_and_selected_mark(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        reader=self.reader()
        self.s.clock=reader.clock=lambda:datetime(2026,12,10,12,tzinfo=ZoneInfo("America/New_York")).timestamp()
        reader.snapshot()
        req=next(iter(self.s.quotes))
        self.assertIsNone(reader.snapshot()['holdings'][0]['change_percent'])
        self.s.tickPrice(req,9,100,None)
        self.assertEqual(float(reader.snapshot()['holdings'][0]['change_percent']),1.0)
        # Delayed receipt does not make the trade newer than the broker mark.
        self.s.marketDataType(req,3);self.s.tickPrice(req,68,95,None)
        self.assertIsNone(reader.snapshot()['holdings'][0]['change_percent'])
        self.s.tickPrice(req,75,100,None)
        self.assertEqual(float(reader.snapshot()['holdings'][0]['change_percent']),0.0)
        # When the last trade really is newer, its price and change agree.
        now=reader.clock()+901
        self.s.clock=reader.clock=lambda:now
        self.s.tickPrice(req,68,95,None)
        self.s.tickString(req,88,str(int(now-900)))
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

    def test_outage_gives_gateway_time_to_release_the_same_client_before_probing(self):
        for code in (1100,2110):
            with self.subTest(code=code):
                now=[100]
                old,fresh=session(),session()
                old.clock=fresh.clock=lambda:now[0]
                factory=Mock(side_effect=[old,fresh])
                reader=TWSReader(factory=factory,clock=old.clock)
                reader.snapshot()
                old.error(-1,0,code,"synthetic")
                for seconds in (0,30,59,60,60,61):
                    now[0]=100+seconds
                    with self.assertRaises(Rejected) as rejected:reader.snapshot()
                    self.assertEqual(rejected.exception.code,"broker_upstream_unavailable")
                    self.assertIsNone(reader.history_identity())
                    self.assertEqual(old.client.alive,seconds<60)
                    self.assertEqual(factory.call_count,1)
                    self.assertEqual(fresh.client.account_requests,0)
                now[0]=162
                self.assertTrue(reader.snapshot()["authenticated"])
                self.assertEqual(factory.call_count,2)
                self.assertEqual(reader.history_identity(),"U123")
                self.assertEqual(fresh.client.account_requests,1)

    def test_conflict_backoff_covers_async_326_and_rejects_other_account_after_retry(self):
        for early in (False,True):
            with self.subTest(early=early):
                now=[100]
                old,other=session(),session()
                other.managedAccounts("U456,")
                factory=Mock(side_effect=[old,other])
                reader=TWSReader(account="U123",factory=factory,clock=lambda:now[0])
                if not early:reader.ready()
                old.error(-1,0,326,"synthetic")
                for seconds in (0,0,1,2,29):
                    now[0]=100+seconds
                    with self.assertRaises(Rejected) as rejected:reader.snapshot()
                    self.assertEqual(rejected.exception.code,"broker_disconnected")
                    self.assertIsNone(reader.history_identity())
                    self.assertFalse(old.client.alive)
                    self.assertEqual(factory.call_count,1)
                now[0]=130
                with self.assertRaises(Rejected) as rejected:reader.snapshot()
                self.assertEqual(rejected.exception.code,"account_not_authorized")
                self.assertIsNone(reader.history_identity())
                self.assertEqual(factory.call_count,2)
                self.assertEqual(other.client.account_requests,0)

    def test_late_client_conflict_survives_retired_sdk_without_account_data(self):
        for lag in (0.01, 0.5, 1.99):
            for account in ("U123", "U456"):
                with self.subTest(lag=lag, account=account):
                    now=[100.]
                    clock=lambda:now[0]
                    old,fresh=session(),session()
                    old.clock=fresh.clock=clock
                    fresh.managedAccounts(account+",")
                    factory=Mock(side_effect=[old,fresh])
                    reader=TWSReader(account="U123",factory=factory,clock=clock)
                    reader.ready()
                    old.error(-1,0,2100,"synthetic")
                    with self.assertRaises(Rejected):reader.ready()
                    self.assertIsNone(reader.history_identity())
                    self.assertFalse(old.client.alive)
                    now[0]=100+lag
                    old.error(-1,0,326,"synthetic")
                    now[0]=102
                    with self.assertRaises(Rejected) as error:reader.ready()
                    self.assertEqual(error.exception.code,"broker_disconnected")
                    self.assertEqual(reader.retry_at,100+lag+30)
                    self.assertEqual(factory.call_count,1)
                    self.assertIsNone(reader.history_identity())
                    now[0]=103
                    old.error(-1,0,326,"duplicate")
                    with self.assertRaises(Rejected):reader.ready()
                    self.assertEqual(reader.retry_at,100+lag+30)
                    now[0]=100+lag+30
                    if account=="U123":
                        reader.ready()
                        self.assertEqual(reader.history_identity(),"U123")
                    else:
                        with self.assertRaises(Rejected) as error:reader.ready()
                        self.assertEqual(error.exception.code,"account_not_authorized")
                        self.assertIsNone(reader.history_identity())
                    self.assertEqual(factory.call_count,2)

    def test_late_conflict_after_handshake_timeout_retains_backoff(self):
        for missing,code in (("handshake","handshake_timeout"),("managed","account_auth_timeout")):
            with self.subTest(missing=missing):
                now=[100.]
                clock=lambda:now[0]
                old,fresh=session(),session()
                old.clock=fresh.clock=clock
                getattr(old,missing).clear()
                factory=Mock(side_effect=[old,fresh])
                reader=TWSReader(account="U123",factory=factory,clock=clock)
                for t in (100,130):
                    now[0]=t
                    with self.assertRaises(Rejected) as error:reader.ready()
                    self.assertEqual(error.exception.code,code)
                self.assertIsNone(reader.session)
                self.assertIsNone(reader.history_identity())
                now[0]=130.5
                old.error(-1,0,326,"synthetic")
                now[0]=131
                with self.assertRaises(Rejected) as error:reader.ready()
                self.assertEqual(error.exception.code,"broker_disconnected")
                self.assertEqual(reader.retry_at,160.5)
                self.assertEqual(factory.call_count,1)
                now[0]=160.5
                reader.ready()
                self.assertEqual(reader.history_identity(),"U123")

    def test_conflict_received_after_factory_failure_keeps_safe_retry(self):
        from rad.tws import failure
        for code in ("handshake_timeout","sdk_connect_failed","account_auth_timeout"):
            with self.subTest(code=code):
                now=[100.]
                clock=lambda:now[0]
                old,fresh=session(),session()
                old.clock=fresh.clock=clock
                error=failure(code,"synthetic")
                marker=[None]
                error.client_conflict_at=marker
                factory=Mock(side_effect=[error,fresh])
                reader=TWSReader(account="U123",factory=factory,clock=clock)
                with self.assertRaises(Rejected) as rejected:reader.ready()
                self.assertEqual(rejected.exception.code,code)
                self.assertIsNone(reader.history_identity())
                now[0]=100.5
                marker[0]=now[0]  # A late conflict on the failed factory's socket.
                now[0]=101
                with self.assertRaises(Rejected) as rejected:reader.ready()
                self.assertEqual(rejected.exception.code,"broker_disconnected")
                self.assertEqual(reader.retry_at,130.5)
                self.assertEqual(factory.call_count,1)
                now[0]=130.5
                reader.ready()
                self.assertEqual(reader.history_identity(),"U123")

    def test_early_sdk_callbacks_keep_recovery_socket_and_distinguish_326(self):
        from ibapi.client import EClient
        for code in (2110,326):
            with self.subTest(code=code),patch.object(EClient,"connect",autospec=True) as connect, \
                    patch.object(EClient,"isConnected",return_value=True), \
                    patch.object(EClient,"disconnect") as close,patch("rad.tws.threading.Thread"), \
                    patch("rad.tws.event"):
                def callback(client,host,port,client_id):
                    self.assertEqual((host,port,client_id),("127.0.0.1",4001,73))
                    client.wrapper.error(-1,0,code,"synthetic")
                connect.side_effect=callback
                reader=TWSReader(account="U123",clock=lambda:100)
                for _ in range(3):
                    with self.assertRaises(Rejected) as rejected:reader.ready()
                    self.assertEqual(rejected.exception.code,
                        "broker_upstream_unavailable" if code==2110 else "broker_disconnected")
                    self.assertIsNone(reader.history_identity())
                connect.assert_called_once()
                if code==2110:
                    close.assert_not_called()
                    self.assertFalse(reader.session.handshake.is_set())
                    self.assertFalse(reader.session.managed.is_set())
                else:
                    close.assert_called_once()
                    self.assertEqual(reader.retry_at,130)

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
        with self.assertRaises(Rejected):reader.authenticate()
        self.assertFalse(old.client.alive)
        self.assertEqual(factory.call_count,1)
        now[0]=105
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

    def test_refresh_timeout_never_marks_partial_account_as_fresh(self):
        s=session()
        s.fetch("U123")
        old_cash=s.values.copy()
        old_positions=s.positions.copy()
        s.clock=lambda:120
        def partial(subscribe,account):
            if subscribe:
                s.updateAccountValue("CashBalance","999","USD",account)
                s.updatePortfolio(contract(200),1,100,100,100,0,0,account)
        s.client.reqAccountUpdates=partial
        self.assertFalse(s.refresh_positions("U123"))
        self.assertEqual(s.values,old_cash)
        self.assertEqual(s.positions,old_positions)
        self.assertIsNone(s.positions_downloaded_at)
        self.assertFalse(s.connected())
        s.accountDownloadEnd("U123")
        self.assertIsNone(s.positions_downloaded_at)

    def test_completed_refresh_replaces_cash_and_positions_atomically(self):
        s=session()
        s.fetch("U123")
        s.clock=lambda:120
        def complete(subscribe,account):
            if subscribe:
                s.updateAccountValue("CashBalance","15","NZD",account)
                s.accountDownloadEnd(account)
        s.client.reqAccountUpdates=complete
        self.assertTrue(s.refresh_positions("U123"))
        self.assertEqual(s.values,{("CashBalance","NZD"):"15"})
        self.assertEqual(s.positions,{})
        self.assertEqual(s.positions_downloaded_at,120)
        self.assertTrue(s.connected())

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
