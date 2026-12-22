import tempfile
import unittest
from rad.trade_history import read_statements, ArchiveTradeHistory
from rad.history_import import PrivateHistory

ACCOUNT="DU1234567"

def report(start,end,rows="",extra="",section=True,account=ACCOUNT):
    return ('<FlexQueryResponse><FlexStatements><FlexStatement accountId="'+account+'" fromDate="'+start+
            '" toDate="'+end+'">'+('<Trades>'+rows+'</Trades>' if section else '')+extra+'</FlexStatement></FlexStatements></FlexQueryResponse>').encode()

def trade(ident,day,quantity,price,fee,side,time="093000",**extra):
    data=dict(accountId=ACCOUNT, tradeID=ident, conid="123",symbol="MOCK",assetCategory="STK",
              currency="USD",dateTime=day+";"+time,quantity=str(quantity),tradePrice=str(price),buySell=side,
              proceeds=str(-quantity*price),ibCommission=str(fee),ibCommissionCurrency="USD",
              taxes="0",netCash=str(-quantity*price+fee),levelOfDetail="EXECUTION")
    data.update(extra)
    return "<Trade "+" ".join(f'{k}="{v}"' for k,v in data.items())+"/>"

class Trades(unittest.TestCase):
    def test_dedup_net_cost_after_sell_and_repurchase(self):
        rows=trade("a","20260101",10,100,-1,"BUY")+trade("b","20260102",-5,130,-1,"SELL")+trade("c","20260103",5,90,-1,"BUY")
        one=report("20260101","20260103",rows)
        two=report("20260103","20260104",trade("c","20260103",5,90,-1,"BUY"))
        d=read_statements([one,two],ACCOUNT,"2026-01-01")
        self.assertTrue(d["complete_since_inception"])
        self.assertEqual(len(d["rows"]),3)
        self.assertEqual(d["cost_basis"]["123"]["quantity"],"10")
        self.assertEqual(d["cost_basis"]["123"]["effective_cost"],"80.3")
        self.assertEqual(d["confirmed_through"],"2026-01-04")
        self.assertNotIn(ACCOUNT,str(d))
    def test_closed_cycle_resets(self):
        rows=trade("a","20260101",10,100,-1,"BUY")+trade("b","20260102",-10,130,-1,"SELL")+trade("c","20260103",5,90,-1,"BUY")
        d=read_statements([report("20260101","20260103",rows)],ACCOUNT,"2026-01-01")
        self.assertEqual(d["cost_basis"]["123"]["effective_cost"],"90.2")
    def test_no_inception_no_cost(self):
        d=read_statements([report("20260101","20260103",trade("a","20260101",10,100,-1,"BUY"))],ACCOUNT,"2025-01-01")
        self.assertFalse(d["complete_since_inception"]);self.assertEqual(d["cost_basis"],{})
        self.assertEqual(len(d["rows"]),1)
    def test_gap_conflicting_trade_and_corporate_actions(self):
        r=report("20260101","20260101",trade("a","20260101",10,100,-1,"BUY"))
        for other in [report("20260103","20260103"),report("20260101","20260103",trade("a","20260101",10,110,-1,"BUY")),
                      report("20260101","20260103",extra="<CorporateActions><CorporateAction/></CorporateActions>")]:
            d=read_statements([r,other],ACCOUNT,"2026-01-01")
            self.assertEqual(d["cost_basis"],{})
    def test_fee_currency_mismatch_and_summary(self):
        row=trade("a","20260101",10,100,-1,"BUY",ibCommissionCurrency="NZD")
        summary=trade("b","20260101",10,100,-1,"BUY",levelOfDetail="ORDER")
        d=read_statements([report("20260101","20260101",row+summary)],ACCOUNT,"2026-01-01")
        self.assertEqual(len(d["rows"]),1);self.assertEqual(d["cost_basis"],{})
    def test_no_trades_section_and_wrong_account(self):
        d=read_statements([report("20260101","20260103",section=False),
                           report("20260101","20260103",account="DU8765432")],ACCOUNT,"2026-01-01")
        self.assertEqual(d["status"],"not_available");self.assertEqual(d["rows"],[])
    def test_private_archive_and_account_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(tmp)
            store.archive(ACCOUNT,report("20260101","20260101",trade("a","20260101",10,100,-1,"BUY")).decode())
            self.assertEqual(len(store.trades.read(ACCOUNT,"2026-01-01")["rows"]),1)
            self.assertEqual(store.trades.read("DU8765432","2026-01-01")["rows"],[])
            store.archive(ACCOUNT,report("20260102","20260102",trade("b","20260102",-2,110,-1,"SELL")).decode())
            self.assertEqual(len(store.trades.read(ACCOUNT,"2026-01-01")["rows"]),2)

    def test_cash_transfer_and_unrelated_split_do_not_suppress_other_stock(self):
        rows=trade("a","20260101",10,100,-1,"BUY")+trade("b","20260101",5,50,-1,"BUY",conid="456",symbol="OTHER")
        events='<Transfers><Transfer assetCategory="CASH" currency="NZD"/></Transfers><CorporateActions><CorporateAction assetCategory="STK" conid="456"/></CorporateActions>'
        result=read_statements([report("20260101","20260101",rows,extra=events)],ACCOUNT,"2026-01-01")
        self.assertEqual(result["cost_basis"]["123"]["effective_cost"],"100.1")
        self.assertNotIn("456",result["cost_basis"])
        cash_only='<Transfers><Transfer assetCategory="CASH"/><Transfer type="cash transfer"/></Transfers>'
        result=read_statements([report("20260101","20260101",rows,extra=cash_only)],ACCOUNT,"2026-01-01")
        self.assertEqual(len(result["cost_basis"]),2)

    def test_malformed_execution_rows_disclose_partial_coverage(self):
        valid=trade("valid","20260101",10,100,-1,"BUY")
        cases=[
            trade("bad","20260101",1,10,-1,"BUY",accountId="other"),
            trade("bad","20260101",1,10,-1,"BUY",currency="bad"),
            trade("bad","20260102",1,10,-1,"BUY"),
            trade("bad","20260101",-1,10,-1,"BUY"),
            trade("bad","20260101",1,10,-1,"BUY",tradePrice="NaN"),
            trade("bad","20260101",1,10,-1,"BUY",dateTime="20260101;993000"),
        ]
        for bad in cases:
            with self.subTest(case=cases.index(bad)):
                result=read_statements([report("20260101","20260101",valid+bad)],ACCOUNT,"2026-01-01")
                self.assertEqual(result["status"],"partial")
                self.assertEqual(len(result["rows"]),1)
                self.assertFalse(result["complete_since_inception"])
                self.assertEqual(result["cost_basis"],{})

    def test_invalid_xml_and_reversed_intervals_never_expand_coverage(self):
        valid=report("20260101","20260101",trade("valid","20260101",1,100,-1,"BUY"))
        malformed=[b"<FlexQueryResponse>",b'<NotFlex/>',b'<!DOCTYPE FlexQueryResponse []>'+valid,
                   b'<!ENTITY test "x">'+valid,b'a'*4_000_001,report("20260103","20260101")]
        for bad in malformed:
            with self.subTest(index=malformed.index(bad)):
                result=read_statements([valid,bad],ACCOUNT,"2026-01-01")
                self.assertEqual(result["coverage"],[{"start":"2026-01-01","end":"2026-01-01"}])
                self.assertFalse(result["complete_since_inception"])
                self.assertEqual(result["cost_basis"],{})

    def test_fee_cash_consistency_and_correction_suppress_only_affected_stock(self):
        cases=[
            {"netCash":"","taxes":""},{"netCash":"-999"},{"origTradeID":"prior"},
            {"originalTradeID":"prior"},{"ibCommission":""},{"proceeds":""},
            {"proceeds":"100"},{"proceeds":"-10"},{"conid":""},
        ]
        for fields in cases:
            bad=trade("a","20260101",1,100,-1,"BUY",**fields)
            good=trade("b","20260101",5,10,-1,"BUY",conid="456",symbol="OTHER")
            d=read_statements([report("20260101","20260101",bad+good)],ACCOUNT,"2026-01-01")
            self.assertEqual(len(d["rows"]),2)
            self.assertNotIn("123",d["cost_basis"])
            self.assertEqual(d["cost_basis"]["456"]["effective_cost"],"10.2")
        # Verified tax and proceeds are enough to derive broker net cash;
        # missing separate taxes is acceptable only with explicit NetCash.
        for fields in ({"netCash":"","taxes":"0"},{"taxes":"","netCash":"-101"}):
            result=read_statements([report("20260101","20260101",trade("a","20260101",1,100,-1,"BUY",**fields))],ACCOUNT,"2026-01-01")
            self.assertEqual(result["cost_basis"]["123"]["effective_cost"],"101")

    def test_ordering_short_position_and_currency_change(self):
        buy=trade("a","20260101",10,100,-1,"BUY")
        cases=[
            buy+trade("b","20260101",-2,110,-1,"SELL",dateTime="20260101"),
            buy+trade("b","20260101",-2,110,-1,"SELL"),
            trade("a","20260101",-2,110,-1,"SELL")+trade("b","20260102",5,100,-1,"BUY"),
            buy+trade("b","20260102",1,100,-1,"BUY",currency="CAD",ibCommissionCurrency="CAD"),
            buy+trade("b","20260102",-10,110,-1,"SELL"),
        ]
        for rows in cases:
            result=read_statements([report("20260101","20260102",rows)],ACCOUNT,"2026-01-01")
            self.assertTrue(result["complete_since_inception"])
            self.assertEqual(result["cost_basis"],{})
        # Distinct same-day fill times allow a verified open-cycle basis,
        # including negative net invested capital after profitable sales.
        rows=buy+trade("b","20260101",-9,200,-1,"SELL",time="100000")
        result=read_statements([report("20260101","20260101",rows)],ACCOUNT,"2026-01-01")
        self.assertEqual(result["cost_basis"]["123"]["effective_cost"],"-798")

    def test_non_stock_executions_retained_without_affecting_stock_basis(self):
        stock=trade("a","20260101",1,100,-1,"BUY")
        forex=trade("b","20260101",2,10,-1,"BUY",assetCategory="CASH",symbol="MOCK.FX",conid="456")
        events='<Transfers><Transfer assetCategory="OPT" conid="789"/></Transfers>'
        d=read_statements([report("20260101","20260101",stock+forex,extra=events)],ACCOUNT,"2026-01-01")
        self.assertEqual(len(d["rows"]),2)
        self.assertEqual(list(d["cost_basis"]),["123"])

    def test_summary_only_is_not_execution_coverage(self):
        summary=trade("a","20260101",1,100,-1,"BUY",levelOfDetail="ORDER")
        result=read_statements([report("20260101","20260101",summary)],ACCOUNT,"2026-01-01")
        self.assertEqual(result["coverage"],[])
        self.assertEqual(result["status"],"not_available")
        self.assertFalse(result["complete_since_inception"])
        empty=read_statements([report("20260101","20260101")],ACCOUNT,None)
        self.assertEqual(empty["status"],"partial")

    def test_execution_id_enriched_in_overlapping_reports(self):
        # Older Flex reports may omit IB Exec ID; newer reports can enrich
        # the same broker trade ID without duplication.
        old=report("20260101","20260101",trade("a","20260101",1,100,-1,"BUY"))
        new=report("20260101","20260101",trade("a","20260101",1,100,-1,"BUY",ibExecID="exec-A"))
        enriched=read_statements([old,new],ACCOUNT,"2026-01-01")
        self.assertEqual(len(enriched["rows"]),1)
        self.assertTrue(enriched["complete_since_inception"])
        self.assertIsNotNone(enriched["rows"][0]["execution_fingerprint"])
        different=report("20260101","20260101",trade("a","20260101",1,100,-1,"BUY",ibExecID="exec-B"))
        conflict=read_statements([new,different],ACCOUNT,"2026-01-01")
        self.assertFalse(conflict["complete_since_inception"])
        self.assertEqual(conflict["rows"],[])

    def test_archive_cache_security_failure_and_bounded_account_entries(self):
        import gzip
        import os
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(tmp)
            reader=store.trades
            self.assertEqual(reader.read(None,None)["rows"],[])
            raw=report("20260101","20260101",trade("a","20260101",1,100,-1,"BUY"))
            store.archive(ACCOUNT,raw.decode())
            first=reader.read(ACCOUNT,"2026-01-01")
            self.assertTrue(first["complete_since_inception"])
            self.assertIs(first,reader.read(ACCOUNT,"2026-01-01"))
            root=store.archive_dir(ACCOUNT)
            original=root/(hashlib.sha256(raw).hexdigest()+".xml.gz")
            # A report becoming publicly readable invalidates the cache.
            original.chmod(0o644)
            result=reader.read(ACCOUNT,"2026-01-01")
            self.assertEqual(result["status"],"partial")
            self.assertEqual(result["rows"],[])
            original.chmod(0o600)
            # A wrong digest and a link to an otherwise valid private file
            # must both be excluded, while good archive rows survive.
            wrong=root/("f"*64+".xml.gz")
            wrong.write_bytes(gzip.compress(raw));wrong.chmod(0o600)
            linked=root/("e"*64+".xml.gz")
            linked.symlink_to(original)
            result=reader.read(ACCOUNT,"2026-01-01")
            self.assertEqual(len(result["rows"]),1)
            self.assertFalse(result["complete_since_inception"])
            self.assertEqual(result["cost_basis"],{})
            for i in range(8):reader.read("DU"+str(1000000+i),None)
            self.assertLessEqual(len(reader._cache),8)
