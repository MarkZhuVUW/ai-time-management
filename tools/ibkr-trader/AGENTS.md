# Rad Trader engineering requirements
- Read README.md and the public migration/release notes before modifications. Private operational records must never be committed here.
- Every relevant CI run must execute all automated suites (Python, JS, Chromium, WebKit, Java native bridge, deployment, OCI and network guards). Do not skip tests, weaken assertions or lower coverage gates to obtain a pass.
- Do not commit new unrelated changes while a tested release is deploying; preserve current-project guard and rollback.
- Finish by verifying full CI and production acceptance. Distinguish synthetic fixtures from actual broker evidence; verify historical completeness and never manufacture missing P&L or NAV.
- Preserve the private account-bound report archive and secure device access. Keep the existing portfolio and account API read-only; any new strategy trading path must be separately authenticated and default-off; Paper and Live execution each require their own explicit private-config opt-in plus the global-halt confirmation, per the owner's 2026-12-21 reviewed scope. No raw reports, credentials, cookies, account identifiers or financial values in CI logs or Git.
