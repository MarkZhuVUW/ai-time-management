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

1. **Deterministic strategy domain — In progress.** Independent configuration,
   10-strategy limit, capital ledger, equity, and weighted-return calculations.
2. **Persistence and API — Not started.** Transactional create limit, owner
   isolation, lifecycle controls, archival, capital events, and snapshots.
3. **Paper order execution — Not started.** Verify exchange-specific MOC/MOO
   rules, add idempotent order tracking and reconciliation, and use an
   exchange calendar with `America/New_York`.
4. **UI and charts — Not started.** Add a separate responsive tab, cards,
   details, trade history, and individual/combined performance history.
5. **Recovery and acceptance — Not started.** Crash/reconnect recovery,
   targeted browser tests, full CI, and owner-verified Paper Trading checks.

Detailed progress and acceptance gates are in
[TRADING_STRATEGIES_ROADMAP.md](TRADING_STRATEGIES_ROADMAP.md). No actual
securities trades or production deployment are part of development acceptance.
