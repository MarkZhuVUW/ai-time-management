# Rad Trader — current read-only roadmap

Updated 2026-12-07 (Auckland). Latest explicit owner instructions supersede earlier trading plans: temporarily remove trading, provide secure phone access without installing Tailscale, and retain real-time balances, positions and quotes. Owner accepts periodic broker verification and explicitly declined the daily-report alternative.

## Product

- One responsive portfolio overview, NZD totals/cash/leverage, native-currency holdings and available market quotes.
- Interactive real-history chart and selectable country benchmarks only when documented actual feeds are connected. Keep unavailable states honest.
- No order ticket, buy/sell, preview, submit, cancel, broker warning acceptance, trading resume or other broker writes. Broker permissions/client and website routes must enforce read-only behavior.
- Phone opens ordinary HTTPS and logs into this website. No Tailscale phone installation; its existing private CI transport may remain.
- Protected gateway GUI entry for necessary IBKR authentication and phone approval. Do not copy IBKR Mobile/ChatGPT connector sessions or bypass broker authentication.

## Delivery gates

1. Remove trading UI and HTTP endpoints; refuse live-enabled config; exclude retired engine/journal from runtime; test authenticated attempts to restore write paths.
2. Add official IB Gateway/TWS read adapter, account discovery without fabricated ids, NZD validation, balances, positions, real-time/delayed/unavailable quote labels, connection loss and reconnect handling. No order-placement APIs in the client.
3. Install the official signed-source/hash-pinned gateway/SDK on the existing free host; measure memory, retain the existing app, and avoid paid fallback. Broker/VNC listeners remain private.
4. Configure ordinary HTTPS, strong independent website login and authenticated gateway verification proxy. Disable trusting Tailscale headers on public requests; keep account data inaccessible before login. No direct public broker or VNC ports.
5. Owner completes real gateway login/2FA. Verify actual account reads, permissions, quote freshness, restart/re-authentication and phone behavior. A running gateway/login page is not a connected account.
6. Complete real historical NAV/transfers and properly licensed NZD benchmark feeds; do not relabel sample or price-only data as actual total return.

All code changes need appropriate tests and test-gated deployment. Progress is recorded in root and project PROGRESS.md with exact commits/runs, current limitations and safe resume instructions. No actual securities trades are part of development or acceptance.
