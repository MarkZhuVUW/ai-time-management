# Airport SaaS — discovery and feasibility

Status: research only, 2026-12-03 (Pacific/Auckland). Working name airport-saas; no production network, payment account, application code or deployment has been created. Project scope: lawful commercial VPN / secure network access, subject to provider terms and jurisdictional legal review.

## Market evidence
Source: https://github.com/KaWaIDeSuNe/xingjiabijichang (third-party review, not independently verified live checkout).
| Competitor | CNY/month | GB/month |
|---|---:|---:|
| 飞兔云 | 9.9 | 118 |
| 紅葉 | 10 | 158 |
| 青云梯 | 25 | 150 |
| 龙猫云 | 15 | 100 |
| EF Network | 6.9 | 100 |
| KTM Cloud | 14 | 2048 |
| WY Cloud | 18 | 100 |
| TNTCloud | 20 | 110 |

Market patterns: monthly/annual prepaid plans, fixed-volume packs, quota renewal, coupons, free trials, support tickets, status pages, referral rewards. Exact terms and pricing require direct verification. Do not assume quoted traffic allowance is actual consumption.

## Upstream evaluation
- https://github.com/cedar2025/Xboard — MIT, Laravel/Octane, React admin, Vue 3 user frontend, Docker. First backend candidate; upstream describes light maintenance. Audit releases, dependencies, security and compatibility before selecting.
- https://github.com/Anankke/SSPanel-UIM — MIT, PHP, Bootstrap/Tabler; alternative for billing and admin.
- https://github.com/v2board/v2board — MIT, older stack.
- https://github.com/Nice-Derrick/DK_Theme — MIT, React/Vite/TypeScript, mock mode; first UI prototype candidate. Demo https://dk-theme.vercel.app/ was not reachable during web research.
- https://github.com/aklibk86-dev/stellar — Vue 3/TypeScript/ECharts, comprehensive dashboard/plan/order/help/support features; license not confirmed, design reference only.
- https://github.com/EZTHEME/EZ_THEME — alternative visual reference, license not verified.

Verify pinned upstream commits, dependency licenses, security advisories, API compatibility, build/test outcomes, and third-party asset rights before importing anything. MIT requires preserving notices. No template has been imported or executed.

## Product backlog
P0: public landing/pricing, registration/login/email verification/password reset, user dashboard, usage history and quota, plan catalog, purchase/renew/cancel/expire, test-mode checkout, verified idempotent payment webhooks, order history, refund handling, administrative RBAC, account and service entitlement management.
P1: ticketing, knowledge base, service status, notifications, coupon rules, financial reporting (MRR, ARR, churn, refunds, cost and gross margin), operations dashboard.
P2: referrals, multilingual UX, optional branded client. 
Production gates (irrespective of priority): admin MFA, rate limiting, tenant isolation, secret management, backup/restore, signed webhooks, incident response, privacy/retention policy, abuse handling, legal/provider approval.

## Proposed UI
Public: home, pricing, status, FAQ, terms/privacy, contact.
User: overview, plans, subscription, usage, status, guides, orders, support, settings.
Admin: revenue, users, plans, payments/refunds, service inventory/status, support, audit/abuse events. Mobile-responsive, dark/light, accessible charts.

## Project boundaries
Proposed future paths: frontend/, control-plane/, tests/, infra/, docs/. Maintain independent build/CI and deployment, preserve existing tools. Do not add to shared GitHub Pages publication allowlist; commercial hosting requires separate environment. No secrets or personal data in code, logs, or published assets. Existing monorepo is private; never share repository access with customers or outside contractors.

## Testing pyramid
Unit: plan expiry, quota reset, pricing/rounding, refund and entitlement state transitions.
Integration: auth/RBAC, payment test-mode signatures and duplicates, transaction races, quota accounting, persistence, backup and restore.
E2E: register -> checkout sandbox -> entitlement -> renew/cancel; mobile layout; denied access; admin flows; network failures.
Add dependency/license and secrets scanning. No live customer data in tests.

## Business viability
Unit economics: gross contribution = subscription receipts less payment/refund costs, actual measured bandwidth and infrastructure, support and taxes as applicable. Avoid promising high quotas or unlimited service before provider cost and capacity tests. Billing sandbox only until approval. Pricing and service-region decisions are not final.

## Compliance gates
- China MIIT 2017 notice and official Q&A restrict unapproved cross-border telecommunications operations: https://www.cac.gov.cn/2017-01/23/c_1120366809.htm and https://www.cac.gov.cn/2017-01/26/c_1120381529.htm?eqid=ea34cb14000b0e5900000002646db959
- NZ Privacy Act: https://www.privacy.org.nz/privacy-principles/12/
- NZ telecommunications obligations require jurisdiction-specific advice: https://www.legislation.govt.nz/act/public/2013/0091/latest/DLM5177923.html
- Payment acceptance is conditional, not assumed: https://stripe.com/legal/restricted-businesses and https://stripe.com/nz/legal/ssa
- GitHub Pages usage restrictions: https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits

## Next discovery milestone
Evaluate UI candidates locally with synthetic data, confirm licenses, compare backend APIs and test coverage, and document a go/no-go decision before production procurement. Current limitations: competitor account/checkout and theme demo not independently inspected, no runtime benchmark, no security audit, no legal opinion or payment-provider acceptance.
