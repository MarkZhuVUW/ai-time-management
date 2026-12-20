# Rad Trader — portfolio and strategy roadmap

Updated 2026-12-21. The owner has authorized a separate Trading Strategies
feature, superseding the earlier no-trading scope for this new capability.
Preserve the existing portfolio as read-only: do not change its account
calculations, authentication, or broker-read behavior. The strategy feature
integrates with the existing IBKR login: a Paper Trading toggle selects the
Paper account (unticked = live), existing functionality shows the logged-in
account with full Paper parity, and strategy execution for both modes is
default-off behind separate private-config opt-ins plus the global halt.

## Product

- Keep the responsive account overview, NZD totals, holdings, quotes, history,
  calendar, ranking, and current read-only account operations unchanged.
- Add an independently routed Trading Strategies tab, strategy-specific
  persistence, controls, performance accounting, and Paper Trading execution.
- Never include virtual strategy allocations in account deposits, account NAV,
  or existing portfolio performance.
- No backtesting, fabricated trades, paid services, additional public ports,
  or deployment during development.
- Retain ordinary HTTPS access, existing authentication/CSRF protections,
  and protected Gateway access. Do not bypass broker authentication.

## Delivery gates and progress

1. **Deterministic strategy domain — Complete.** Validated Paper-only
   configuration, 10-strategy limit, capital-event calculations, equity, and
   weighted-return calculations.
2. **Persistence, API, and lifecycle — Implemented.** Private SQLite storage,
   account scope, authenticated/CSRF-protected CRUD, order/fill/position
   ledgers, lifecycle transitions, emergency stops, and audit history.
3. **Paper/Live order execution — Implemented; integration pending.** Explicit
   per-mode private opt-ins enable the scheduler (Gateway TWS path for both
   modes, Paper Web API retained), restricted MOC/MOO orders, fill
   reconciliation, and a fail-closed `America/New_York` calendar.
4. **UI and charts — Implemented.** Strategy controls, capital/order/fill
   history, on-demand equity snapshots and chart, and CSV export are available.
5. **Paper parity and full-history P&L — Implemented.** Existing
   functionality follows the logged-in account; live/Paper history and Flex
   configurations are isolated; P&L Calendar and Ranking totals cover the
   entire account history with a ChangeInNAV reconciliation bridge, and
   calendar blocks label the top mover/loser ticker. Paper needs its own
   Flex token/query with Change in NAV fields. (A Trade History view
   shipped briefly was removed 2026-12-21 per owner correction; it was
   never requested.)
6. **Acceptance — Pending.** GitHub CI verify (including Chromium/WebKit
   browser suites) and Oracle deploy succeeded for the strategy and
   Paper-toggle releases with execution default-off. Owner-verified
   Paper/Live acceptance, the one-time bridge-jar refresh dispatch, and
   Paper Flex configuration remain.

Detailed progress and acceptance gates are in
[TRADING_STRATEGIES_ROADMAP.md](TRADING_STRATEGIES_ROADMAP.md). No actual
securities trades or production deployment are part of development acceptance.
