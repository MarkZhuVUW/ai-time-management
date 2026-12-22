# Status: retired from production (2026-12-23)

At the owner's request, the Strategies tab and automated strategy execution
have been removed from the production dashboard. This document records
historical development and isolated regression tests, not a current
production feature. Existing private strategy records are retained without
opening or modifying the ledger. No order or position changes are authorized.

# Trading Strategies — Roadmap and Progress

Last reviewed 2026-12-21 (Paper overnight settings)

## Status

**Paper strategy controls verified.** The separate Trading Strategies feature
includes authenticated configuration, order scheduling, reconciliation,
lifecycle controls, emergency stops, fills, valuation snapshots, history,
charts, and CSV export. Per the owner's 2026-12-21 scope, the IBKR login
form has a Paper Trading toggle (ticked = Paper account, unticked = live
account; existing functionality shows the logged-in account), and strategy
scope/mode follow the logged-in account (DU = PAPER, U = LIVE) through the
attended Gateway (TWS) order path, with the Paper Web API runtime retained.
Execution is disabled by default for both modes and can only be opened by
separate private-config opt-ins (`strategy_execution_enabled` /
`live_strategy_execution_enabled`, never set by CI or deployment) plus
clearing the global halt with the mode's confirmation phrase and enabling a
strategy. New strategies and the global stop default to disabled/stopped.
The isolated Paper workflow verified login and control recovery without
sending or cancelling orders. See [section 10](#10-paper-overnight-settings).
The existing portfolio remains read-only and its behavior must remain
unchanged.

Paper-login bug fixed in the same change: the native login bridge always
selected the Gateway's Live Trading mode and never accepted the
"Paper Log In" submit, so Paper credentials were submitted in live mode and
rejected; the bridge now selects the requested mode and fails closed when
Paper mode cannot be proven, and the reader uses the Paper API port (4002
by default) with identity-prefix verification. The private installation uses the separate
owner-dispatched `refresh_bridge` maintenance option.

Review shipment live on master 79a3cf8 (2026-12-21); pass-2 (TWR
headline, IBKR-verbatim figures, displaced-session one-entry re-login,
UX simplification, flaky-test hardening) implemented 2026-12-21 with
execution default-off. The existing portfolio and account API retain
their read-only behavior:
[current Rad Trader roadmap](ROADMAP.md) and [project instructions](AGENTS.md).

## Handover log · 2026-12-21

- Reproduced the failed browser boot in run 50654570617. Restored the missing
  P&L disclosure elements. Checked the two-decimal display, negative sign,
  expanded-card state and account changes in both mobile browser engines.
- Account and strategy returns are independent. A held strategy requires a
  matching contract and two-sided fresh bid/ask. Its return and the combined
  same-currency return expire with the quote. Flat strategies use cash.
  Concurrent ledger changes invalidate the snapshot. A reconciled runner
  attempts one close valuation at a time starting five minutes after the
  regular or early close. No synthetic backfill or quotes for missing dates.
- Closed stale-session, stale cash, reused cancellation ID, late auction,
  stop-during-read and holiday week edge cases. Calendar support for order
  submission ends in 2028. Clearing the global stop requires typed confirmation.
  Stale views keep stop controls available and block edits or activation.
- Ten new strategy backend tests, nine maintenance and routing tests, and
  additional browser and model regressions passed locally. See [release
  checkpoints](ROADMAP.md) for the full results and pending CI checks.
- Operator maintenance is isolated from public provisioning. It requires a
  tested matching release, inactive execution flags, an installed agent,
  a successful restart and native form readiness. Failure restores the
  previous jar. Approval is limited to this update and restart. The real
  Paper account, Flex history and any change to execution stay owner gates.

## Progress

| Work item | Status | Notes |
| --- | --- | --- |
| Capture requested scope and acceptance areas | Done | Based on the supplied Trading Strategies requirements |
| Confirm existing architecture and read-only boundary | Done | Existing project roadmap and instructions prohibit broker writes |
| Resolve product-scope conflict | Done | Owner authorized a separate feature; existing portfolio stays read-only |
| Deterministic config and capital calculations | Done | Pure functions and focused regression tests added |
| Persist strategies, enforce concurrent limit, and add APIs | Done | Private SQLite store, account-scoped CRUD, lifecycle, audit, order/fill/position ledgers, and snapshots |
| Paper/Live order integration and market scheduler | Implemented | Opt-in per-mode runner (Gateway TWS path for both modes, Paper Web API retained), MOC/MOO constraints, idempotent intents, reconciliation, and fail-closed calendar windows |
| Strategy management UI | Done | Responsive configuration, lifecycle and emergency-stop controls, history, valuation chart, and CSV export |
| Paper parity for existing functionality | Implemented | Dashboard, history, calendar/ranking (full-history totals), benchmarks and diagnostics follow the logged-in account; live/paper isolated (section 6) |
| Acceptance and integration | Four Paper combinations passed | Release `e466ede` passed [mobile Paper acceptance](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752221734/job/156611597558) and [CI, deployment and HTTPS checks](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752066450). Broker orders and account-specific Flex history remain separate. |

Progress is recorded only when work is implemented and verified. Synthetic
tests do not prove an owner-configured IBKR Paper account will accept orders.
Deployment keeps execution disabled by default in both modes.

## Roadmap

### 0. Scope and safety decision — Done

- [x] Decide that Trading Strategies is a separately authorized product
  capability while the existing portfolio remains read-only.
- [x] Implement the broker account, strategy ownership, and authorization
  boundary without weakening existing authentication or read-only routes.
- [x] Confirm execution modes: Paper-only initially; Live added 2026-12-21
  under explicit owner review, still default-off behind its own opt-in.
- [x] Implement emergency-stop behavior and an audit trail.

**Exit gate:** reviewed server-side authorization design before adding order
submission, trading permissions, or a scheduler.

### 1. Deterministic strategy domain — Done

- [x] Add validated strategy configuration and enforce the 10-saved-strategy
  limit in domain logic.
- [x] Implement capital-event summation, equity, net P&L, and simple
  net-capital return calculations.
- [x] Complete fee-aware realized P&L and mark-based unrealized P&L.
- [x] Enforce paired transfers that preserve combined net allocated capital.
- [x] Implement net-capital return calculations and mode/currency-isolated
  weighted aggregation.
- [x] Add focused tests for transfer boundaries and currency isolation.
- [x] Add focused tests for fees, fills, realized P&L, and snapshot consistency.

**Progress note:** fill-level commissions are included in strategy cash,
average cost, realized P&L, and fees. Fresh verified bid marks support
unrealized value snapshots; unavailable marks remain unavailable rather than
being replaced with estimates.

### 2. Persistence, API, and lifecycle — Done

- [x] Add private SQLite strategy/config storage, capital ledger initialization,
  archival, owner scoping, and database permission checks.
- [x] Enforce the strategy limit transactionally under
  concurrent create requests.
- [x] Wire the store through authenticated, CSRF-protected strategy API routes.
- [x] Add lifecycle transitions, a global stop, and durable order/fill/position
  ledgers without changing existing portfolio calculations or API contracts.
- [x] Add component tests for concurrency, ownership, persistence, and
  account isolation.

**Exit gate:** existing read-only behavior and historical portfolio results
remain unchanged; negative authorization tests pass.

### 3. Paper/Live execution and market scheduling — Implemented; integration pending

- [x] Verify the IBKR Web API MOC and MOO/OPG payload formats.
- [x] Verify Nasdaq NMS listing eligibility and MOC/MOO order-shape constraints.
- [x] Implement mode-bound adapters (Paper Web API; Gateway TWS for Paper
  and Live), idempotent order intents, reconciliation,
  partial-fill handling, and cash-bounded position sizing.
- [x] Use the published exchange calendar and `America/New_York`; fail closed
  for holidays, early-close MOC entries, DST changes, and missed windows.
- [x] Never sell holdings outside the strategy-specific position ledger; halt
  automation when broker and ledger state disagree.
- [x] Pre-trade leverage/cash guard (owner safety rule, 2026-12-21): before
  ANY strategy order in either mode, estimated full cost (quantity x price
  estimate with gap reserve + commission reserve + pending strategy orders'
  reserved cost) must fit within min(available settled cash, allocated
  strategy capital, order cap). Buying power/margin is never consulted;
  stale/missing/unverifiable cash, FX or price data blocks submission
  (fail closed); sells exceeding the owned position are blocked. Exceeding
  the cash limit immediately terminates ALL strategies in the scope:
  global halt, active strategies HALTED with exits eligible, cancellation
  requested for open entries, audit event and a persistent UI alert. Resuming requires
  the explicit mode confirmation phrase and manual re-enable; never
  auto-resumes.

**Exit gate:** deterministic fake-broker tests pass. Owner Paper/Live
integration checks still require the account owner, verified market-data
permissions, the private opt-in, and (for the Gateway path) Read-Only API
turned off in Gateway settings. TWS executions are current-day only, so
reconciliation must run daily. Unknown orders are never blindly retried.

IBKR's Web API documentation specifies MOC with `orderType: "MOC"` and
`tif: "DAY"`; MOO uses `orderType: "MKT"` and `tif: "OPG"`:
[MOC](https://www.interactivebrokers.com/docs/web-api/order-types/market-on-close.md),
[MOO](https://www.interactivebrokers.com/docs/web-api/order-types/market-on-open.md).
Only verified Nasdaq NMS common stocks are eligible. The scheduler uses a
15:30–15:40 ET MOC submission window and a 09:00–09:10 ET MOO window, leaving
buffer before exchange cutoffs. MOC entries are skipped on early-close days
because a separate early-close submission cutoff is not verified. The published
[NYSE holiday calendar](https://www.nyse.com/trade/hours-calendars) currently
covers 2026–2028; the scheduler refuses new entries that cannot be exited
within that verified horizon. Extend and test the calendar before it expires.
Sizing uses settled cash, the strategy's ledger cash, the configured order cap,
and a 5% gap reserve; the reserve cannot eliminate market-order slippage risk.

### 4. Strategy UI and management — Done

- [x] Add a separate responsive Trading Strategies tab and strategy cards.
- [x] Add strategy configuration create/edit, capital-event recording, and
  archive controls.
- [x] Add configuration, lifecycle controls, order/fill/audit history, and
  individual/global emergency stops with confirmations.
- [x] Show strategy cash, realized P&L, fees, capital return, and separate
  combined totals; do not merge virtual strategy balances into account data.
- [x] Cover loading, empty, error, disconnected, and stale-data states.
  A status line reports loading, last-updated, stale-after-failed-refresh
  (prior rows retained), error with retry, and offline state; Add is
  disabled while loading, offline, or after a failed load, and the safety
  banner reports "status unavailable" until the first successful load.
  Browser regression assertions were added to `tests/browser.py`; the same
  states were verified locally against the real UI code with a synthetic
  DOM harness because this VM cannot run Playwright browsers. Real
  Chromium/WebKit execution remains part of pending GitHub CI.

**Exit gate:** accessible desktop/mobile browser tests exercise actual user
controls and reject unauthorized actions.

### 5. History, recovery, and acceptance — Automated gates complete; owner review pending

- [x] Persist capital events without fabricating missing history or
  backtesting.
- [x] Persist daily equity/P&L snapshots from strategy ledger data and fresh
  broker marks; repeated same-day snapshots update rather than duplicate.
- [x] Add individual equity history charts, activity/order history, and CSV
  export. Combined performance is unavailable if any position lacks a mark.
- [x] Reconcile open order intents and recent fills before resuming after restart.
- [x] Run required local test suites and review existing portfolio
  calculations and security boundaries for regressions. On 2026-12-21,
  after merging current master into the feature branch locally: Python
  265 tests pass with 92% total branch coverage (CI gates 90% total and
  95% for risk/engine/journal; the feature branch alone was at 87% until
  strategy-runner/store/server tests were added), JS 49 tests pass with
  coverage gates, deploy tests 79 pass, infra/network guard tests pass,
  the Java gateway bridge builds and passes its synthetic test, and the
  publication audit plus gitleaks report no findings. The added runner
  tests found and fixed a reconciliation crash: terminal orders were
  aged by a `created_at` field the store never returned, which would
  have halted automation after the first filled or cancelled order.
  Portfolio calculations and read-only API contracts are unchanged in
  the feature diff; strategy routes remain authenticated, CSRF- and
  Origin-protected, account-scoped, Paper-only, and default-off.
- [x] Run GitHub CI, including the Chromium/WebKit browser suites that
  could not run in the local VM. Verify, publication guard,
  connection-diagnostics and Oracle deploy succeeded for both the initial
  strategy release and the Paper-toggle/live-paper release; execution
  shipped default-off both times.
- [x] Refresh the native login bridge jar once through the owner-authorized
  private `refresh_bridge` dispatch: run 50658519342 completed the tested
  bridge replacement and Gateway restart with native readiness confirmed.
- [x] Verify the current release `8a62805` in hosted CI (333 Python, 81 JS,
  97 deploy tests, Chromium/WebKit fixture suites and security checks),
  deploy to Oracle, and pass the restricted HTTPS-only production
  read-only Playwright probe in run 50660590153. No public ingress was
  restored and execution stayed default-off.
- [x] Verify a fresh Paper login, dashboard identity and strategy controls
  through the mobile UI. See [section 10](#10-paper-overnight-settings).
- [ ] Owner review of account-specific data and broker permissions remains
  separate. Automated acceptance excludes Live login and broker trades.

**Exit gate:** all required checks pass. Deployment ships execution
default-off; opening Paper or Live execution remains the owner's separate
private-config and UI action.

### 6. Paper parity and full-history P&L — Implemented; owner Flex setup pending

- [x] Audit every existing feature under Paper login (dashboard/portfolio,
  positions/P&L, performance history, P&L calendar/ranking, benchmarks,
  diagnostics, events, strategy, session lifecycle): account identity,
  history storage, Flex configuration and live-P&L observations are
  account-bound and accept DU accounts; live and Paper data never mix.
  Paper base currency mirrors the live account per IBKR.
- [x] P&L Calendar and P&L Ranking computed over the entire account
  history: calendar all-years total equals the sum of year selections,
  ranking All-history net sums the full per-symbol MTM history, missing
  report days are surfaced (never zero-filled), and the ChangeInNAV
  reconciliation bridge stays intact (FX differences labelled).
  Calendar month/day blocks label the top mover/loser ticker
  (▲/▼ symbol, largest absolute MTM contribution, deterministic ties).
- [x] Per-account Flex configurations in every runtime (legacy single
  config migrates once, legacy token file deleted after migration);
  mode-aware Flex guidance in the UI. Tokens are stored per account on
  the server private config directory only, never returned to the
  browser or logged.
- [x] Owner correction 2026-12-21: the Trade History view/CSV shipped in
  b8009c0 was not requested and has been removed, including the Flex
  Trades parsing/backfill backend (not needed for P&L correctness).
- [x] Tab styling is uniform: one highlighted active tab, all inactive
  tabs (including both P&L tabs) share one background in every state;
  sticky touch hover and P&L coloring cannot leak into tab backgrounds.
- [x] Positions completeness guard (owner bug report 2026-12-21, several
  positions disappeared): if the broker GrossPositionValue exceeds the
  sum of known position values by more than 2%, the full portfolio is
  re-downloaded into staging and swapped in atomically only on
  `accountDownloadEnd`; a failed/partial refresh retains the previous
  complete snapshot. Regression tests cover partial initial download,
  failed refresh, completed refresh with closed positions, duplicate
  callbacks, reconnect, and the snapshot-level guard.
- [x] P&L Calendar vs Ranking reconciliation (owner bug 2026-12-21):
  Calendar is all-in NAV change minus deposits (includes dividends,
  interest, commissions/fees and FX translation); Ranking is per-security
  stock MTM only, with missing report days. ChangeInNAV bridge components
  are now captured per statement interval and both pages show an exact
  bridge (ranking net + MTM not in ranking + dividends/tax/interest/
  commissions/fees/FX/other + residual = calendar). FX differences are
  labelled, not "fixed"; missing bridge data labels the difference
  unattributed instead of silently mismatching. Applies to Paper and
  Live identically.
- [ ] Owner configuration: Paper needs its own Flex token/query created in
  the Paper Client Portal (the live token cannot read the Paper account),
  with Change in NAV fields included; then verify Paper full-history
  Calendar/Ranking totals on the real account.

**Exit gate:** Paper-login acceptance on the real account shows dashboard,
history and full-history calendar/ranking; live behavior unchanged in
regression tests.

## Out of scope

- Backtesting or fabricated historical trades.
- AI stock selection, price prediction, or strategy optimization.
- Short selling, options, or high-frequency trading.
- Additional paid infrastructure or public broker/VNC ports.
- Refactoring existing portfolio calculations or changing their behavior.

## Progress-recording policy

Keep this file limited to public scope, milestone status, and verified
repository work. Do not commit credentials, account identifiers, broker
reports, cookies, live balances, or private operational records. The project
`PROGRESS.md` is intentionally ignored by Git and must not be used as a
substitute for this public roadmap.


### 7. Full project review and bug fixing — 2026-12-21

Systematic review (money path, security/concurrency, UI, deploy) with
regression tests per fix. Highlights: fill-while-cancel-pending no longer
traps positions; leverage-breach termination leaves strategies HALTED
(exit-eligible) instead of DISABLED; multiple strategies can submit in
one window; post-fill cash breach terminates strategies; strategy quotes
require live (non-delayed) ticks and fresh position downloads; tenant
pool lock no longer held across requests; strategy scope requires a
verified broker session; login hashing outside the auth lock; captcha
pre-throttle; Flex/diagnostics requests ignore environment proxies;
Trade History removed and calendar top-mover labels added per owner
correction. Execution remains default-off in both modes.

CI verification for this review shipment runs on master push; execution
remains default-off pending owner Paper/Live acceptance.

### 8. Global stop confirmation responsiveness

Use a non-blocking, mode-bound confirmation dialog. During the explicit
broker reconciliation, display a pending state instead of interpreting
the normal four-second dashboard polling budget as a transport failure;
refresh authoritative control and account state afterward. Retain all
broker-side reconciliation and execution permissions. Browser regression
covers wrong-mode confirmation, a delayed rejected request and a
simulated successful reconciliation. No live order is used for these tests.

Gateway's read-only API mode can reject order-window requests with IBKR
error 321 and omit the completion callbacks. Treat the explicit
read-only rejection as a permission error, not a disconnected session or
an empty order list; no strategy is resumed until a complete fresh
reconciliation succeeds. Paper and Live permissions remain independent.

CAP regression exercises each independent cash, allocation and FX-converted
order cap at its exact cost and one-cent breach, in both synthetic modes.
Cross-currency pending reserves require a positive verified exchange rate
and an independent verified estimate; invalid data blocks submission.

The authenticated resident owner state must be persisted before an HTTP
success acknowledges broker verification or the first dashboard. A
barrier-based HTTP regression proves the response waits for persistence;
the existing mobile restart test retains its immediate durability check.

### 9. Isolated Paper strategy controls

Release `a6562b9` passed [the mobile Paper workflow](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50748666062/job/156600395703)
on a disposable runner. The browser submitted the Paper login once. The
app verified the Paper dashboard through the official Gateway. Port 4002
was open and port 4001 was closed.

- Clear Global Stop succeeded after the account snapshot aged past 15
  seconds. On the native read-only rejection (321), the reader retired
  its SDK socket before the settings change, then verified the same
  Paper identity and downloaded fresh account and order data.
- Both strategies started disabled. Allocation, withdrawal and a transfer
  preserved the expected balances in the disposable ledger. Enable,
  Pause, Resume, Stop and Disable persisted through the API.
- Emergency Stop halted both enabled strategies. With the cash refresh
  callback deliberately withheld, a fresh SDK connection recovered from
  a transient client ID conflict (326). Clearing the global halt left
  both strategies halted until each was resumed separately.
- With a verified contract and fresh broker snapshot, an oversized
  pre-trade check triggered the cash limit. Both strategies stayed
  halted and the no-leverage alert remained visible after reload.

The acceptance guards observed zero broker submissions or cancellations.
Order execution, fills and market windows use synthetic broker tests.
Live login and account-specific Flex history remain outside this check.

The same revision passed [CI, Oracle deployment and production HTTPS checks](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50748630706).
The suite covered 362 Python tests, 83 JavaScript tests and 99 deployment
tests. Python coverage reached 91% overall and 100% for risk, engine and
journal. Chromium, WebKit and the Java bridge passed, along with the
infrastructure, network and publication checks. The restricted read-only
HTTPS check matched the deployed release to the tested revision.

### 10. Paper overnight settings

In the Paper strategy editor, open **Entry days and profit settings**.
Editing the strategy name now preserves the entry weekdays, weekend holding
and profit reinvestment. New strategies start disabled with all weekdays
selected, weekend holding on and reinvestment off. The form rejects an
empty schedule and Friday alone when weekend holding is off.

Release `e466ede` passed [fresh Paper login and mobile controls](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752221734/job/156611597558).
All four combinations used Monday, Wednesday and Friday as entry days in
New York. The mobile browser created each strategy, reopened it, edited
the name and checked the saved settings. It then enabled, paused, resumed,
stopped, disabled and archived each strategy with Paper reconciliation.

| Hold over weekend | Reinvest profits | Paper lifecycle | Synthetic trading cycle |
| --- | --- | --- | --- |
| Off | Off | Passed | Monday entry, Tuesday exit, fixed capital |
| Off | On | Passed | Monday entry, Tuesday exit, profits included in next sizing |
| On | Off | Passed | Friday entry, Monday exit, fixed capital |
| On | On | Passed | Friday entry, Monday exit, profits included in next sizing |

The same Paper session verified capital history and transfers, empty order
and fill histories, lifecycle audit, flat-position performance, CSV export,
both emergency and cash-limit stops, and the recovery cases in section 9.
The broker write guards recorded no submission or cancellation attempts.
Separate synthetic tests covered MOC entry, MOO exit, fills, commissions
and subsequent sizing. Live login and account-specific Flex reconciliation
remain outside this acceptance.

[Full CI and Oracle deployment](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752066450) passed with 363 Python tests,
91% Python coverage, 83 JavaScript tests, 99 deployment tests and both
mobile browser engines. The [restricted HTTPS browser check](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752066450/job/156614875108)
verified the same revision.


### Paper resident maintenance recovery
The resident-session wrapper now distinguishes a previously verified Paper
account's temporary connection loss from an unverified or revoked login.
During a classified read-only interruption with no unresolved orders, Paper
may wait up to 90 minutes for a verified same-account reconnect, while Live
retains its existing five-minute bound. No orders are submitted during
recovery, and no missed window is replayed. Explicit halts, genuine login
loss, unknown failures, and unresolved orders still require intervention.
Per-strategy rejection diagnostics identify the fixed stage without exposing
order details or credentials. Existing halted strategies are not automatically
armed by this change.
