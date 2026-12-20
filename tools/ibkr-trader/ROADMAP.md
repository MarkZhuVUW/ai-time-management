# Rad Trader — portfolio and strategy roadmap

Updated 2026-12-20. The owner has authorized a separate Trading Strategies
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
2. **Persistence, API, and initial UI — In progress.** Private SQLite storage,
   atomic create limit, account scope, authenticated/CSRF-protected strategy
   CRUD, archival, capital-event APIs, responsive tab, and configuration
   dialog. Lifecycle controls, execution ledgers, and snapshots remain.
3. **Paper order execution — Not started.** Verify exchange-specific MOC/MOO
   rules, add idempotent order tracking and reconciliation, and use an
   exchange calendar with `America/New_York`.
4. **UI and charts — In progress.** Strategy tab and configuration cards are
   present; lifecycle controls, actual metrics, trade history, charts, and
   export remain unavailable.
5. **Recovery and acceptance — Not started.** Crash/reconnect recovery,
   targeted browser tests, full CI, and owner-verified Paper Trading checks.

Detailed progress and acceptance gates are in
[TRADING_STRATEGIES_ROADMAP.md](TRADING_STRATEGIES_ROADMAP.md). No actual
securities trades or production deployment are part of development acceptance.
