"""Positions must never silently disappear.

Regression coverage for the owner report (2026-12-21) that several
positions vanished from the list: a partial initial account download, or
a change-subscription that stops delivering some positions, must
self-heal via periodic full re-download, and a failed/partial refresh
must never replace a complete snapshot. All broker data is synthetic.
"""
import unittest
from types import SimpleNamespace

from rad.tws import Session


def contract(conid, currency='USD', sec_type='STK'):
    return SimpleNamespace(conId=conid, currency=currency, symbol='S%d' % conid,
                           localSymbol='', exchange='', secType=sec_type)


PORTFOLIO = [
    (contract(101, 'USD', 'STK'), 10),
    (contract(102, 'NZD', 'STK'), 20),
    (contract(103, 'AUD', 'STK'), 5),
    (contract(104, 'USD', 'ETF'), 7),
    (contract(105, 'EUR', 'STK'), 3),
    (contract(106, 'USD', 'STK'), -2),
]


class FakeClient:
    """Delivers a scripted portfolio on each reqAccountUpdates(True)."""

    def __init__(self, session):
        self.s = session
        self.alive = True
        self.deliveries = []  # list of portfolio slices, one per subscribe
        self.fail_next = False
        self.subscribes = 0

    def isConnected(self):
        return self.alive

    def disconnect(self):
        self.alive = False

    def reqAccountUpdates(self, subscribe, account):
        if not subscribe:
            return
        self.subscribes += 1
        if self.fail_next:
            self.fail_next = False
            return  # silent: no callbacks, download never completes
        rows = self.deliveries.pop(0) if self.deliveries else PORTFOLIO
        self.s.updateAccountValue('NetLiquidation', '10000', 'NZD', account)
        self.s.updateAccountValue('CashBalance', '100', 'NZD', account)
        self.s.updateAccountValue('ExchangeRate', '1', 'USD', account)
        for c, qty in rows:
            self.s.updatePortfolio(c, qty, 10, qty * 10, 9, 0, 0, account)
        self.s.accountDownloadEnd(account)

    def reqAccountSummary(self, req, group, tags):
        self.s.accountSummaryEnd(req)

    def cancelAccountSummary(self, req):
        pass

    def reqCurrentTime(self):
        self.s.currentTime(123)


class PositionsCompletenessTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.s = Session(clock=lambda: self.now[0], timeout=0.05)
        self.s.client = FakeClient(self.s)
        self.s.nextValidId(1)
        self.s.managedAccounts('U123,')

    def fetch_ids(self):
        _, _, positions, _, _ = self.s.fetch('U123')
        return {cid for cid, row in positions.items() if float(row['quantity']) != 0}

    def test_partial_initial_download_self_heals_on_refresh(self):
        # Initial download delivers only 2 of 6 positions.
        self.s.client.deliveries = [PORTFOLIO[:2], PORTFOLIO]
        self.assertEqual(self.fetch_ids(), {'101', '102'})
        # A full re-download restores every position, across
        # currencies/security types, including the short.
        self.assertTrue(self.s.refresh_positions('U123'))
        self.assertEqual(self.fetch_ids(), {'101', '102', '103', '104', '105', '106'})

    def test_failed_refresh_retains_complete_snapshot(self):
        self.s.client.deliveries = [PORTFOLIO]
        self.assertEqual(len(self.fetch_ids()), 6)
        self.s.client.fail_next = True
        # Refresh times out silently; previous complete snapshot retained.
        self.assertFalse(self.s.refresh_positions('U123'))
        self.assertEqual(len(self.s.positions), 6)
        # Keep the complete snapshot internally but do not represent it as a
        # live broker read. An untagged delayed callback could be mistaken for
        # the next request; a retry must use a fresh API socket.
        from rad.risk import Rejected
        self.assertIsNone(self.s.positions_downloaded_at)
        with self.assertRaises(Rejected):
            self.fetch_ids()
        old=self.s
        self.s=Session(clock=lambda:self.now[0],timeout=0.05)
        self.s.client=FakeClient(self.s)
        self.s.nextValidId(1)
        self.s.managedAccounts('U123,')
        self.s.client.deliveries=[PORTFOLIO]
        self.assertEqual(len(self.fetch_ids()),6)
        self.assertFalse(old.connected())

    def test_partial_refresh_replaces_only_on_completed_download(self):
        self.s.client.deliveries = [PORTFOLIO]
        self.assertEqual(len(self.fetch_ids()), 6)
        # A refresh that delivers fewer rows but completes is authoritative
        # (positions really closed); zero-quantity rows are filtered out.
        closed = [(c, 0) if i < 4 else (c, q) for i, (c, q) in enumerate(PORTFOLIO)]
        self.s.client.deliveries = [closed]
        self.assertTrue(self.s.refresh_positions('U123'))
        self.assertEqual(self.fetch_ids(), {'105', '106'})

    def test_duplicate_and_live_callbacks_do_not_drop_positions(self):
        self.s.client.deliveries = [PORTFOLIO]
        self.assertEqual(len(self.fetch_ids()), 6)
        # Duplicate/live change callbacks update in place, never remove.
        for _ in range(3):
            self.s.updatePortfolio(contract(101), 11, 10, 110, 9, 0, 0, 'U123')
        self.s.updatePortfolio(contract(107, 'GBP'), 4, 10, 40, 9, 0, 0, 'U123')
        self.s.updatePortfolio(contract(108), 4, 10, 40, 9, 0, 0, 'OTHER')
        ids = self.fetch_ids()
        self.assertEqual(ids, {'101', '102', '103', '104', '105', '106', '107'})
        self.assertEqual(self.s.positions['101']['quantity'], '11')

    def test_reconnect_resnapshot_restores_all_positions(self):
        self.s.client.deliveries = [PORTFOLIO[:2]]
        self.assertEqual(len(self.fetch_ids()), 2)
        # New session (reconnect) re-downloads from scratch.
        s2 = Session(clock=lambda: self.now[0], timeout=0.05)
        s2.client = FakeClient(s2)
        s2.client.deliveries = [PORTFOLIO]
        s2.nextValidId(1)
        s2.managedAccounts('U123,')
        _, _, positions, _, _ = s2.fetch('U123')
        self.assertEqual(len(positions), 6)


if __name__ == '__main__':
    unittest.main()


class SnapshotGuardTests(unittest.TestCase):
    def test_gross_shortfall_triggers_redownload_and_restores_positions(self):
        from rad.tws import TWSReader
        now = [2000.0]
        s = Session(clock=lambda: now[0], timeout=0.05)
        client = FakeClient(s)
        s.client = client
        # All-USD portfolio so FX is known; gross covers all six positions.
        usd = [(contract(200 + i, 'USD'), q) for i, q in enumerate((10, 20, 5, 7, 3, 2))]
        gross = str(sum(q * 10 for _, q in usd))
        orig = client.reqAccountUpdates
        def deliver(subscribe, account):
            orig(subscribe, account)
            if subscribe:
                s.updateAccountValue('GrossPositionValue', gross, 'NZD', account)
        client.reqAccountUpdates = deliver
        client.reqMktData = lambda req, c, t, snap, reg, opt: (s.marketDataType(req, 1), s.tickPrice(req, 4, 10, None))
        client.cancelMktData = lambda req: None
        client.reqPnLSingle = lambda *a: None
        client.cancelPnLSingle = lambda *a: None
        client.reqHistoricalData = lambda *a: None
        client.cancelHistoricalData = lambda *a: None
        s.nextValidId(1)
        s.managedAccounts('U123,')
        # Initial download partial (2 of 6); guard re-downloads full list.
        client.deliveries = [usd[:2], usd]
        reader = TWSReader(factory=lambda port, clock: s, clock=lambda: now[0])
        data = reader.snapshot()
        self.assertEqual(len(data['holdings']), 6)
        self.assertEqual(client.subscribes, 2)
        # Complete now: no further re-download on the next snapshot.
        data = reader.snapshot()
        self.assertEqual(len(data['holdings']), 6)
        self.assertEqual(client.subscribes, 2)
