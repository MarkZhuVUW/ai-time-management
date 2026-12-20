# Rad Trader — portfolio and strategy roadmap

Updated 2026-12-21. The owner has authorized a separate Trading Strategies
feature, superseding the earlier no-trading scope for this new capability.
Preserve the existing portfolio as read-only: do not change its account
calculations, authentication, or broker-read behavior. The strategy feature
starts in Paper Trading only. Live Trading remains disabled pending a separate
explicit review.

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
3. **Paper order execution — Implemented; integration pending.** An explicit
   private opt-in enables the Paper Web API scheduler, restricted MOC/MOO
   orders, fill reconciliation, and a fail-closed `America/New_York` calendar.
4. **UI and charts — Implemented.** Strategy controls, capital/order/fill
   history, on-demand equity snapshots and chart, and CSV export are available.
5. **Acceptance — Pending.** Local Python (265 tests, 92% coverage), JS,
   deploy, infra/network, Java bridge, and publication-audit suites pass
   after merging current master into the feature branch; strategy UI
   loading/empty/error/disconnected/stale states are implemented and
   covered by browser regression assertions plus a synthetic DOM check.
   GitHub CI (including Chromium/WebKit browser suites) and
   owner-verified Paper-account acceptance remain.

Detailed progress and acceptance gates are in
[TRADING_STRATEGIES_ROADMAP.md](TRADING_STRATEGIES_ROADMAP.md). No actual
securities trades or production deployment are part of development acceptance.
