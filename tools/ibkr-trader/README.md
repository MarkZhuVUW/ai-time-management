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
- Compare the portfolio and published indices using identical observable cash
  flows, simple return, and the same NZD valuation dates. Daily ECB reference
  rates are approximations, not executed FX. Do not silently substitute a
  price index for a total-return index; indicate when dividends are excluded.

- Benchmark simulation keeps a non-short index holding and a separate signed
  cash ledger. A withdrawal exceeding hypothetical assets becomes an explicit
  zero-interest accounting shortfall, repaid by subsequent deposits. Unpriced
  flows remain cash until the next verified observation. Undefined returns
  during nonpositive net capital are gaps, not zeroes. These assumptions are
  identified on the comparison; they are not actual borrowing or execution.
