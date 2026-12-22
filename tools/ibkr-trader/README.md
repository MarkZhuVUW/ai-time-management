# Brokerage dashboard

Configure your own account, gateway, identity policy and deployment settings outside Git. Never commit reports, sessions, account identifiers, live balances or credentials.

From this directory:
```sh
python -m pip install -r requirements-test.txt
python -m coverage run --branch --source=rad -m unittest discover -s tests -v
npm run test:coverage
python -m unittest discover -s deploy/tests -v
```

CI additionally covers both browser engines, Java gateway bridge, OCI guards, packaging and network boundaries. Trading and production deployment require separate explicit configuration and acceptance.

Trading Strategies has been retired from the production dashboard at the
owner's request. The service ignores stale Paper/Live execution opt-ins,
does not open the strategy ledger, does not start a strategy scheduler, and
rejects strategy API requests. The existing ledger is retained privately
without modification; no positions are liquidated and no broker orders are
submitted or cancelled as part of this change. The login modes and read-only
portfolio, performance, and history functions are unchanged. The legacy
strategy implementation is retained solely for isolated regression tests.
Existing functionality has Paper parity: dashboard, performance history,
P&L calendar/ranking, benchmarks and diagnostics all follow the logged-in
account. P&L Calendar and P&L Ranking are computed over the entire
account history (full-history totals from inception, with missing report
days surfaced rather than treated as zero), and each calendar block
labels its top mover/loser ticker from the same per-symbol MTM
attribution as Ranking. Live and Paper history are account-isolated and
never mixed. Each account needs its own Activity Flex token/query
(Paper's are created in the Paper Client Portal; the live token cannot
read the Paper account), stored per account on the server only, and the
query must include the Change in NAV fields for the Calendar/Ranking
reconciliation bridge. Security ranking uses IBKR net MTM Total (including
security dividends and commissions). Broker CASH MTM, separate account FX translation, cash interest and other fees
are ranked contributions; components that cannot be attributed without overlap
remain explicitly unattributed. The net account headline always uses the same
NAV less cash flow as Calendar. Attributed gains/losses and unattributed net
are disclosed independently; principal return uses verified cumulative deposited
capital. Historical report selection maximizes nonoverlapping coverage and
archive replay recovers previously excluded cash MTM.

## Data correctness and recovery

- [IBKR position P&L](https://www.interactivebrokers.com/docs/tws-api/doc/accounts/pnl):
  use quantity- and cost-reconciled `pnlSingle` marks when an entitled current
  trade is unavailable. Receipts are not exchange trade times. Outside regular
  hours compare the current session to the last verified regular close; do not
  substitute an old trade for a current valuation or relabel a mark as a trade.
- [IBKR market data types](https://www.interactivebrokers.com/docs/tws-api/doc/md/delayed-data):
  request streaming/delayed fallback once, respect entitlement and pacing.
  [API live-data limitations](https://www.interactivebrokers.com/docs/tws-api/doc/md/market-data-limitations)
  preclude guaranteed free real-time exchange quotes. No paid subscription or
  unofficial live quote scraper is required.
- [IBKR MTM Flex fields](https://www.ibkrguides.com/reportingreference/reportguide/mark-to-market%20performance%20summary%20in%20base%20fq.htm):
  confirmed broker report intervals are authoritative. Temporary open-position
  P&L observations are account-bound, bounded to 30 days, and remain estimates
  until a covering report arrives. Do not infer closed-position P&L or missing
  cash flows. Recent statements have priority; NAV and security MTM backfill
  alternate and preserve [Flex request pacing](https://www.interactivebrokers.com/docs/web-api/flex-web-service/using-flex-web-service/generate-the-report).
- The headline shows NZD investment P&L and cash-adjusted capital return; since inception this is profit divided by verified lifetime net deposits. Daily P&L uses the same cash-adjusted NZD NAV movement as Calendar, rather than the broker's separate Daily P&L field. Its percentage uses verified lifetime net deposits, not prior NAV; unavailable principal leaves the percentage blank.
  The return chart and comparisons prefer broker-reported Change in NAV TWR for matching intervals and otherwise use [IBKR's daily time-weighted return (TWR) formula](https://www.interactivebrokers.com/support/faq/content/time-weighted-rate-return-different-28219741):
  geometrically link daily ending NAV / (opening NAV + external flows).
  Compare with published index levels converted to NZD, both anchored to the
  same funded closing observation. The comparison ends on the latest common
  confirmed date; provisional portfolio data is separate. Unfunded intervals
  are gaps and invalid capital restarts the comparison. No simulated borrowing
  or division by lifetime net deposits. Daily ECB reference rates and the
  daily cash-flow timing convention are approximations; identify price indices
  that exclude dividends.
