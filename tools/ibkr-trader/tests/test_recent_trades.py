import threading
import unittest
from types import SimpleNamespace as NS
from rad.recent_trades import read_recent
from rad.risk import Rejected

def execution(account="mock-paper",ident="abc",side="BOT",quantity=2):
    return NS(acctNumber=account,execId=ident,side=side,shares=quantity,price=100,time="20260102 09:30:00")

class Reader:
    def __init__(self,rows,error=None):
        self.lock=threading.RLock();self.session=NS(quote_sequence=1,execution_requests={},mutex=threading.RLock(),
            commissions={"abc":{"commission":.5,"currency":"USD"}});self.query_account=None
        def request(req_id,query):
            self.query_account=query.acctCode;self.session.execution_requests[req_id].update(rows=rows,error=error)
            self.session.execution_requests[req_id]["event"].set()
        self.session.client=NS(reqExecutions=request)
    def history_identity(self):return "mock-paper"
    def _sdk_object(self,*args):return NS()
    def _wait_event(self,event):assert event.is_set()
    def clock(self):return 1

class Recent(unittest.TestCase):
    def test_dedup_cost_and_account_filter(self):
        contract=NS(symbol="MOCK",currency="USD",conId=123,secType="STK")
        reader=Reader([(contract,execution())]*2)
        result=read_recent(reader)
        self.assertEqual(reader.query_account,"mock-paper")
        self.assertEqual(len(result["rows"]),1)
        self.assertEqual(result["rows"][0]["commission"],"-0.5")
        self.assertEqual(result["rows"][0]["proceeds"],"-200")
        self.assertIsNone(result["rows"][0]["net_cash"])
        self.assertNotIn("mock-paper",str(result))
        self.assertEqual(reader.session.execution_requests,{})
    def test_other_account_and_error_fail_closed(self):
        contract=NS(symbol="MOCK",currency="USD",conId=123,secType="STK")
        for reader in (Reader([(contract,execution(account="other"))]),Reader([],error=123)):
            with self.assertRaises(Rejected):read_recent(reader)
            self.assertEqual(reader.session.execution_requests,{})
    def test_missing_fee_not_fabricated(self):
        contract=NS(symbol="MOCK",currency="USD",conId=123,secType="STK")
        result=read_recent(Reader([(contract,execution(ident="new"))]))
        self.assertIsNone(result["rows"][0]["commission"])

    def test_archive_cutoff_and_execution_identity(self):
        from rad.recent_trades import without_archive_duplicates
        old={"date":"2026-01-01","execution_fingerprint":"same"}
        same={"date":"2026-01-02","execution_fingerprint":"same"}
        recent={"date":"2026-01-02","execution_fingerprint":"new"}
        archive={"rows":[old],"confirmed_through":"2026-01-01"}
        output=without_archive_duplicates({"rows":[old,same,recent],"status":"ready"},archive)
        self.assertEqual(output["rows"],[{"date":"2026-01-02"}])
        self.assertEqual(output["archive_cutoff"],"2026-01-01")

    def test_unverified_or_switched_session_rejected_and_request_removed(self):
        reader=Reader([])
        reader.history_identity=lambda:None
        with self.assertRaises(Rejected):read_recent(reader)
        self.assertFalse(reader.session.execution_requests)
        reader=Reader([])
        identities=iter(["mock-paper","other"])
        reader.history_identity=lambda:next(identities)
        with self.assertRaises(Rejected):read_recent(reader)
        self.assertFalse(reader.session.execution_requests)

    def test_malformed_conflicting_execution_partial_with_good_row_retained(self):
        contract=NS(symbol="MOCK",currency="USD",conId=123,secType="STK")
        good=execution(ident="valid",side="SLD")
        bad=execution(ident="!invalid")
        conflicting_1=execution(ident="conflict")
        conflicting_2=execution(ident="conflict",quantity=3)
        # Invalid fee data does not become a zero or make verified execution
        # disappear. Invalid executions are separately marked partial.
        reader=Reader([(contract,row) for row in [good,bad,conflicting_1,conflicting_2]])
        reader.session.commissions["valid"]={"commission":"not a fee","currency":"USD"}
        result=read_recent(reader)
        self.assertEqual(result["status"],"partial")
        self.assertEqual(len(result["rows"]),1)
        self.assertEqual(result["rows"][0]["side"],"SELL")
        self.assertEqual(result["rows"][0]["proceeds"],"200")
        self.assertIsNone(result["rows"][0]["commission"])

    def test_non_stock_proceeds_not_fabricated_and_zoned_times_preserved(self):
        contract=NS(localSymbol="MOCK.OPT",currency="USD",conId=123,secType="OPT")
        row=execution();row.time="2026-01-02 09:30:00 America/New_York"
        result=read_recent(Reader([(contract,row)]))
        self.assertEqual(result["status"],"ready")
        self.assertEqual(result["rows"][0]["time"],"09:30:00")
        self.assertEqual(result["rows"][0]["symbol"],"MOCK.OPT")
        self.assertIsNone(result["rows"][0]["proceeds"])

    def test_empty_archive_keeps_recent_and_missing_identity_is_not_exposed(self):
        from rad.recent_trades import without_archive_duplicates
        data={"rows":[{"date":"2026-01-01","execution_fingerprint":"new"}],"status":"ready"}
        result=without_archive_duplicates(data,{})
        self.assertEqual(result["rows"],[{"date":"2026-01-01"}])
        self.assertIsNone(result["archive_cutoff"])
