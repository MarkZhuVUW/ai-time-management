# Rad Trader — portfolio and strategy roadmap

Updated 2026-12-21. The owner has authorized a separate Trading Strategies
feature, superseding the earlier no-trading scope for this new capability.
Preserve the existing portfolio as read-only: do not change its account
calculations, authentication, or broker-read behavior. The strategy feature
integrates with the existing IBKR login: a Paper Trading toggle selects the
Paper account (unticked = live), existing functionality shows the logged-in
account with full Paper parity, and strategy execution for both modes is
default-off behind separate private-config opt-ins plus the global halt.

## Paper overnight settings · 2026-12-21

Release `e466ede` passed [all four Paper configurations](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752221734/job/156611597558)
and [CI, deployment and restricted HTTPS verification](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50752066450).
The mobile editor now preserves custom entry days, weekend holding and
profit reinvestment across edits. The [scenario results](TRADING_STRATEGIES_ROADMAP.md#10-paper-overnight-settings)
distinguish the Paper session checks from simulated order fills.

## Paper strategy controls · 2026-12-21

Release `a6562b9` passed [isolated Paper acceptance](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50748666062/job/156600395703)
and [CI, Oracle deployment and production HTTPS checks](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50748630706).
The mobile workflow verified a fresh login, account refresh, strategy
controls, ledger transfers, two-strategy emergency stop and a persistent
cash-limit halt. No broker order was placed or cancelled.
See the [strategy acceptance record](TRADING_STRATEGIES_ROADMAP.md#9-isolated-paper-strategy-controls)
for the recovery cases and verification limits.

## Paper login recovery checkpoint · 2026-12-21

- Read-only SDK diagnostics showed repeated handshake failure before account
  identity was available and the native form returned to login-ready. This
  does not establish why the broker refused the login.
- Login agent now explicitly verifies the native Paper-mode selector before
  entering credentials, including ordinary mode buttons; unproven mode
  fails closed. Inline rejection and a returned native login screen are
  surfaced without automatic credential replay. Explicit action errors
  also remain visible across successful dashboard polls.
- Release `aa42bf5` passed the full hosted validation and private Oracle
  deployment in [50671148798](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50671148798):
  337 Python tests (91% branch-inclusive coverage), 81 JS checks, 97
  deployment checks, Java bridge, Chromium/WebKit, infrastructure, network
  and publication checks. The explicitly authorized Gateway-agent-only
  refresh/restart and subsequent HTTPS-only production Playwright acceptance
  both passed. Public ingress and execution configuration were not changed.
- That checkpoint covered synthetic fixtures and restricted read-only
  production paths. The subsequent isolated Paper result is recorded above.

## Current handover · 2026-12-21

- Reproduced the pass-2 browser failure before login. Rendering the empty
  calendar references missing coverage summaries. The reconciliation
  containers also lack their summary and detail rows.
- Repaired the empty-state boot and the Calendar/Ranking disclosure controls.
  The mobile UI now retains the expanded strategy after a refresh, exposes an
  All view with yearly contributors, and distinguishes incomplete statements.
  TWR headline and chart use one chain. Position weight, order and value use
  one account-local mark, discarded on lot change, closure or expiry.
- First checkpoint: 77 JS tests passed with coverage. Both browser engines
  passed the login and portfolio suites using fixtures. Full revision CI and
  real-account acceptance remain separate gates.

- Second checkpoint. Closed a stale session access path and stopped late
  submissions after slow quotes, logout or missed auction windows. Exclude
  unintended weekend holds on holiday weeks. Added verified, fee-aware open
  position returns and close snapshots. See the strategy ledger below.
- Local validation on the handover revision passed 81 JS checks, 88
  deployment checks, 7 infrastructure checks and 3 network checks. All five
  Playwright suites passed in Chromium and WebKit with synthetic data.
  323 of 330 Python tests passed locally. The seven component setups need Unix
  sockets and the native bridge test needs X11. The hosted run must verify both.
- Release record. Track the exact commit in [Rad Trader CI](https://github.com/MarkZhuVUW/ai-time-management/actions/workflows/rad-trader-ci.yml).
  Verify, publication, Oracle health, attended bridge maintenance, private
  browser acceptance and owner broker acceptance are distinct gates. The
  bridge update has explicit owner approval for this handover only. No
  execution opt-in, broker order, exposure of public ports or real login
  is part of that approval.

## Continuation checkpoint · 2026-12-21

- Verified the exact handover commit `104876e` in hosted run
  [50658171146](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50658171146):
  81 JS checks, 330 Python tests (91% branch-inclusive coverage; legacy
  risk/engine/journal 100%), 88 deploy tests, all five Chromium/WebKit
  suites, Java bridge, infrastructure/network and privacy checks passed.
  Oracle deployed with its health/rollback gate. The ordinary hosted
  production browser probe cannot reach the private-only HTTPS route;
  never restore public ingress to make that check green.
- Reproduced a resident Gateway logout/rewarm race locally. Revoking a
  lease no longer allows native prewarming until its in-flight requests
  and release complete. Ownership persistence is revoked in the same
  locked operation as the lease, expired parked sessions drain safely,
  and the HTTP test waits for the actual release while still asserting
  immediate cookie revocation and exactly one cleanup. Final strategy
  dispatch/cancellation also checks the bound account under the same lock
  as close/reset; revocation happens before joining the scheduler, avoiding
  a lock inversion. Three deterministic regression cases cover release,
  parked expiry and close while a stale strategy worker drains.
- Local validation after the fix: 68 focused tenant/server/strategy tests
  passed; 326 of 333 full Python tests passed, with seven Unix-domain-socket
  component setups blocked by the local sandbox. The full hosted suite
  remains mandatory. No broker login, order or configuration change was
  performed by these tests.

- The prior owner-approved Gateway-only maintenance
  [50658519342](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50658519342)
  passed hosted verification, deployed the tested revision, replaced the
  installed Paper-capable login agent, restarted Gateway and verified the
  native login form. The separate private production Playwright
  read-only acceptance succeeded as well; the maintenance run is green.
  Real owner login and Paper Flex configuration remain separate gates;
  any actual trading is owner-controlled.
- Owner approved Rad Trader-only routine HTTPS acceptance. Implemented a
  dedicated loopback-only Caddy vhost with the same certificate name and
  exact broker-only route, validated existing servers unchanged and
  rejected other hosts; a fixed forced SSH command uses only the existing
  deployment key and can reach only that vhost. No remote forwarding,
  shell, operator key for ordinary runs, public ingress or paid resource.
  The proxy uses root-only temporary SSH keys on disposable CI and
  checks the exact tested release over verified TLS. Six mocked boundary
  checks, real local binary relay and rollback tests raised the deployment
  suite to 97 passing. Verified actual Caddy adapter parity for private
  and shared listeners. The one-time protected `setup_https_check` dispatch
  succeeded, and the second attempt of [50660590153](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50660590153)
  passed the routine HTTPS-only production Playwright probe. The actual TLS ingress is
  the existing edge host when the deployment uses a private ARM jump;
  the restricted check account stays on that ingress and the existing
  owner-access audit now verifies its exact forced command, sole CI key,
  locked password, dedicated group and root-owned relay digest. No
  general SSH access to the ARM backend is added.
- Release `8a62805` was verified and deployed in the same run: 333 Python
  tests (91% branch-inclusive coverage; legacy risk/engine/journal 100%),
  81 JS checks, 97 deploy tests, all five Chromium/WebKit fixture suites,
  native bridge, infrastructure/network and privacy checks passed. The
  production probe confirmed the released anonymous/read-only HTTPS path;
  the real owner account, Paper Flex setup and actual execution were not
  exercised. Paper and Live execution opt-ins remain disabled.

## Paper login follow-up · 2026-12-21

- A read-only production investigation showed the Paper API listener was
  available while the app remained in its login-wait stage. Synthetic
  regression tests reproduced the identity-format rejection: the old
  validation accepted U and DU, but not the DUR Paper variant. Use one
  strict identifier validator across Gateway, session persistence, Flex,
  history and portfolio scope; preserve each exact account identity and
  enforce the same selected trading mode and private opt-ins. The Paper
  UI no longer asserts that mobile verification is required. All regression
  inputs are synthetic. Real owner Paper/Flex acceptance is still separate.
  No additional Gateway restart or public ingress is required by this
  code change.
- Release `c881fdc` passed [CI 50667609688](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50667609688): 335 Python, 81 JS, 97 deploy checks, both browser engines, privacy, Oracle deployment and restricted production HTTPS acceptance. The one-time diagnostic workflow was removed after its approved run; no extra public access or Gateway restart was performed.

## Native Paper login follow-up · 2026-12-21

- A second approved read-only SDK diagnostic found that the native form
  returned before an API handshake completed. The SDK had no authorized
  account callback. This is separate from the corrected Paper identity
  validation and must not be presented as a confirmed broker login.
- Verify the account-mode selection after clicking either a toggle or a
  plain native button; do not send Paper credentials into an unproven
  generic form. Recognize explicit inline rejection labels without exposing
  native text. A Paper attempt with a returned form, a failed SDK handshake
  and no verified identity offers manual recovery rather than continuing
  an indefinite confirmation wait. No automatic credential replay,
  authentication bypass or broker writes.
- Synthetic tests cover ordinary mode buttons, mode evidence, inline
  rejection, returned form recovery, and an already verified SDK identity.
  The tested bridge refresh and real owner login are separate acceptance
  gates; execution remains disabled.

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

1. **Deterministic strategy domain — Complete.** Validated mode-specific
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
   history, verified snapshots and chart, and CSV export are available.
5. **Paper parity and full-history P&L — Implemented.** Existing
   functionality follows the logged-in account; live/Paper history and Flex
   configurations are isolated; P&L Calendar and Ranking totals cover the
   entire account history with a ChangeInNAV reconciliation bridge, and
   calendar blocks label the top mover/loser ticker. Paper needs its own
   Flex token/query with Change in NAV fields. (A Trade History view
   shipped briefly was removed 2026-12-21 per owner correction; it was
   never requested.)
6. **Acceptance — Paper controls and release checks passed.**
   The isolated runner verified the Paper dashboard and strategy controls.
   Account-specific Flex reconciliation and broker order execution are
   separate from this acceptance. Execution stays disabled by default.
7. **Review shipment — Live (master 79a3cf8, 2026-12-21).** Full-project
   review fixes (money path, security/concurrency, UI, deploy), Trade
   History removal per owner correction, calendar top mover/loser.
   CI verify/privacy/connection-diagnostics/Oracle deploy green; the
   previously stale production-acceptance probe was repaired and passed
   in the continuation checkpoint.
8. **Pass-2 review + owner bug fixes — Implemented 2026-12-21.**
   Headline return is now IBKR-methodology TWR (was simple return, the
   cause of the Since-Inception mismatch vs IBKR); displayed Net Liq,
   Daily P&L (account reqPnL), cash and position values are IBKR-reported
   verbatim with local estimates only as marked fallback, never
   alternating (jumping-numbers fix, plus monotonic snapshot sequencing
   and consistent decimals); displaced-session re-login restores data
   with one credential entry; every screen simplified with key figures
   first and small print behind expandable 详情/Details; flaky-test
   hardening (real-HTTP component polling deadlines). Execution remains
   default-off both modes.

Detailed progress and acceptance gates are in
[TRADING_STRATEGIES_ROADMAP.md](TRADING_STRATEGIES_ROADMAP.md). No actual
securities trades or production deployment are part of development acceptance.


## Paper native disclaimer recovery · 2026-12-21
- Actual owner-authorized Paper test on Oracle reached the native IBKR disclaimer: the account is a simulator, not a brokerage account. The API listener opened but login did not finish until the acknowledgement. After acknowledging the observed simulator-only disclaimer, the independent official SDK returned a Paper account identity and Net Liquidation data (existence only, no private values recorded): [run 50676336651](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50676336651). No live account, orders, account values or credentials were included in logs; execution and private ingress remained unchanged.
- The bridge now recognizes this exact informational dialog exclusively following an explicitly selected, recent Paper login, requires a unique enabled acceptance button and does not retry or acknowledge live, unknown, stale, ambiguous or authentication dialogs. Synthetic regression cases cover these boundaries. The production release must pass full CI and a new native Paper login to verify the permanent behavior; the diagnostic workflow and script are removed.

- Owner screenshot subsequently showed the old browser account pin refusing the newly logged-in Paper identity. This is expected isolation, not a failed broker authentication. The mismatch dialog now exposes the existing explicit CSRF-protected disconnect-and-relogin action; no automatic account rebind or cross-account data is allowed. A synthetic mobile browser regression displaces Live with a different Paper identity, proves the new balance is denied, declines then explicitly confirms disconnect, verifies old cookie rejection and logs in to a fresh Paper lease with independent data. Local WebKit passed.

- Final release `6d60934` passed all hosted suites and the restricted Oracle HTTPS acceptance. The installed native Gateway bridge update and its restart succeeded in [run 50677672279](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50677672279). On 2026-12-21 10:06 Auckland time the owner succeeded at signing in to Paper from the actual RadTrader app. Independent read-only official SDK verification [run 50679948122](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/50679948122) independently confirmed the Paper identity and Net Liquidation response, without replaying credentials. The one-time acceptance files were removed. No live login, orders, execution or ingress change.
