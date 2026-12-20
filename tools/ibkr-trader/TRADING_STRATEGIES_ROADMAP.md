# Trading Strategies — Roadmap and Progress

Last reviewed: 2026-12-20

## Status

**In progress — deterministic domain foundation.** The owner has explicitly
authorized the separate Trading Strategies feature. The existing portfolio
remains read-only and its behavior must remain unchanged.

Initial implementation is Paper Trading only. No broker order API, scheduler,
or deployment change has been made. Live Trading remains disabled and is not
authorized by this roadmap.

The existing portfolio and account API retain their read-only behavior:
[current Rad Trader roadmap](ROADMAP.md) and [project instructions](AGENTS.md).

## Progress

| Work item | Status | Notes |
| --- | --- | --- |
| Capture requested scope and acceptance areas | Done | Based on the supplied Trading Strategies requirements |
| Confirm existing architecture and read-only boundary | Done | Existing project roadmap and instructions prohibit broker writes |
| Resolve product-scope conflict | Done | Owner authorized a separate feature; existing portfolio stays read-only |
| Deterministic config and capital calculations | In progress | Pure functions and focused regression tests added |
| Persist strategies, enforce concurrent limit, and add APIs | In progress | Private SQLite store and concurrent create-limit tests; HTTP API not wired |
| Paper order integration and market scheduler | Not started | No order submission or scheduler exists |
| UI, history, charts, recovery, and acceptance | Not started | No strategy UI or production integration exists |

Progress is recorded only when work is implemented and verified. Do not infer
completion from a planned milestone or from a running gateway.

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
- [x] Implement independent capital ledger, equity, fees, realized/unrealized
  P&L, and simple net-capital return calculations.
- [x] Implement weighted combined return, transfer invariants, archived
  history, and Paper/Live separation.
- [x] Add focused unit tests for limits, zero/negative capital, reinvestment,
  fees, transfers, archival, and combined calculations.

**Progress note:** strategy configuration, a ten-strategy capacity guard,
capital-event accounting, equity/net-P&L/return calculations, and
mode/currency-isolated weighted aggregation are implemented as deterministic
functions. Focused unit tests pass without network, broker, database, or
real-time clock dependencies. Persistence and API-level concurrency are not
implemented yet.

### 2. Persistence, API, and lifecycle — In progress

- [x] Add private SQLite strategy/config storage, capital ledger initialization,
  archival, owner scoping, and database permission checks.
- [x] Enforce the strategy limit transactionally under
  concurrent create requests.
- [ ] Wire the store through authenticated, CSRF-protected strategy API routes.
- [ ] Add lifecycle transitions, capital reservations, and order/position
  ledgers without changing existing portfolio calculations or API contracts.
- [ ] Add component tests for concurrency, ownership, persistence, and
  strategy isolation.

**Exit gate:** existing read-only behavior and historical portfolio results
remain unchanged; negative authorization tests pass.

### 3. Paper execution and market scheduling

- [x] Verify that the IBKR TWS API documents MOC and MOO/OPG order types.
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

IBKR's documentation describes MOC as an order type and MOO as a market order
with OPG time-in-force:
[MOC](https://www.interactivebrokers.com/docs/tws-api/order-types/market-on-close),
[MOO](https://www.interactivebrokers.com/docs/tws-api/order-types/market-on-open).
This does not establish support or cutoffs for every exchange or contract.

### 4. Strategy UI and management

- [ ] Add a separate responsive Trading Strategies tab and strategy cards.
- [ ] Add configuration, lifecycle controls, details, trade history, and
  individual/global emergency stops with confirmations.
- [ ] Show strategy and combined capital returns as distinct from account,
  daily, trade, and annualized returns.
- [ ] Cover loading, empty, error, disconnected, and stale-data states.

**Exit gate:** accessible desktop/mobile browser tests exercise actual user
controls and reject unauthorized actions.

### 5. History, recovery, and acceptance

- [ ] Persist capital events and actual equity/P&L snapshots without
  fabricating missing history or backtesting.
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
