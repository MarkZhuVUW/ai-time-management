# Airport SaaS — MVP Roadmap / Zero Fixed Cost First

Updated 2026-12-03 — v2 production-readiness audit; normative release contract appended below. Planning only; no code imports, deployment, signup, purchase or payment activation. Target: 1–20 initial users of a lawfully authorized commercial VPN service. Chinese-language audience; cross-border telecom permissions, provider approval, privacy and payment underwriting are hard production gates. Free tier is a cost objective, not permission or an SLA.

## Non-negotiable objectives
- Zero paid software licenses; local development and sandbox testing at NZ$0.
- Target NZ$0 recurring control-plane cost for tiny usage; no pre-purchased resources or minimum subscriptions.
- Reuse Xboard built-in UI, billing and admin before considering DK Theme. No custom client/protocol, microservices, Kubernetes, referrals, native apps, annual plans or unnecessary analytics.
- Do not rely on trial cycling, multiple accounts to bypass limits, false eligibility, artificial activity to avoid reclamation, or free plans that forbid the actual commercial workload.
- Production must have a funded fallback for continuity/refunds; never promise zero total operating cost. Network service capacity, payment fees, legal fees and taxes are separate.
- Keep project isolated under tools/airport-saas; separate workflow and secrets; never publish via existing GitHub Pages allowlist or expose private monorepo data.

## Cost-first architecture (candidate, not deployed)
| Layer | Default | Backup / decision | Fixed software/service cost target |
|---|---|---|---:|
| UI | Xboard native frontend | DK Theme only if needed; static preview via Cloudflare Pages | 0 |
| Backend | Xboard Laravel, Docker Engine | small approved Linux VM | 0 |
| Database | SQLite on persistent volume (official default) | MySQL/MariaDB on same host if concurrency/tests require | 0 |
| Queue/cache | upstream-supported Redis configuration | Valkey only after integration tests and license review | 0 |
| Compute | Oracle Always Free candidate for control plane | eligible free compute or a low-cost paid VM | 0 conditional |
| Domain | EU.org free delegated subdomain application | provider preview subdomain for tests; existing authorized domain or paid domain if required | 0 conditional |
| DNS/HTTPS | free DNS + Let's Encrypt | compatible provider DNS | 0 |
| Email | Brevo free (300/day) | Resend free (100/day, 3000/month; verified sender domain requirements) | 0 conditional |
| Monitoring | Uptime Kuma; external free checks if approved | alert on downtime and quota | 0 |
| Backups | encrypted DB/config backup to approved free storage quota | paid storage if quota/recovery fails | 0 conditional |
| CI | private GitHub Actions free included minutes | local tests if exhausted | 0 conditional |
| Payments | approved no-monthly-fee provider, sandbox first | no real payments until approval | per transaction |
| Network service | separately authorized capacity, cost/usage measured | only approved suppliers and terms | TBD |

SQLite is the upstream default, not D1. Source: https://github.com/cedar2025/Xboard/blob/master/docs/en/installation/docker-compose.md . Upstream Compose uses SQLite and Redis; audit PHP patch level and pin image digest. Managed PostgreSQL (Supabase/Neon) and D1 are not drop-in replacements for Laravel's database adapter; do not rewrite billing or auth to save a DB bill that is already zero. Evaluate only if a separately justified component needs one. SQLite concurrency, transaction integrity, backup consistency and persistent volumes require tests.

## Free resources register (checked 2026-12-03, limits may change)
- Oracle Always Free: https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm ; https://www.oracle.com/cloud/free/faq/ . Capacity unavailable in some regions; idle compute may be reclaimed; verify architecture, disk, egress, actual permitted use, account status and recovery. No guarantee of allocation or continuity. Trial US$300/30 days is temporary, not recurring.
- Google Cloud: https://docs.cloud.google.com/free/docs/free-cloud-features ; US$300/90 days trial; eligible e2-micro free usage with region/egress and other billable-resource conditions. Development/test candidate only until exact terms and cost verified.
- AWS: https://aws.amazon.com/free/ ; https://docs.aws.amazon.com/us_en/awsaccountbilling/latest/aboutv2/free-tier-plans.html ; up to US$200 credit, up to 6 months free plan, intended for exploration; paid plan for production. No production dependence on expiring credits.
- EU.org: https://nic.eu.org/policy.html ; https://nic.eu.org/register.html ; small commercial sites accepted as last resort; approval and DNS delegation not guaranteed. Free subdomain is not a purchased independent TLD. Check checkout/sender acceptance and domain-control recovery.
- Cloudflare Pages https://developers.cloudflare.com/pages/platform/limits/ ; Workers https://developers.cloudflare.com/workers/platform/limits/ ; workers.dev https://developers.cloudflare.com/workers/configuration/routing/workers-dev/ ; free Worker 100k requests/day; workers.dev intended for non-business-critical projects. Preview/static frontend only, not an Xboard runtime or network traffic host.
- D1 https://developers.cloudflare.com/d1/platform/pricing/ ; https://developers.cloudflare.com/d1/platform/limits/ ; 5 GB total free storage, hard daily query limits. Alternative for isolated future apps only.
- Supabase https://supabase.com/pricing ; free projects may pause after low activity for one week. Neon https://neon.com/blog/neon-free-plan-1-gb-per-project ; free 1GB/project and 100 CU-hours/project/month, subject to aggregate limits. Neither necessary for current MVP.
- Brevo https://help.brevo.com/hc/en-us/articles/208580669-FAQs-What-are-the-limits-of-the-Free-plan ; Resend https://resend.com/pricing ; https://www.resend.com/blog/new-free-tier . Check transactional email/sender verification and business approval.
- GitHub Pages commercial restrictions https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits .
- Stripe restricted businesses https://stripe.com/legal/restricted-businesses ; China telecom policy https://www.cac.gov.cn/2017-01/26/c_1120381529.htm ; NZ privacy https://www.privacy.org.nz/privacy-principles/12/ . Obtain jurisdiction-specific advice.

## Phase 0 — feasibility and cost gates
Identify permitted jurisdictions, required telecom authorization, merchant acceptance, hosting terms, privacy/retention, abuse handling and employer IP/conflict requirements. Obtain real quotes including tax/egress/fees and assess contribution margin. Verify all free-plan eligibility before procurement. Go/no-go before live paid service.

## Phase 1 — upstream audit
Pin Xboard and evaluate native UI; compare DK Theme only if native UI fails UX criteria. Audit license/third-party assets/security advisories, API compatibility and test baseline. Test SQLite and queue under concurrent payment/usage events. Deliver ADR and reuse matrix.

## Phase 2 — local monorepo initialization
Independent project structure, local Compose, synthetic fixtures, env.example, isolated CI triggers, no published secrets or repository history. Local development at NZ$0. No cloud subscription at this point.

## Phase 3 — MVP UX
Chinese landing, simple pricing, registration/login/recovery, dashboard, subscription/usage, order history, support and knowledge base, status, account settings, privacy/terms/refund policy. Native UI first. Mobile accessibility. Mock data only.

## Phase 4 — identity and billing
User/admin roles, MFA for admin, authorization isolation, two monthly prepaid capped plans (prices TBD after costing), activation/renew/expiry/quota reset/refund lifecycle. Accurate transactional ledger and entitlement tests. Avoid long prepaid terms and unlimited quotas.

## Phase 5 — checkout sandbox
One merchant-approved payment integration, signed idempotent webhooks, amount/currency validation, retry/reconciliation, refunds, automatic fulfillment. No production payments until legal and merchant approval.

## Phase 6 — staging and free-tier validation
Try eligible free control-plane compute and subdomain only after terms check; verify persistent storage, TLS, transactional sender, resource limits, architecture compatibility, export and restore. Keep test data synthetic. Record actual spend and trial expiration dates. If no free option works, pause or explicitly approve a small recurring budget; do not silently enable paid usage.

## Phase 7 — authorized network integration
Only after jurisdiction/hosting/merchant gates: evaluate legitimate service capacity, accurate metering, permission lifecycle, revocation, provider AUP, security isolation, abuse response and actual incremental cost. No claim of free network traffic or approved production service until verified.

## Phase 8 — reliability and cost observability
Free quota inventory, daily backup and restore drill, health alerts, invoice reconciliation, fixed and variable cost reporting. Track actual resource usage and cost per customer, not sold quota. Alert at 70% and 90% of hard quota; stop accepting new orders if capacity or continuity cannot be guaranteed. No automatic paid upgrades without approval. Establish a documented migration/export path.

## Phase 9 — automated tests
Testing pyramid: unit for billing/quota/order/expiry; integration for database concurrency, signed payment webhooks, retries/refunds, auth/RBAC, backups; E2E for signup->sandbox checkout->entitlement->renew/cancel, mobile and error flows. Scan secrets, licenses, dependencies; run migration and recovery smoke tests. CI blocks critical failures. Prioritize coverage by risk over arbitrary counts.

## Phase 10 — closed beta
5–10 authorized testers, verify costs, available capacity, outage recovery, ledger consistency, UX, support workload and security. No high severity unresolved issues. Confirm free allowances survive realistic usage without policy violations; document fallback cost and refund reserve.

## Phase 11 — commercial release
Release only with all legal/merchant/provider approvals, sufficient capacity, verified payment reconciliation, privacy/terms/refunds, admin MFA, backups, recovery, budget and cost limits, passing tests. No reliance on expiring free credits for ongoing customer service. If zero-fixed-cost target fails, choose explicit paid budget or defer launch.

## Phase 12 — tiny-scale operations
1–20 users initially; monthly review of revenue, actual service cost, support, renewal and quota. No expansion until reliable fulfillment and positive contribution margin. Scale only measured bottlenecks.

## Budget / acceptance
Development: NZ$0 incremental target. Staging: NZ$0 while verified quotas permit. Commercial control plane: NZ$0 conditional on approvals/availability, otherwise paid fallback explicitly authorized. Domain/email may require purchase if free options fail. Network capacity, transaction fees, taxes and legal obligations excluded from zero-fixed-cost target. No production commitments until these are costed. Maintain source dates and review terms before launch.

Current state: discovery and roadmap only. No accounts created, trial redeemed, free domain requested, code imported, runtime tested, or production resource provisioned. Actual commercial feasibility and availability remain unverified.

# Production readiness audit — release contract (v2, 2026-12-03)

This appendix is normative and supersedes any weaker acceptance language above. It is a plan, not evidence of a successful build, deployment, legal clearance, or tested production system. Goal: after implementation and evidence-based signoff, release is a deliberate action without unplanned feature work. Initial capacity 1–20 users, no paid software licenses, conditional zero fixed control-plane costs. A funded continuity/refund fallback is mandatory before taking money. No production launch for any market without documented authorization.

## A. Audit findings and decisions

| Gap | Required correction | Acceptance evidence |
|---|---|---|
| Upstream functionality assumed | inventory Xboard features against MVP; use native UI, patch only verified gaps | reuse matrix, pinned commit/image, license notices, test results |
| Free-tier availability assumed | inventory actual terms, eligible region, quotas, expiry, billing alerts, recovery and permitted use | actual allocation and billing evidence, exit plan; no automatic paid upgrades |
| Single VM is single point of failure | external independent health check; encrypted off-host backups; recovery drill | alarm delivery with host down; timed restore |
| SQLite correctness | verify bundled SQLite patch version, supported concurrency and migrations; use online backup API or stopped consistent snapshot, not live raw file copy | load, integrity, restore and migration tests; switch to MariaDB only if necessary |
| Billing edge cases | transactional order ledger, idempotent event processing, reconciliation/refund state machine | sandbox duplicate/out-of-order/timeout/chargeback scenarios |
| Security | threat model, admin MFA, least privilege, session and secret rotation, dependency/asset audit | automated scans and manual review, zero unresolved critical/high risk |
| Deployment | immutable versioned artifacts, smoke tests, explicit approval, rollback compatibility | successful staging deploy and rollback |
| Production incident handling | named owner, out-of-band contact, severity, escalation, restore and communication runbook | tabletop and actual recovery drills |
| Monorepo isolation | independent workflow and build context; no public Pages artifact; no shared deployment secrets | trigger matrix with real Actions run evidence |
| Closure | consumer refunds, data export/deletion, final reconciliation, credentials revoked | shutdown checklist rehearsal |

## B. Monorepo CI contract and audit

Actual master files inspected: .github/workflows/pages.yml (blob 1f5ec391625a66cb4542c7e4802a85340ff0292d), insider-ci.yml (c5a76d8e0a3bea5881850823f6ad7cc8813f4e1b), insider-daily.yml (c73fd897c162ad830601d6f8591d4e1d73656da6). Pages push/PR paths include wealth-calculator, portfolio, pages.yml, pages_plan.py, excluding specified README/AGENTS files. Pages independently schedules tax refresh and supports manual dispatch; published artifact top-level allowlist is index.html, wealth-calculator, portfolio. Insider CI includes only tools/insider-cronjob/** and its own workflow; Insider daily only schedules/manual dispatch. No vpn-ci.yml or airport-saas-ci.yml found at checked paths. Search results may not enumerate every workflow; before implementation enumerate .github/workflows from a fresh checkout and inspect repo rulesets, required checks and plan/permissions. Do not change existing workflow files solely to add VPN. This audit is static, not actual trigger execution.

Future proposed .github/workflows/vpn-ci.yml trigger skeleton (documentation only):
```yaml
name: VPN CI
on:
  push:
    branches: [master]
    paths:
      - 'tools/airport-saas/**'
      - '.github/workflows/vpn-ci.yml'
  pull_request:
    paths:
      - 'tools/airport-saas/**'
      - '.github/workflows/vpn-ci.yml'
permissions:
  contents: read
```
No repository-wide wildcard, workflow_run, pull_request_target, shared Pages release or scheduled build trigger. Manual dispatch only if expressly needed and documented as exception. PR CI checks only synthetic data, never production secrets or writes. Use distinct job names, project-specific cache keys and dependency locks, sparse checkout/build context restricted to project, persist-credentials false, pinned action SHAs, job timeout and project-specific concurrency (PR number or ref, cancel obsolete CI). Sparse checkout is not an authorization boundary; repo token can still read private repo, so never grant third-party contractors repo access or expose unrelated files. No broad PAT, no production deployment from untrusted PR. Keep production secrets outside repo on approved runtime; private GitHub Free environment protection/secrets may be unavailable, verify entitlement and use a deliberate local/operator release gate rather than assume paid features. CI should build/test immutable artifacts only; production deployment is separately explicitly approved and serialized, not every master push. Deployment package must allowlist only VPN files, never .git/history-data/other tools or .env; use restrictive build context and verify contents before release. Separate staging and production data, credentials, callback endpoints and storage.

| Changed paths (push to master or PR) | VPN CI | Pages CI | Insider CI |
|---|---|---|---|
| tools/airport-saas/** only | yes | no | no |
| tools/wealth-calculator/site/** only | no | yes | no |
| tools/portfolio/site/** only | no | yes | no |
| tools/insider-cronjob/** only | no | no | yes |
| .github/workflows/vpn-ci.yml only | yes | no | no |
| .github/workflows/pages.yml only | no | yes | no |
| .github/workflows/insider-ci.yml only | no | no | yes |
| VPN and wealth-calculator | yes | yes | no |
| root README only | no | no | no |
| weekly Pages schedule or insider schedule | no | own scheduled workflow only | own scheduled workflow only |

Verification: before acceptance use real test PRs or controlled branch commits (no production deploy) with representative single-project, mixed, workflow-only, unrelated and rename/delete changes; capture run IDs, commit SHA, event, path list, job conclusions and absence of unrelated event-triggered runs. Scheduled runs are independent, not evidence of cross-trigger. Check both push and PR cases without modifying actual unrelated products unnecessarily. GitHub path filtering has diff-size/time limits (see current docs), so enforce small project-focused PRs; if large/mixed diff or comparison failure, manually verify the affected project before merge. Required checks skipped by path filters may remain pending: do not make a path-filtered VPN check globally required on unrelated PRs; if mandatory branch protection needs it, use a tiny always-run aggregate routing check with explicit skipped-success for irrelevant projects (document that this check is not VPN CI). Test ruleset behavior; do not weaken existing protections. Verify no accidental Pages publication with artifact inspection. CI free minutes are repository/account shared: monitor usage, retain artifacts minimally, no silent paid overage.
Sources: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax ; https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow ; https://docs.github.com/en/actions/reference/security/secure-use ; https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments .

## C. Production release gates (all mandatory)
- G0 legal/commercial: target-market operating permission, provider acceptable-use approval, actual merchant acceptance, privacy/consumer requirements, tax and employer conflict review documented. If absent, local/sandbox only.
- G1 supply chain: pinned upstream and dependency lockfiles, reproducible build, license/NOTICE, dependency and secret scans, patch and upgrade plan, no unresolved high/critical vulnerabilities. Review assets and third-party plugins.
- G2 core functionality: registration, login, email verification, password recovery, authorized service entitlement, two capped monthly plans, orders, renewal, expiry, cancellation/refund, support/contact and account deletion. All P0 scenarios pass with synthetic and permitted test users.
- G3 billing: provider sandbox and approved limited live test after G0; verify currency/amount/server-side entitlement, event uniqueness, replay, duplicates, timeout, out-of-order, partial/full refund, dispute, cancellation, ledger reconciliation. No manual database edits to fix payments. Document how to handle an accepted payment with incomplete fulfillment; notify/refund per policy.
- G4 data/security: admin MFA, authorization checks, secure cookies/CSRF, rate limits, validated input, no personal data/payment tokens in logs, database and backup encryption/access controls, secret rotation and deletion policy. External penetration/security review commensurate with risk; if not possible, do not claim completed.
- G5 operability: independent monitoring, alert receipt, maintenance mode and stop-sales switch, external status/contact channel, backup integrity and clean-host restore, staged release and rollback, confirmed capacity and abuse/contact response.
- G6 economics: free tiers verified for actual intended use, expiration and invoice/quota controls, unit economics and reserve for outstanding customer obligations. No production dependency on trial credits; if free infrastructure unreliable, approve budget or defer.
- G7 release evidence: CI path matrix, staging smoke tests, test reports, version/digest, restore/rollback timestamps, operator signoff and release checklist. No green-by-skipping tests. All acceptance evidence recorded in docs/release-evidence.md when implemented. Any failed gate blocks launch.
- G8 customer beta: 5–10 authorized test users; at least 7 days observed stable core flows, zero unexplained payment/entitlement discrepancies, no unresolved high risk findings; evaluate service quality and actual cost. Beta duration and target are planning assumptions, not SLA.

## D. Production runbook — generic commercial service operations

Proposed internal targets for tiny MVP: P0/security or payment integrity incident acknowledgement within 1 hour during supported hours, immediately stop sales if fulfillment/integrity uncertain; full control-plane RTO <= 4 hours after operator response, RPO <= 24 hours for general application data, payment ledger reconciliation with provider before sales resume. These are internal targets, not guaranteed 24/7 customer SLA. If solo operator cannot meet targets, advertise accurate support hours, revise targets or defer launch. No reliance on monitor hosted on same failed machine. Define primary owner and backup contact before release.

| Incident | Detect | Contain and restore | Resume condition |
|---|---|---|---|
| Website/API down | external HTTPS check, 5xx alarm | stop checkout; inspect provider status, recent release, resource health and logs; revert last known-good app version if compatible; restore from verified backup if host lost | external check, login/order/entitlement smoke tests pass |
| Bad deploy/migration | readiness failure, error spike | halt deploy; preserve evidence and DB; roll back application only if schema compatible, otherwise restore or forward-fix using tested migration; reconcile post-backup transactions | compatibility and reconciliation verified |
| SQLite locked/corrupt | errors, integrity test | halt writes/checkout; preserve snapshot/logs; restore consistent verified backup to clean staging, inspect and reconcile before replacing production; no destructive live repair | integrity check, ledger and smoke tests pass |
| Payment webhook missing/duplicated | pending order age, reconciliation mismatch | pause affected sales if systemic; query approved payment provider, reconcile IDs/amount/currency; replay through idempotent supported handler; refund if cannot fulfill | no unexplained payments or duplicate entitlement |
| Refund/dispute | provider event | freeze affected order as policy requires, track case and ledger, use provider refund interface, inform customer | confirmed provider and app records match |
| Queue/email down | job age, sender failures | pause affected flow, retry bounded/idempotent jobs; offer verified support path; do not log recovery tokens | backlog processed, email receipt verified |
| Disk/storage exhaustion | capacity warning, failed backup | stop writes/sales before data integrity risk; preserve backups; remove only verified disposable logs/caches under retention policy or approve capacity | free space and backup restored |
| Free VM/domain/plan reclaimed or unavailable | external alarm, provider notice | stop checkout, notify via independent support/status, recover verified backups to permitted replacement only with approved budget, revalidate DNS/TLS and merchant endpoints; refund if continuity cannot be restored | full smoke, data and merchant reconciliation, owner approval |
| Cost/quota spike | thresholds 70/90%, invoice variance | disable new sales, investigate usage and provider bills; do not abruptly remove already paid entitlement except safety/contract need; approve any spend explicitly | cost and capacity within funded limits |
| Suspected account takeover/data breach | anomalous access, user report | isolate affected components, revoke exposed credentials/sessions, restrict writes, preserve minimal evidence, assess scope, notify provider/regulator/users as legally required; restore known-good state | incident owner/security signoff, credential rotation and verification |
| Provider policy/authorization change | official notice | stop new sales and affected service as legally required, contact provider/legal counsel, honor refunds and retention obligations; do not circumvent provider restrictions | documented authorization and approval before restart |
| CI failure | failed checks | block release; inspect failing logs, reproduce locally, fix and rerun; do not skip critical checks or deploy unverified artifact | required tests pass |
| Operator unavailable | missed response, alert escalation | documented customer contact and stop-sales/continuity arrangements; no new liabilities without support capacity | operator or approved backup available |

Incident procedure: record start time, severity, affected functions, commit/version and sanitized symptoms; prioritize customer safety/data and payment integrity; stop accepting money when unable to deliver; communicate factual status and next update window; preserve evidence; restore with tested procedure; reconcile; publish internal postmortem and regression test; record corrective owner and due date. Never publish sensitive credentials or personal data in incident reports. Serious privacy breach notification requirements depend on jurisdiction; verify legal deadlines. Do not promise service availability beyond measured capability.

## E. Backup, release and recovery contracts

- Persistent DB and required configuration/keys must be included in encrypted backup inventory; recovery keys stored separately with tested owner access. No backup of full monorepo or unnecessary user traffic contents.
- SQLite: use official backup API / supported consistent snapshot; verify integrity and checksum; test WAL mode and actual library patch level before use (official documentation notes a rare WAL corruption bug fixed in 2026). Keep at least 7 daily and 4 weekly encrypted copies if quotas allow, with one copy outside host/account failure domain; adjust retention to lawful minimization. Do not count same-host snapshots as disaster recovery. Failed backup alerts immediately; latest verified recovery point older than 24h blocks new sales until addressed.
- Monthly and pre-release recovery drill: restore clean staging without production credentials; verify integrity, migrations, account/order totals, simulated entitlement state, payment-provider reconciliation procedure, support route, backup age, measured RTO/RPO. Record evidence. For live recovery reconcile payment events since snapshot before enabling checkout; never silently overwrite post-backup payment obligations.
- Release: immutable build digest + git SHA + dependency locks, staging migration dry run, pre-release backup, compatible schema plan, operator approval, release lock, maintenance/stop-sales if needed, health and synthetic smoke tests, gradual reopening only after reconciliation. Retain last known-good artifact. No destructive irreversible migration without tested recovery. Rollback is not necessarily a database restore; preserve later transactions and prefer tested forward fix when rollback incompatible.
- Store deploy/recovery instructions with no real secrets. Record current version and prior version, database schema, approved provider account and contacts in private operator inventory; do not commit live tokens or customer details.
Sources: https://www.sqlite.org/backup.html ; https://www.sqlite.org/wal.html .

## F. Test and operational acceptance details
Unit: money integer minor units, currency mismatch, price changes, plan expiry UTC/timezone boundaries, quota reset, duplicate IDs, cancellation, refund/proration policy, authorization.
Integration: signed/invalid webhooks, replay, concurrent payments, retry after crash, event reorder, transaction rollback, database locking, restore/migration, queue failure, role isolation, failed email and provider API timeouts.
E2E: mobile/desktop registration, verification and recovery, checkout sandbox success/fail/cancel, order history, renewal/expiration, user settings, admin MFA, support, stop-sales and degraded-mode UX. Security tests for IDOR, CSRF, XSS, injection, rate limits, session invalidation, secrets scanning. Use synthetic fixtures; no production PII. Performance/load target derived from measured tiny user concurrency, not arbitrary enterprise scale.
Monitoring: external availability, API error rate and latency, queue age, disk/CPU/RAM, certificate expiry, backup age, payment mismatch, capacity/usage and actual costs. Test alarm delivery when primary host unavailable. Logs redact secrets/PII; documented retention and access. Status and support must remain available even if primary host fails.
Operational checklist: daily automated backup/alerts/reconciliation; weekly review of failed payments, quota, cost, support and security notices; monthly patch review, restore drill, renewal/refund reserve and free-tier terms. Manual fallback where automation fails. No background promise in this document; implement and verify when development begins.
Shutdown: stop new sales, notify customers, honor refunds and remaining obligations, export permitted customer data, revoke credentials, delete data per retention law, reconcile taxes/payments, cancel resources and archive non-sensitive audit evidence.

## G. Final definition of done
All G0–G8 gates pass with dated evidence and owner signoff, operational runbook and contacts are tested, verified backups and funded fallback exist, no critical/high unresolved issues, scoped CI demonstrated with actual run IDs, all customer-facing terms reflect actual capacity and support. If any gate cannot pass at zero cost, explicitly approve an alternative budget or defer. Completion of this roadmap alone does not make the service launch-ready.

Planning state: revised roadmap only; no code, CI workflow, provider accounts, deployments or paid resources created. Existing workflow files not modified. Repo-wide enumeration, ruleset settings, actual path-trigger tests, upstream audit, real costs, legal clearance and production recovery drills remain implementation/verification tasks.
