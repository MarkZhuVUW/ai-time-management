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
- The header eye button hides portfolio amounts, share quantities, cost prices, cash flows and execution amounts while retaining tickers, allocation and percentage returns. The choice is a local visual preference, not encryption or access control. Turn it off before reviewing or placing orders so all amounts and risk information remain visible.
- A successful dashboard snapshot remains visible when the same authenticated
  page is briefly backgrounded or a read is transiently unavailable. It is
  labelled with the last read time, not represented as live; manual orders
  require a new verified account snapshot. Returning to the page resumes
  the normal quote poll without forcing a report reload or clearing the
  portfolio. Previously observed missing quote fields are display-only,
  labelled with their original observation time, and scoped to the same
  account, open lot and session. Nothing financial is persisted to browser
  storage; logout, account change and explicit authentication failure
  clear the display and quote cache.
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

### Confirmed trade history and effective cost
The Trade History view queries all available execution-level records in the
private account's existing Activity Flex archive. Blank date inputs display
the five inclusive calendar days ending on the US market date (or the
selected To date); an empty From shows the computed start date and an empty To
is shown as Present. Explicit dates allow
older records to be viewed without changing the private archive.
Set the Flex **Trades**
section to **Executions** and include trade ID, trade date/time, symbol,
contract ID, asset class, currency, side, quantity, trade price, proceeds,
commission and commission currency, taxes and net cash (see [IBKR fields](https://ibkrguides.com/reportingreference/reportguide/tradesfq.htm)).
Older statements without those fields cannot provide an execution history.
The archive is deduplicated by broker trade ID and conflicting or missing
coverage is disclosed. Recent executions not yet in Flex are not included.
No raw report, account ID, or credential is returned to the UI.
Per-stock broker average cost remains separate from effective cost:
net cash spent on the currently open holding cycle, divided by the
remaining shares. This includes trading commissions and taxes, excludes
dividends/FX/non-trade expenses, resets on closing the position, and may be
negative after profitable partial sales. Complete inception coverage and
position/currency reconciliation are required; known corporate actions or
transfers, corrections, missing fees or ambiguous ordering suppress the
effective-cost figure. It is as of the confirmed statement cutoff, not live.


### Attended manual trading
The Trade tab is available only in the owner-authenticated resident Gateway
runtime. It has no strategy scheduler. Each order requires an IBKR WhatIf fee
and margin preview plus an explicit account-mode confirmation. A fresh
account/positions/orders snapshot is checked again before submission. Orders
reserve pending commitments and never allow selling more than unreserved
long shares. Verified cash accounts retain settled-cash and unlevered
buy limits; borrowing is permitted in attended orders with verified native currency
balances when the broker has not rejected the preview. The broker decides final credit. Known cash accounts cannot borrow,
confirmed insufficient credit and broker warnings or rejections block the order.
Missing optional WhatIf margin fields are shown as unverified, not as approval. The preview estimates current and post-fill
native currency debits, additional borrowing with pending buys and conservative
fee reserves, and NZD equivalent only where FX is verified. Aggregate cash
does not offset another currency's debit; trade-date estimates are not
settled cash or an exact interest calculation. Margin-funded Market buys
require a real-time quote; the fill price and margin requirements can change.
Limit buys cap the trade price but not commissions or margin interest.
The recheck refuses newly increased currency borrowing. Interest and forced
liquidation are risks of margin financing. For verified Paper accounts only,
IBKR's fixed Paper margin-account policy confirms capability when the native
account type is unknown. Live never inherits Paper capability: if the native
type is unavailable, include **Account Information → Account Capabilities
and Customer Type** in the Activity Flex query. The next successful current
official Flex download can establish capability for the exact Live account
for up to 24 hours, until the next expected business-day report; archived
or manually supplied reports never grant permission. Unknown account capability is shown as an advisory rather than an app-only
veto; IBKR decides whether the personally confirmed order is eligible. See [IBKR WhatIf credit check](https://www.interactivebrokers.com/docs/tws-api/doc/orders/whatif)
and [IBKR margin accounting](https://www.interactivebrokers.com/support/faq/content/margin-work-interactive-brokers-account-696231716). [Extended-session limit orders](https://www.interactivebrokers.com/support/faq/content/did-market-stop-order-u-35803691)
and [24-hour EARLY/legacy overnight routing](https://www.interactivebrokers.com/docs/tws-api/doc/orders/place-order)
remain subject to IBKR eligibility and permission. Commission is the broker
estimate, not an invented fixed amount; the cash reserve is displayed
separately. Unknown order acknowledgements are durably fenced rather than
replayed. Orders and cancellations require the owner to click and confirm.
For an active, verified, unfilled RadTrader order, **Edit Order** first
previews a change on the original order ID. This covers share count, limit
price, DAY/GTC and Market/Limit within the same trading session. Market
requires regular hours and a fresh quote. All-day routing requires DAY.
The owner must confirm each edit after WhatIf. A previous order can fill
while an edit is in progress. The journal checks quantity, price (absent for
Market), type, session and duration together. Uncertain results remain
fenced and are never retried automatically.
The [IBKR API modification guidance](https://www.interactivebrokers.com/docs/tws-api/doc/orders/modify-order)
does not guarantee arbitrary type or duration changes. A different trading
session requires a replacement. For a same-session edit, a replacement is
offered only after an explicit broker refusal and a new read confirming the
same active, unchanged, zero-fill order. It explicitly requests owner
confirmation to cancel the original. A replacement draft opens only after a
fresh matching broker/journal cancellation receipt confirms zero fills. A
partial or unverified fill count, ambiguous identity, or unresolved cancellation
never seeds a full-size replacement. The replacement uses the ordinary new
order preview and separate owner confirmation; it is not submitted automatically.
External orders are displayed but not automatically bound to this API client.
Session eligibility uses broker contract metadata and original routing flags.
The deployment gate requires actual isolated Paper acceptance for the
exact revision, distinct from synthetic submit/cancel regression tests.


### Manual order status monitoring
Order submissions use an account-scoped durable idempotency fence. The
existing resident worker checks unresolved orders at most once every 30
seconds per service, including while the owner's browser is closed/parked.
It uses only verified current Gateway open/completed order evidence, never
restarts login, replays a submission, or sends a cancel. Active Trade view
refreshes status every 15 seconds. Matching reference, order identifier,
contract, side, currency and quantity are required where recorded. Missing
or contradictory acknowledgement remains unresolved and blocks new previews.
A confirmed terminal cancellation is not evidence of zero fills; an unknown
final fill count is labelled explicitly. Cancel requests themselves remain
pending until confirmed by broker status. Recent order windows and
disconnections do not erase the private journal or its idempotency fences.
Structured `manual_order_monitor` transition events contain only fixed
outcome/status categories, not account IDs, order refs, prices or amounts.
Owner-only Trade view displays the latest query status and alerts; no external
notification service or paid monitoring infrastructure is required.

### Attended reconnect
When the owner has filled the reconnect form, a single submission validates
its fields, prepares the isolated native window if required, and forwards
credentials once within the same request. A lost response is resolved by
status/identity reads, not credential replay. Already recovered sessions are
verified without forwarding credentials again. Credentials are not retained.
The deliberately fresh runtime can reset Gateway to its default read-only
API. An explicitly verified Live owner login or reclaim restores permission
by default without a separate Trade-screen enable button. The existing
trusted device, CSRF and exact account verification are required; successful
order reads prove permission. This action does not place or replay orders.

### Release validation
Master changes to this project automatically run isolated credentialed Paper
browser acceptance (no order writes); the deployment gate requires a pass on
the exact revision. Actual Paper simulated fills and cancellations run only by
explicit dispatch, never on a push. Paper and Live share broker request and
risk code, except simulated-native-cash fallback when the broker omits
settlement entirely. Live only accepts independently broker-verified
settlement. No real-time data subscription is purchased; a delayed market
quote is labelled indicative, and margin-account Market buys remain blocked.

The production resident performs a bounded read-only Live release dry-run when
an already authenticated owner Live lease is idle. It verifies dashboard,
holdings and recent history, then previews fixed SGOV BUY limits (90, 95 and
99 USD; one share in regular, extended and all-day sessions, GTC in regular
and extended; 2–5 share risk boundary cases, plus SELL limits at 105 USD). These are test
fixtures, not investment recommendations. One case runs at a time, using the
shared IBKR WhatIf and risk code. It never logs in, generates a submit token,
transmits a real order, changes Gateway permissions, or restarts the broker.
The private receipt records the verified/blocked case and actual quoted
commission, with no account identifiers, cash amounts or positions; the
existing encrypted diagnostic workflow can read that receipt. No current Live
session or missing broker evidence means not verified, never a simulated pass.

Order reconciliation retains the private IBKR Host identifier (permId),
distinct from the client-specific API order ID. A changed API order ID after
reconnect is reconciled only with the verified Host ID and original reference
and recorded order fields. The Host ID is never emitted in the dashboard or
logs and cannot be used as a cancellation ID.

### Orders and current trading window
The Trade tab opens a native modal for a fresh ticket; selecting an existing
order displays its broker-confirmed details without an order-write control.
Session labels are inferred only from a verified US-stock route and IBKR's
outside-RTH/overnight flags, with the existing US exchange calendar. A green
working badge requires an observed Submitted order in its eligible window;
it is not proof of quote availability or a fill. Pending, held, cancellation,
and closed statuses follow [IBKR mobile's color semantics](https://www.ibkrguides.com/iphone/status-colors.htm).
Unverified or stale observations never turn green. No new order is generated
until the owner opens a fresh ticket, passes WhatIf, and personally confirms.


On an explicitly selected successful owner Live broker login (or a website
reclaim after fresh owner reauthentication), the native Live manual permission
is restored by default after the exact pinned account has been verified.
The separate CSRF- and trusted-device-protected POST first checks fresh IBKR
order-read evidence, only opens native API settings when Read-Only is detected,
and verifies order reads again. A successful grant authorizes re-verification
of genuinely new SDK connections for that same pinned account within the
resident backend runtime. GETs and background polling never change settings;
the authenticated foreground browser may request a bounded fresh read probe
and, only on explicit read-only evidence, one native repair per recovery.
An uncertain native action revokes this memory-only grant before any retry;
backend restart, account change, lock/logout, Paper, ambiguous login and a
passive refresh alone do not authorize a native change. If permission remains
unverified, the owner can lock and unlock to reverify without another Enable
button. New Live orders stay unavailable until order API permission is verified.
Order preview, cash and leverage checks and final owner confirmation remain
mandatory.

### Resident Gateway session lifetime

On the first successful idle read of a verified, pinned resident account,
the private native bridge selects IBKR's official Lock and Exit → Auto
restart option (without changing its configured time). It then reopens
the exact account's configuration and verifies that Auto restart is
selected, and Auto logoff is not selected. No password, MFA, API or order
setting is replayed or changed. An unsupported layout is logged as
unverified, not claimed as configured; a user can still manually reauthenticate.
A fresh native runtime must repeat the check because explicit recovery
intentionally disposes of that runtime's prior settings.

A daily official auto-restart is not a promise of seven days after every
login: the broker's weekly reauthentication, a full host reboot, or a
competing login can still require the owner to authenticate. No attempt
is made to bypass those security requirements. The isolated real Paper
acceptance re-reads the actual native scheduling option, but cannot
substitute for observing a later real daily restart without reauthentication.
