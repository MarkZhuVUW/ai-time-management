# Trading Strategies — Roadmap and Progress

Last reviewed: 2026-12-20

## Status

**In progress — strategy configuration management.** The owner has explicitly
authorized the separate Trading Strategies feature. The existing portfolio
remains read-only and its behavior must remain unchanged.

Strategy configuration is Paper Trading only. Authenticated, CSRF-protected
CRUD, capital-event recording, and a responsive management view are
implemented. Broker order execution, lifecycle controls, performance history,
and a scheduler are not implemented. Live Trading remains disabled and is not
authorized by this roadmap.

The existing portfolio and account API retain their read-only behavior:
[current Rad Trader roadmap](ROADMAP.md) and [project instructions](AGENTS.md).

## Progress

| Work item | Status | Notes |
| --- | --- | --- |
| Capture requested scope and acceptance areas | Done | Based on the supplied Trading Strategies requirements |
| Confirm existing architecture and read-only boundary | Done | Existing project roadmap and instructions prohibit broker writes |
| Resolve product-scope conflict | Done | Owner authorized a separate feature; existing portfolio stays read-only |
| Deterministic config and capital calculations | Done | Pure functions and focused regression tests added |
| Persist strategies, enforce concurrent limit, and add APIs | In progress | Private SQLite store, account-scoped CRUD, capital-event/transfer APIs, and concurrent create-limit tests |
| Paper order integration and market scheduler | Not started | No order submission or scheduler exists |
| Strategy configuration UI | In progress | Responsive tab, create/edit, and archive controls; browser test added |
| Performance, history, charts, recovery, and acceptance | Not started | No verified strategy executions or performance snapshots exist |

Progress is recorded only when work is implemented and verified. Do not infer
completion from a planned milestone or from a running gateway. Strategy
configuration CRUD does not mean automated trading is complete.

## Roadmap

### 0. Scope and safety decision — Done

- [x] Decide that Trading Strategies is a separately authorized product
  capability while the existing portfolio remains read-only.
- [ ] Implement the broker account, strategy ownership, and authorization
  boundary without weakening existing authentication or read-only routes.
- [x] Confirm Paper Trading is the only initial execution mode; keep Live
  Trading disabled unless separately approved.
- [ ] Implement emergency-stop behavior and an audit trail.

**Exit gate:** reviewed server-side authorization design before adding order
submission, trading permissions, or a scheduler.

### 1. Deterministic strategy domain — In progress

- [x] Add validated strategy configuration and enforce the 10-saved-strategy
  limit in domain logic.
- [x] Implement capital-event summation, equity, net P&L, and simple
  net-capital return calculations.
- [ ] Complete fee-aware realized/unrealized P&L.
- [x] Enforce paired transfers that preserve combined net allocated capital.
- [x] Implement net-capital return calculations and mode/currency-isolated
  weighted aggregation.
- [x] Add focused tests for transfer boundaries and currency isolation.
- [ ] Add focused tests for fees and realized/unrealized P&L.

**Progress note:** strategy configuration, a ten-strategy capacity guard,
capital-event accounting, equity/net-P&L/return calculations, and
mode/currency-isolated weighted aggregation are implemented as deterministic
functions. The ledger records initial capital, transactional allocations,
withdrawals, and paired transfers; it does not yet provide fill-based
performance or fees. Focused unit tests pass without network, broker, or
real-time clock dependencies.

### 2. Persistence, API, and lifecycle — In progress

- [x] Add private SQLite strategy/config storage, capital ledger initialization,
  archival, owner scoping, and database permission checks.
- [x] Enforce the strategy limit transactionally under
  concurrent create requests.
- [x] Wire the store through authenticated, CSRF-protected strategy API routes.
- [ ] Add lifecycle transitions, capital reservations, and order/position
  ledgers without changing existing portfolio calculations or API contracts.
- [x] Add component tests for concurrency, ownership, persistence, and
  account isolation.

**Exit gate:** existing read-only behavior and historical portfolio results
remain unchanged; negative authorization tests pass.

### 3. Paper execution and market scheduling

- [x] Verify the IBKR Web API MOC and MOO/OPG payload formats.
- [ ] Verify exchange-specific eligibility, submission cutoffs, early-close
  handling, and order constraints before implementing submission.
- [ ] Implement a paper-only adapter, idempotency, order reconciliation,
  partial-fill handling, and conservative position sizing.
- [ ] Use an exchange calendar and `America/New_York`; cover holidays, early
  closes, daylight-saving changes, halts, and missed windows.
- [ ] Never sell holdings outside the strategy-specific position ledger; stop
  affected strategies when broker and ledger state disagree.

**Exit gate:** deterministic fake-broker tests pass, followed by explicitly
approved Paper Trading integration checks. Never blindly retry unknown orders.

IBKR's Web API documentation specifies MOC with `orderType: "MOC"` and
`tif: "DAY"`; MOO uses `orderType: "MKT"` and `tif: "OPG"`:
[MOC](https://www.interactivebrokers.com/docs/web-api/order-types/market-on-close.md),
[MOO](https://www.interactivebrokers.com/docs/web-api/order-types/market-on-open.md).
These payload examples do not establish eligibility, submission cutoffs, or
early-close handling for every exchange or contract.

### 4. Strategy UI and management — In progress

- [x] Add a separate responsive Trading Strategies tab and strategy cards.
- [x] Add strategy configuration create/edit, capital-event recording, and
  archive controls.
- [ ] Add configuration, lifecycle controls, details, trade history, and
  individual/global emergency stops with confirmations.
- [ ] Show strategy and combined capital returns as distinct from account,
  daily, trade, and annualized returns.
- [ ] Cover loading, empty, error, disconnected, and stale-data states.

**Exit gate:** accessible desktop/mobile browser tests exercise actual user
controls and reject unauthorized actions.

### 5. History, recovery, and acceptance

- [x] Persist capital events without fabricating missing history or
  backtesting.
- [ ] Persist actual equity/P&L snapshots from verified executions.
- [ ] Add individual and combined performance charts, activity/order history,
  and CSV export.
- [ ] Verify restart and gateway-reconnection reconciliation before resuming.
- [ ] Run required tests and CI; review existing portfolio calculations and
  security boundaries for regressions.

**Exit gate:** all required checks pass. No production deployment or Live
Trading enablement is implied by roadmap completion; both require separate
authorization and acceptance.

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
