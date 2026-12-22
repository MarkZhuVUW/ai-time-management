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

The Trading Strategies feature and its current implementation status are
tracked in [TRADING_STRATEGIES_ROADMAP.md](TRADING_STRATEGIES_ROADMAP.md).
Existing portfolio operations remain read-only. The login form has a
Paper Trading toggle: ticked logs into the Paper account (dashboard and
strategies then show that account), unticked logs into the live account.
Strategy execution for both Paper and Live exists behind separate
private-config opt-ins and is disabled by default; see the roadmap. The owner can enable one saved strategy directly; broker reconciliation and the same cash/position guards run before the atomic start. Stop All Strategies halts entries without deleting configurations. Other stopped strategies never restart automatically. A background read-only broker connection interruption with no unresolved orders blocks new orders while fresh reconciliation retries (up to 90 minutes for Paper, five minutes for Live); ambiguous orders, unknown errors, expired recovery, and explicit stops remain halted.
In resident mode, closing the browser or locking RadTrader leaves the already
authenticated Gateway and strategy scheduler running on the server. Explicitly
disconnecting IBKR ends execution until the broker is authenticated again.
[IBKR Auto Restart](https://www.interactivebrokers.com/support/faq/content/ib-gateway-41571362)
is the supported daily unattended restart mechanism; weekly or broker-requested
reauthentication still requires the account owner. Do not store or replay
credentials, bypass MFA, or claim unattended connectivity when the native
Gateway setting has not been verified.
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
No strategy order may use margin: a pre-trade cash guard requires the full
estimated cost (including commission reserve and pending orders) to fit
available settled cash and allocated capital, fails closed on stale or
missing data, and terminates all strategies with a UI alert if the cash
limit would be exceeded.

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
