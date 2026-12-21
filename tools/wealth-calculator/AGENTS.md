# Wealth calculator engineering rules

Every feature and bug fix must include meaningful automated regression coverage in the same change.
- Calculation or tax changes: unit tests for formula, boundary cases, invariants, and all affected routes.
- UI changes: Playwright tests exercise actual user controls, not just calling functions or directly loading URLs. Assert computed values and visible results, persistence, and relevant error states.
- Navigation/offline changes: exercise actual links across all tabs, browser back/forward, refresh, reopened pages, offline/online transition, and preserved local data.
- Test desktop Chromium and mobile WebKit (iPhone viewport). Do not disable, skip, or weaken failing tests to ship. Add targeted regressions before declaring a bug fixed.
- All tests run in GitHub Actions against staged release assets before private Oracle deploy; PRs also run CI. Deployment is successful only after the deploy job succeeds. Report any failing/pending checks.
- Never commit real personal financial settings, secrets, or production user data in test fixtures.

WebKit's Playwright offline flag has a documented navigation defect (#42775). For meaningful cross-engine offline coverage, physically shut down the test origin and assert navigation/results with no server available; also use context.setOffline(true) in Chromium. Do not mock successful network responses. Keep the limitation explicit; real iOS device verification is separate.

Follow the testing pyramid in TESTING.md. New calculation functions receive focused unit cases and real-engine integration cases; keep browser tests limited to user journeys. Do not duplicate full numerical matrices in Playwright. Add new test files explicitly to the relevant Wealth CI step, and update the feature/workflow coverage matrix when behavior changes.
