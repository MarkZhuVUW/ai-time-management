# Rad Trader engineering requirements
- Read README.md and the public migration/release notes before modifications. Private operational records must never be committed here.
- Every relevant CI run must execute all automated suites (Python, JS, Chromium, WebKit, Java native bridge, deployment, OCI and network guards). Do not skip tests, weaken assertions or lower coverage gates to obtain a pass.
- Do not commit new unrelated changes while a tested release is deploying; preserve current-project guard and rollback.
- Finish by verifying full CI and production acceptance. Distinguish synthetic fixtures from actual broker evidence; verify historical completeness and never manufacture missing P&L or NAV.
- Preserve the private account-bound report archive and secure device access. Keep the existing portfolio and account API read-only; any new strategy trading path must be separately authenticated and default-off; Paper and Live execution each require their own explicit private-config opt-in plus the global-halt confirmation, per the owner's 2026-12-21 reviewed scope. No raw reports, credentials, cookies, account identifiers or financial values in CI logs or Git.

## Credentialed Paper acceptance
Trading Strategies is retired from production by the owner. Do not run
credentialed strategy acceptance for the retirement or routine read-only
changes; keep the isolated regression suites intact. Only if active strategy
execution is explicitly reinstated by the owner, before delivering
trading/login/strategy-control changes, run the separate manual
**RadTrader isolated real Paper acceptance** workflow on the exact reviewed
master revision, in addition to ordinary CI and production HTTPS checks.
The credentialed job uses a fresh disposable GitHub-hosted runner, a pinned
official Gateway, a separate Paper-only environment secret, actual mobile UI
and broker reconciliation, and a disposable strategy ledger. It does not
connect to Oracle, use production credentials, expose an inbound listener, or
submit/cancel broker orders. Never infer real Paper login success from mock
tests or an already-authenticated resident session. If MFA, missing broker
permissions, or a real acceptance check fails, report the precise stage and do
not say acceptance passed. Keep the production owner/Cloudflare protections
unchanged. Run on demand, not on untrusted pull requests or a periodic schedule.
