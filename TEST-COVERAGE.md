# Monorepo test coverage and feature acceptance
Baseline review: 2026-12-22 (NZ). Target: 100% line/statement, branch and function coverage of testable first-party code **and** complete meaningful workflow acceptance. Do not count generated/vendor code as first-party logic, or present covered lines as proof of correct outcomes. Missing metrics are **unmeasured**, not zero or 100%. Keep test fixtures fictional and never include credentials, personal transactions or private service details.

The inventory is from the current master source tree (baseline 8a7ad00). Test files indicate intended coverage; only newly executed suites below are measured in this review. Existing CI gates remain in force and must not be lowered.

| Project / area | Feature families | Unit / component / contract | Integration / E2E acceptance | Next coverage gaps |
|---|---|---|---|---|
| Wealth calculator | NZ/AU tax, wages, housing, pension, investment, retirement, FX/CPI, cash allocation, settings, charts, releases, actual expense reports | Model, tax, parameters, sensitivity, expense aggregation, Akahu pagination/transfer contracts | Independent fictional scenarios, browser workflows Chromium + WebKit, offline physical origin shutdown, real HTTP expense proxy | Browser-only modules instrumented coverage; missing chart and tax branches; live Akahu deployment is separate from synthetic tests |
| Ferry dashboard | GTFS, timetable, holiday overrides, next departures, realtime predictions, offline and updates | model/GTFS/holiday/realtime/refresh tests | staging/install contracts, browser and live feed journeys | Measure source coverage including service worker, network failures, clock boundaries and real mobile |
| RadTrader | broker auth, dashboard, portfolio metrics, Flex, positions, quotes, strategies, accounting, cap, stop/recovery, tenants, API, security and deployment | JS model/reconciliation/ranking/strategy tests; Python broker/risk/engine/history/tenant/component tests | browser, mock IBKR component, isolated real Paper login/strategy workflows, private access / deployment checks | Collect exact JS/Python metrics and verify every workflow; distinguish Paper controls vs simulated order fills; no real securities orders |
| VPN | account/API, onboarding, product lifecycle, gateway, access/security, metering, billing, backup/restore, reliability, deployment | control/account/product/security/billing/registry tests | server and browser acceptance, real external gateway/restore tests | Measure current branch-inclusive control; actual native device and unavailable deployment scenarios remain separate |
| Airport SaaS | roadmap/feasibility and architecture | No independent executable implementation in this directory at baseline; related VPN tests classified above | Roadmap is documentation, not evidence of live deployment | Track future executable features independently |
| Insider cronjob | feed ingest, holdings-change rendering, formatting, monitoring and scheduled release | Java formatter and dependency compatibility tests | Scheduled integration/Discord delivery | Measure JaCoCo coverage, add isolated fixture end-to-end and failure/duplicate handling before any real send |
| Portfolio | static profile/site, navigation, resume build, deployment | static checks and staged asset verification | Chromium/WebKit browser | Instrument interactions, error cases and accessibility, no private content in fixtures |
| Oracle free-resource guards | billing/limits, inventory, provisioning guards | Python guard tests | existing infrastructure/authorization verification | Failure injection, idempotence, limits and actual safety verification without provisioning paid services |
| Root audit/report and shared CI | report, compact/history/routines/opportunities/economics/archive, release routing, publication privacy, owner access and cost guards | Python audit tests, release-routing self-tests, publication audit tests, security guard tests | verified workflow/artifact and selected deploy checks | Add full source coverage metrics for audit and shared CI; fail-closed incomplete/invalid inputs |

## Current measured slice
- Wealth production modules that were **loaded by the Node unit/integration run**: **83.84% lines, 88.93% branches, 83.52% functions**; 179 tests passed. This is not whole-project coverage: the browser entry points/FX/theme/expense UI are not instrumented by Node. `expense-model.mjs`: 95.00/82.22/91.67; `model.mjs`: 100/94.39/100; `tax.mjs`: 100/87.04/100.
- Wealth Akahu service and private deployment component tests: 8 passed (including real loopback HTTP no-store / same-origin enforcement, transfer/refund/deduplication, pagination, route validation). Private live acceptance is not established by these tests.
- RadTrader owner-only HTTPS guard changes: focused existing and regression tests run; complete production metrics to be collected via its CI, whose existing Python gate is 90% total (95% selected core modules). Other projects' precise current metrics are unmeasured in this review; no percentages inferred from test counts.
- Next: extend test coverage metrics to each project's first-party executable files; collect independently verifiable E2E evidence. Use the least expensive test level that proves the behavior; preserve existing integration and browser contracts.

Reproduce Wealth metrics from repository root after staging:
```sh
node --experimental-test-coverage --test-coverage-include='tools/wealth-calculator/site/*.mjs' --test tools/wealth-calculator/{calculator,expense-model,sensitivity.unit,financial.integration,p2.integration,sensitivity.integration,offline}.test.mjs
python3 -m unittest discover -s tools/wealth-calculator/akahu-service -p 'test_*.py'
```

## 2026-12-23 review

Source baseline: master cba9215; this review adds the Ferry worker/departure regressions and Insider parser-to-notification integration plus the patched HTTP client. Metrics below are from local runs against this review's test changes unless explicitly linked to the previous verified CI. They are **not** whole-repository coverage and do not imply all workflows are accepted.

| Project | Evidence and measurements | Remaining work |
|---|---|---|
| RadTrader | 91 JS tests, 100.00% lines / 95.95% branches / 98.35% functions of loaded model and gateway input modules. CI 51142661130: 384 Python tests; 91% combined branch-inclusive coverage, selected core 100%; 100 deploy tests, Chromium/WebKit browser suites, Oracle and protected HTTPS acceptance passed. | UI instrumentation is not included in JS figures; actual isolated Paper workflow and remaining branches still separate. |
| Wealth calculator | 189 model/integration/offline tests, loaded modules 84.54% lines / 89.10% branches / 84.12% functions; expense model 98.61 / 88.67 / 96.88. 42 Akahu service tests passed locally. | Chart interaction 12.21% line in Node; instrument browser interactions, chart/accessibility and tax edge cases. Live account acceptance remains separate. |
| Ferry | Added worker message boundary (cached throttle and malformed payload fail closed), exact departure-second cutoff and route tie ordering. 37 to 39 tests; loaded modules 97.80 / 87.33 / 93.33 to **99.63 / 88.24 / 98.67** (lines/branches/functions). Worker line/function 100%; model line/function 100%. | Realtime branches and uninstrumented app/PWA/service worker; Windows Python stage/release checks cannot be treated as passed, since POSIX geteuid/bash path behavior differs. Linux CI required. |
| Insider cronjob | HttpClient 5.6.3 → 5.6.4 (CVE-2026-71290 async hostname-verification fix; current implementation uses classic client). Build, formatter, HTTP gzip/XML/JSON, actual fictional Form 4 parser → aggregation → notification tests all passed. JaCoCo all four first-party classes: 349/639 lines (54.62%); 211/542 branches (38.93%); 34/64 methods (53.13%); 1,922/3,640 bytecode instructions (52.80%, not statements). CI now executes both test mains with JaCoCo and reports CSV coverage. | Next cover external feed lookup, malformed/out-of-range records, duplicate filings, retries/non-2xx and controlled delivery without sending real Discord messages. |
| VPN | Local 105 tests attempted; 16 errors, including strict POSIX owner-only permission checks incompatible with Windows, and missing OCI SDK. Partial 82% combined coverage is not an accepted baseline. | Run equivalent Linux suites and real isolated gateway/browser tests; preserve POSIX security guards. |
| Portfolio | Staged six allowed assets; two-page PDF, static checks, actual Chromium at 1440/768/390/320 pixels, theme persistence, PDF/navigation/no-JS all passed using checked-in public template. | WebKit not installed locally; published protected content and browser source coverage not measured. |
| Oracle free-resource guards | Local run blocked by absent OCI SDK; isolated dependency installation did not finish and was stopped. No coverage claimed. | Recheck guard coverage, never provision resources to test. |
| Airport SaaS | No separate executable implementation. | No coverage percentage applicable until executable scope exists. |
| Shared audit/privacy | Current verified Linux CI 51142661130: root 68 Python tests and publication privacy gate passed. Local Windows run incomplete (missing plotting dependencies and strict POSIX permissions; Node publication symlink fixture EPERM); partial metrics are not an accepted baseline. | Repeat full Linux coverage with dependencies, then focus report/routines/opportunities and fail-closed archive/privacy checks. |

Ferry and Java reproduction:
```sh
node --experimental-test-coverage --test-coverage-include='tools/ferry-dashboard/site/*.mjs' --test tools/ferry-dashboard/*.test.mjs
# Java: use the Measure formatter and offline Form 4 workflow step in .github/workflows/insider-ci.yml.
```
The Java and Ferry fixtures use artificial inputs and perform no real orders, purchases or notification delivery.

Acceptance for review commit a46b0ef: Insider CI 51148154812 passed (same JaCoCo counts as local); Ferry CI 51148154647 passed all 39 Node tests, Linux stage/release guards and Chromium/mobile WebKit journeys including live feed; frontend deployment correctly skipped for test-only changes. Publication privacy CI 51148154693 passed. Dependabot verified CVE-2026-71290 alert fixed by the dependency upgrade.

## 2026-12-24 review

Source baseline: master `48f2eb3` (clean committed tree, no open pull requests at review time). The local Linux verification includes this review's guard and report test changes. Coverage below refers only to the identified first-party modules; Python Coverage.py branch-inclusive scores are weighted line/branch scores, not function coverage. Python function coverage and uninstrumented browser/deploy code are still unmeasured.

| Project | Measured evidence | Next gap / verification boundary |
|---|---|---|
| Oracle free-resource guards | 9 → 20 synthetic SDK/CLI tests passed. Lines **110/318 (34.59%) → 237/330 (71.82%)**; branches **34/126 (26.98%) → 93/140 (66.43%)**; combined **32.43% → 70.21%**. Reproduced and corrected three false-positive inventory states: unowned same-name bucket, existing subnet with unsafe/unverified settings, and non-software/unverified vault key. Empty inventory traverses all service families and both fixture compartments; paid/public shapes, region, terminal failure, access rejection, output status and no-mutation behavior tested. Added always-run credential-free guard CI for changes and PRs, required before manual inventory. | Apply-only creation response/retry/waiter and remaining error branches; no live OCI call, credential access, resource creation, or real network setting change in this review. |
| Shared audit/report | 68 → **70** tests, actual synthetic event/routine input → CSV/JSON/PNG/XLSX/Markdown report integration. Independently reconciled setup cost and all three baseline states in exported artifacts; no prospective frequency or aggregate savings invented. Lines **826/1102 (74.95%) → 978/1102 (88.75%)**; branches **312/442 (70.59%) → 353/442 (79.86%)**; combined **73.70% → 86.20%**. Opportunities combined 39% → 95%, routines 42% → 94%. Publication audit 7 local tests passed. | Invalid/empty source handling, CLI paths, archive races, remaining branches and shared CI scripts; retain private-data isolation. |
| VPN | Linux with pinned OCI SDK: **114/114** tests passed. Control Python statements **1433/1561 (91.80%)**, branches **464/634 (73.19%)**, combined **86.42%**. Prior Windows-only failures did not recur. | HTTP server startup/failure branches, kernel/browser/gateway integration and native device; control metrics do not include deploy scripts/JS or verify actual host. |
| Ferry | 39 tests passed; loaded modules **99.63/88.24/98.67%** (line/branch/function), stable. | Remaining realtime/GTFS branches and whole browser/service-worker coverage. Last linked live feed Chromium/WebKit run 51148154647. |
| Wealth calculator | Pinned terser/zopfli staging succeeded; 190 Node model/integration/offline tests passed; loaded modules **84.43/89.21/84.04%** (line/branch/function), Akahu service **43** Python tests passed. | Browser/chart branch coverage still incomplete; no real private transactions accessed. |
| RadTrader | Latest chart identity regression: 97 model/input JS tests, **99.86/95.19/98.53%**; local Chromium authenticated synthetic workflow both themes and browser regression passed. Exact baseline CI 51405084926 including Chromium/WebKit and Oracle read-only production acceptance, isolated real Paper run 51405084909, privacy 51405084854 succeeded. Prior real Paper financing preview passed; external-hours credit fields remain explicitly unverified and earlier isolated sale was not submitted. | Browser JS coverage, additional broker-reported real Paper scenarios; no real securities order by test automation. |
| Portfolio | Six approved public template assets incl. two-page PDF staged; static and Chromium 1440/768/390/320 plus theme persistence, navigation, no-JS passed. | WebKit/actual published protected content and UI coverage not remeasured locally. |
| Insider cronjob | Last verified CI 51148154812 JaCoCo baseline retained: 349/639 lines (54.62%), 211/542 branches (38.93%), 34/64 methods (53.13%), 1,922/3,640 instruction coverage. | Maven unavailable locally today; no invented new metrics. Next focus malformed/duplicate feed and isolated notification contract. |
| Airport SaaS | No independent executable implementation. | No numerical percentage applicable. |

Reproduce the new coverage checks using isolated dependencies (no production credentials or service calls):
```sh
python -m pip install 'oci==2.193.0' 'coverage==7.10.7' -r requirements-report.txt
python -m coverage run --branch --source=tools/oracle-free-resources -m unittest discover -s tools/oracle-free-resources/tests -v
python -m coverage report --omit='*/tests/*'
python -m coverage run --branch --source=audit -m unittest discover -s tests -v
python -m coverage report
PYTHONPATH=tools/vpn python -m coverage run --branch --source=control -m unittest discover -s tools/vpn/tests -v
python -m coverage report
```

Daily review remains incomplete against the 100% target. Continue with uncovered branch/contract scenarios, not duplicated arithmetic or synthetic success claims for external services.

## 2026-12-25 review

Source baseline: master `9fe5d8a` (no open pull requests at review time). Local Linux, pinned OCI/coverage and Wealth build dependencies. The Ferry figures include this review's regressions; the other figures are either measured today or explicitly dated CI evidence.

| Project | Measured evidence | Remaining work |
|---|---|---|
| Ferry | **39 → 43** Node tests; loaded model/GTFS/worker/holiday/realtime modules **99.63/88.24/98.67 → 100.00/93.82/100.00%** line/branch/function. Reproduced invalid realtime timestamp throwing RangeError, null/malformed stop lists throwing TypeError, and boolean delay mislabelled as live. Invalid predictions fall back to scheduled status (or a valid delay); malformed alert records no longer suppress valid alerts. Freshness boundaries, ambiguity, date-less matching, arrival-only updates, and display formatting covered. Three Python stage/install contract tests passed. Added real loopback HTTP regression for malformed realtime feed with scheduled departures and legitimate alert preserved in Chromium/mobile WebKit; live feed acceptance compares the rendered count to date-verified parsed timetable, including legitimate zero-sailing holidays. | Browser regression, actual AT/mirror, CI/privacy and private deployment acceptance pending for this revision. App/PWA/service worker not included in the Node instrumentation. |
| RadTrader | Exact prior master `9fe5d8a`: CI 51646336820, isolated real Paper 51646336990, privacy 51646336943, Oracle and read-only production Playwright all passed. **558 Python** tests and 91% combined branch-inclusive coverage; 101 deploy tests, both browser engines. Local **98 JS**, **99.87/95.51/98.55%** loaded modules line/branch/function. Actual Paper login, dashboard, all three WhatIf sessions, fresh manual API status and no broker writes verified. | Browser JS source coverage, remaining Python branches, actual other broker workflows; no real securities orders or Live session in this review. |
| Wealth | Staged exact pinned Terser/zopfli release; **190/190** Node model/integration/offline tests; loaded source **84.45/89.24/84.04%** line/branch/function. **43/43** Akahu service tests. | Chart/DOM source instrumentation, other unmeasured browser paths and live account integration. |
| Oracle free-resource guards | **20/20**; 237/330 lines (71.82%), 93/140 branches (66.43%), 70.21% combined, unchanged. | Remaining apply-only failure/waiter paths; no actual provisioning or OCI mutation. |
| Shared audit/report and privacy | **70/70** audit/report tests; 978/1102 lines (88.75%), 353/442 branches (79.86%), 86.20% combined. **7/7** publication audit tests. | Remaining archive/CLI and shared CI branches. |
| VPN | **114/114** control tests; 1433/1561 statements (91.80%), 464/634 branches (73.19%), 86.42% combined. | Native device, kernel and external gateway/restore, UI source and deploy coverage. No actual gateway change. |
| Insider | No new Java runtime coverage measurement: cloud has JRE but no compiler/Maven. Last verified CI 51148154812: 349/639 lines (54.62%), 211/542 branches (38.93%), 34/64 methods (53.13%). | Next focus isolated feed/duplicate/failure handling, new measured JaCoCo in full JDK/Maven CI. |
| Portfolio | Last verified browser/static evidence in Dec 24 review; today's cloud lacks an installed Playwright browser executable, so no new browser pass claimed. | Repeat both engines and actual protected publication, measure interactions. |
| Airport SaaS | No independent executable implementation. | Coverage not applicable. |

Reproduce the Ferry Node measurement: `node --experimental-test-coverage --test-coverage-include='tools/ferry-dashboard/site/*.mjs' --test tools/ferry-dashboard/*.test.mjs`. Python metrics use the exact commands from the Dec 24 review. All fixtures in the new tests are artificial; no personal data or paid resource creation. The overall target is still incomplete: 100% on loaded Ferry modules is not 100% across the project.

Ferry review acceptance: commit `5476b17`, CI 51650510117 (Chromium/mobile WebKit fixture and real AT mirror), private frontend deployment and privacy 51650510098 all passed.

## 2026-12-26 review

Source baseline `74699ff` (ESCT fiscal-year regression). Separate local Linux measurements used exact repository source blobs and fictional fixtures. Prior CI measurements are identified below; a passing test count is not coverage of uninstrumented source or proof of physical-device performance.

| Project | Evidence and coverage | Next coverage gap |
|---|---|---|
| Wealth calculator | New independent IRD rate/ACC/ESCT/PIR audit: 3,684 scalar checks; reproduced the employer contribution tax changing in January instead of April, corrected the preceding April–March income basis and added 16 route/salary scenarios (768 monthly comparisons). Local 196/196 model, plan, expense and integration tests passed. Loaded 12 modules: 80.10/89.60/83.77% lines/branches/functions; the denominator now includes plan persistence, unlike the earlier reported slice. Model 100/94.63/100%, expense model 98.92/90.69/97.30%, plan 26.13/96.88/69.57%. CI 51838871208: 204 distinct Node unit/integration/offline tests, 60 Python tests, 48 Chromium and 48 WebKit browser cases passed; privacy 51838871170 and exact tested Oracle release job 160266000549 succeeded. | Plan online/offline conflict and persistence boundaries; chart interaction source coverage (12.21% lines in Node); uninstrumented UI and private service workflows. |
| Ferry | 44/44 local tests, GTFS/model/worker/holiday/realtime 100/93.90/100% (line/branch/function), up from 100/93.82/100%. CI 51817161742: 44 JS, 12 Python, both browser engines, private feed and backend logging acceptance passed. | GTFS branch 85.86%; worker branch 92%; app and PWA are not included in the source coverage measurement. |
| RadTrader | CI 51831164128: 102 JS tests, loaded model/input source 100/95.96/98.58%; 558 Python tests, 7,768/8,306 lines (93.52%), 3,019/3,502 branches (86.21%), branch-inclusive combined gate 91%; selected core 271/271 lines, 98/98 branches; 101 deploy tests. Chromium/WebKit, isolated Paper 51831164112 (no broker writes) and private production acceptance passed. | Source instrumentation for browser UI; physical iPhone and other broker-reported workflows not verified; no Live orders. |
| Insider | Latest JaCoCo CI 51824270428: 7 classes, 395/684 lines (57.75%), 227/568 branches (39.96%), 45/75 methods (60.00%), 2,208/3,938 bytecode instructions (56.07%, not statements). Improved failure signaling, privacy and isolated failure/formatter/Form 4 contracts; no live notification repeated. | Next natural scheduled run; feed lookup/error branches, safe private logs; no actual delivery claimed for new code. |
| VPN | Reused Dec 24 local 114 tests, 1,433/1,561 lines (91.80%), 464/634 branches (73.19%), combined 86.42%, and existing CI 51779313209 signed inventory. Not remeasured today. | Native device/physical tunnel and uninstrumented deployment/control UI. |
| Oracle free resource guards | Prior 20 tests, 237/330 lines (71.82%), 93/140 branches (66.43%), combined 70.21%; same verified scope, not remeasured today. | Apply-only failure/waiter paths; do not provision resources as a test. |
| Shared audit and privacy | Prior 70 tests, 978/1,102 lines (88.75%), 353/442 branches (79.86%), combined 86.20%; current publication gate passed. | CLI and archive failure branches, shared workflow instrumentation. |
| Portfolio | Existing exact project release CI 50892914032 static/dual-browser and deployment passed; not remeasured today. | Source interaction and accessibility instrumentation. |
| Airport SaaS | Documentation only; no independent executable scope. | No coverage percentage applicable. |

Reproduce the updated local Wealth coverage (from repository root):
```sh
node --experimental-test-coverage --test-coverage-include='tools/wealth-calculator/site/*.mjs' --test tools/wealth-calculator/{calculator,plan,expense-model,sensitivity.unit,financial.integration,p2.integration,sensitivity.integration}.test.mjs
```
The full private release gate also executes the staged offline worker and both browser engines. For Ferry, use the preceding day's command. The overall 100% target remains incomplete; report coverage only for measured modules, and preserve every current regression and production gate.


## 2026-12-27 review

Source baseline `cdc0e19`. The exact 42 local JS source/test blobs and the Ferry HTML fixture matched repository master before measurement. This test-only coverage candidate is isolated on a branch while a RadTrader release awaits authorization and full acceptance. All added fixtures are synthetic. No production deploy has been performed for this test-only candidate.

| Project | Current evidence and coverage | Remaining work |
|---|---|---|
| Ferry | 48 → **51** Node cases; loaded source lines/branches/functions **100/93.78/97.87% → 100/94.49/97.87%**. Diagnostics branches 92.86 → **98.18%**: read failure degrades to bounded memory and warns once, hidden pages avoid storage work, absent document and malformed counters/UTC days handled. First local attempt lacked the HTML file and failed one case; exact fixture restored, all 51 passed. | Full project browser/CI gate pending on candidate; browser app and service-worker source not instrumented. Prior deployed CI 51961875453 passed. |
| Wealth calculator | **212/212** local non-browser JS tests passed on exact source/test files. Loaded 13 modules 81.21/90.20/84.08%; core model 100/94.42/100%, tax 100/98.73/100%, expense model 99.16/91.04/97.50%. Plan source lines only 26.46%; chart interaction 12.21%. Different test/module denominator from prior review; not a whole-site score. CI 51969676216 additionally passed deployed JS/Python (71) and Chromium/WebKit. | Plan online/offline integration and browser instrumentation, real-device and private transaction acceptance. |
| Insider | CI 51985229979 verified amended complete SEC submission/ownership XML parsing and malformed browse-entry diagnostics. JaCoCo seven classes: 428/681 lines (62.85%), 253/576 branches (43.92%), 52/76 methods (68.42%), 2400/3949 instructions (60.77%). This improves the previous 57.75/39.96/60.00% line/branch/method slice. | Next natural run, error and recovery branches; no actual notification replay. |
| RadTrader | Production source slice remains last full measured CI 51831164128 (102 JS and 558 Python; prior 91% combined Python). Real isolated Paper 51991256048 passed three WhatIf sessions and zero broker writes on unchanged Rad source. Separate same-ID edit candidate not yet accepted or published at this review. | Full candidate regression, exact Paper and protected production gates. No live orders or write tests. |
| VPN | CI 51994759948: **114/114** Python, 1561 statements / 128 missed (91.80% statements), combined rounded 86%; 54 mobile browser cases, desktop and isolated gateway acceptance passed. Proxy 502/503 and non-JSON 401/cleared credentials-display regressions added. Privacy CI 51994759907 passed. Deploy skipped; existing publication may alter public ingress and was not run. | Safe private publication and physical native-client acceptance; branch/function instrumentation not newly measured. |
| Shared audit/privacy | CI 51994759907 audit-tests **71/71**, privacy passed. Prior 86.20% combined measured scope not remeasured. | CLI/archives plus additional source coverage. |
| Oracle free-resource guards | Prior 20/20 and combined 70.21% remain last verified measurement, no new provisioning. | Remaining apply-only and waiter failure paths. |
| Portfolio | CI 51962817594 verified template and protected production stage, deployed successfully. | Real device/interaction coverage not newly measured. |
| Airport SaaS | Documentation only, no standalone executable scope. | No applicable numerical coverage. |

The 100% overall goal is not achieved. New tests have no runtime behavior changes; keep the full branch and browser gates before merging. Do not manufacture missing browser/source coverage or count a successful pipeline as complete coverage.

Integration follow-up: the separately authorized RadTrader same-ID edit release `b50683f` then passed full CI 52000477217 (569 Python, 102 JS, combined Python coverage 91%, core 100%, both browsers), isolated Paper 52000477327 (three WhatIf previews and no broker order writes), privacy 52000477296, protected deploy and production read-only acceptance. The previous independent candidate measurements and order-write limitations remain as stated. This integration changes only these coverage notes and Ferry diagnostic tests.

## 2026-12-28 review

Baseline `1cd9eaa`. Exact source and tests were extracted from the baseline commit; the 17 Ferry files used for the independent measurement also matched their repository blob IDs. The candidate adds four synthetic GTFS contract tests, not production code or infrastructure.

| Project | Evidence and measured scope | Remaining gap |
|---|---|---|
| Ferry | 51 → **55/55** Node tests; six loaded source modules line/branch/function **100/94.49/97.87 → 100/97.42/97.87%**. GTFS branches 85.86 → **97.64%**. Deflate-raw archives, BOM/CRLF/final line, bus exclusion, calendar exceptions without calendar/metadata, malformed ZIP and invalid or incomplete routes now explicitly exercised. Python 12/12 passed. | Browser app and service-worker instrumentation; exact full CI (including both browser engines and live public mirror) pending at the local review. |
| Wealth calculator | **216/216** local Node model, plan, diagnostics, financial and expense tests on exact current baseline. Same 13 loaded modules: 81.75/90.44/84.55% line/branch/function; expense model 100/92.10/100, tax 100/98.73/100, model 100/94.42/100, plan 26.46/96.88/69.57. Most recent private release CI 52089818945 passed 80 Python and 49 cases in each browser engine, plus staged JS and privacy checks. | Browser source measurement, plan synchronization functions and chart interaction (12.21% lines), real device verification. |
| RadTrader | Last full release CI 52000477217 passed 569 Python, 102 JS, core 100% and branch-inclusive Python 91%, both browsers and read-only production acceptance. No new coverage instrumentation today. | Source coverage of mobile UI, physical device, complete broker workflow without actual orders; isolated Paper acceptance is not production session acceptance. |
| Insider | Latest format/contract CI 51985229979: seven classes, 428/681 lines (62.85%), 253/576 branches (43.92%), 52/76 methods (68.42%), 2400/3949 instructions (60.77%). Natural run 52145172389 returned partial coverage exit 3; build/test passed but scheduled acceptance was not complete. | Failure/recovery branches and private diagnostics. Do not replay a real notification to measure coverage. |
| VPN | Latest CI 51994759948: 114 Python, 54 browser cases; combined rounded 86%; last detailed control slice 1433/1561 lines and 464/634 branches. Deployment skipped; not newly instrumented. | Physical native client, safe deployment without altering public ingress, remaining branch/function coverage. |
| Portfolio | Prior CI 51962817594 test/deploy success, not newly instrumented. | Browser source, interaction and physical device coverage. |
| Oracle free-resource guards | Last verified 20 tests, 237/330 lines and 93/140 branches, combined 70.21%; no new provisioning or coverage measurement. | Failure and waiter branches with isolated mocks, no actual resource creation. |
| Shared audit/privacy | **71/71** local tests on exact baseline. Initial partial archive omitted repository fixtures and caused seven environment failures; complete exact archive restored and all passed. Latest privacy CI 52096671605 passed. Historical instrumented slice 86.20% combined, not remeasured today. | CLI/archive/automation failure branches and coverage instrumentation. |
| Airport SaaS | Documentation only. | No standalone executable scope. |

Reproduce: `node --experimental-test-coverage --test-coverage-include='tools/ferry-dashboard/site/*.mjs' --test tools/ferry-dashboard/*.test.mjs` and the Wealth command in the previous review plus `tools/wealth-calculator/diagnostics.test.mjs`. Global 100% is not achieved; browser/workflow acceptance is distinct from source instrumentation. All new scenarios use fictional inputs; no production account data, paid resources or order execution.

## 2026-12-29 review

Exact master baseline `a866c6c`. Seven additional component contracts in the existing Wealth plan test file exercise verified cache reuse and corruption, offline zero-valued edits and conflict choices, HTTP/auth/invalid response recovery, service-worker message transport and activation/fallback, blank-plan protection and same-device storage events. These use only fictional local storage, mocked transport and real MessageChannel; no production plan or external requests.

| Project | Evidence and measured scope | Remaining gap |
|---|---|---|
| Wealth calculator | 216 → **223/223** Node tests, 80/80 Python tests. The same 13 loaded modules line/branch/function **81.75/90.44/84.55 → 87.33/90.07/84.82%**. Plan module lines **26.46 → 100%**, branches 96.88 → 88.16%, functions 69.57 → 80.00%; new executed paths expose additional branch denominators. Existing SQLite/browser acceptance retained. | Worker timeouts and remaining branch/function cases; chart interaction and browser entry code not fully measured. Full staged CI/dual browser gates not run locally. |
| Ferry | Independently reran 55/55 Node tests; six loaded modules remain 100/97.42/97.87%; last CI 52158268494 passed both browsers and privacy; test-only deployment skipped. | Browser/worker source metrics and physical device. |
| RadTrader | Latest full release CI 52218950599 passed verification and protected deployment/production read-only acceptance; isolated Paper 52360539637 passed. No fresh instrumented coverage measurement; no live orders. | UI source coverage and physical mobile; historical 91% Python combined remains separate. |
| Insider | Last verified JaCoCo 62.85/43.92/68.42% line/branch/method from 51985229979. CI 52168873325 passed; manual daily 52315009398 exit 3 reflects incomplete feed coverage after sending, not a test failure to replay. | Feed failure paths and real complete scheduled acceptance. |
| VPN | 51994759948 test success, prior rounded 86% combined; deployment skipped. | Private physical client and unmeasured branches. |
| Portfolio | 51962817594 template checks and production publish passed. | Browser source coverage not measured today. |
| Oracle guards / shared audit | Prior guard measurement 70.21% combined; prior shared 71/71 tests. Local privacy snapshot verified separately. | Remaining guard paths and fresh branch measurement. No provisioning. |

Reproduce the prior Wealth Node command including diagnostics. 100% of lines in plan.mjs is not 100% of branches/functions or overall project coverage. No production source changes.

## 2026-12-30 review

Exact master tree `3c0783a` reproduced before editing. This test-only change repairs a misplaced economics test that was defined after the unittest entry point and never discovered. It also adds five independent tests for invalid numeric inputs, nonfinite fractions, zero incremental benefit, break-even/annual cost arithmetic and empty or malformed scenario data. No production code, data, infrastructure, credentials or external delivery changed.

| Project | Evidence and measured scope | Remaining gap |
|---|---|---|
| Shared audit/report | **71 → 77/77** discovered tests, including economics **5 → 11/11**. Python interpreter line-event tracing of `audit/economics.py` (unique positive executable line numbers from recursive `dis.findlinestarts` vs. actual line events) **39/43 → 43/43 (90.70% → 100%)**. The previously uncollected scenario-label test now executes the four missing lines. Forty-eight invalid numeric cases and five additional invalid fractions fail closed; fixtures remain fictional. Coverage.py is unavailable in this environment; branch/function and whole-audit percentages are not newly measured. | Remaining archive and report failure paths and standard branch/function instrumentation. |
| Wealth calculator | Independently reran **223/223** Node and **80/80** Python tests on current source; loaded 13 modules **87.33/90.07/84.82%** lines/branches/functions. Plan **100/88.16/80%**. Exact preceding CI 52367821894, publish and privacy 52367821940 succeeded. | Chart interaction (12.21% lines), remaining plan and browser instrumentation. |
| Ferry | **55/55** Node tests; loaded six modules **100/97.42/97.87%**. Prior full CI 52158268494 succeeded; no deploy needed by this change. | Browser and service worker source instrumentation. |
| RadTrader | Independently reran existing JS coverage gate: **102/102**, loaded model and gateway-input **100/95.96/98.58%**. Existing release CI 52218950599 and isolated Paper 52578644313 succeeded, all three WhatIf sessions with no broker writes. No new live session or real orders. | Python coverage and browser source measurement; last combined Python 91% is historical. |
| Insider | CI 52168873325 passed; prior measured JaCoCo 62.85/43.92/68.42% line/branch/method. Latest natural daily run 52591553204 (preceded by 52391113747) built successfully but returned partial-coverage exit 3 after sending; not replayed. | Isolated external-failure tests and complete natural scheduled acceptance. |
| VPN | Last CI 51994759948 passed (114 Python, 54 browser cases); deployment skipped. Historical combined 86%, not newly measured. | Native device, private deployment and remaining branches. |
| Portfolio | Last CI 51962817594 deployed; current protected-asset restoration additionally checked with synthetic inputs in hourly review, but no new browser acceptance (local Chromium binary absent). | UI source and real-device coverage. |
| Oracle guards | Last measured 70.21% combined; no new provisioning or measurement. | Remaining mocked waiter/error paths. |
| Airport SaaS | Documentation-only area; no standalone executable scope. | No applicable coverage metric. |

Reproduce the shared audit tests: `python -m unittest discover -s tests -v`. Existing Wealth, Ferry and RadTrader coverage commands remain unchanged (RadTrader: `npm run test:coverage` in its directory). Test-only publication privacy/audit CI must pass; no application deployment is required. The 100% whole-repository target remains unmet.

## 2026-12-31 review

Exact master baseline `0c7424e`. Five new independent source-archive tests use temporary fictional exports only. They exercise missing input and invalid shard sizes, output/input overlap, nested and duplicate members, empty exports, malformed manifests, mismatched member sets, restoration into backup inputs and symlink escape, and both CLI operations with aggregate-only output. No production or infrastructure code changed.

| Project | Evidence and measured scope | Remaining gap |
|---|---|---|
| Shared audit/privacy | Source archive **5 → 10/10**, shared audit **77 → 82/82** local tests. Interpreter line-event tracing on `audit/source_archive.py`: **142/169 → 166/169 (84.02% → 98.22%)** executable lines, including module initialization. Not standard branch/function coverage; remaining member-size mismatch, concurrent destination collision and CLI entry wrapper. | Standard branch/function instrumentation; controlled failure injection for filesystem races. |
| Wealth calculator | Existing 223 JS/80 Python, loaded 13 modules 87.33/90.07/84.82%; CI 52367821894 and deployment succeeded. Not re-instrumented today. | Chart interaction, browser source and private-device acceptance. |
| Ferry | Existing 55 JS; 100/97.42/97.87% measured slice, CI 52158268494 passed. | Browser/worker instrumentation. |
| RadTrader | Existing full release CI 52218950599 and isolated Paper 52793941037 passed (three WhatIf previews; no broker writes). Historical JS 100/95.96/98.58%, Python combined 91%; not newly instrumented. | Separate reconnect candidates awaiting approval, physical device and UI. |
| Insider | Existing Java CI 52168873325 passed. Natural run 52815069729 built successfully and returned exit 3 after notification; incomplete source coverage, not a safe job to replay. Previous JaCoCo 62.85/43.92/68.42% lines/branches/methods. | Isolated error recovery and complete natural acceptance. |
| VPN / Portfolio | Existing CI 51994759948 (VPN deployment skipped) and Portfolio 51962817594 (published) passed; no fresh instrumentation. | Native/device and browser source coverage. |
| Oracle guards | Historical 70.21% combined. SDK unavailable locally; no resource creation or new deployment. | Mocked waiter/failure paths. |
| Airport SaaS | Documentation only. | No executable coverage metric. |

Reproduce `python -m unittest discover -s tests -v`. Coverage.py was unavailable locally, so the reported source-archive line-event numerator is measured directly from recursive `dis.findlinestarts` and actual Python trace events, not equivalent to whole-project standard coverage. The overall 100% target remains unmet.

## 2027-01-01 review

Exact master baseline `b1402f6`. Five new source-archive tests use tiny fictional exports and controlled interleavings. Two exposed a real data-integrity race: after the existence check, a concurrent writer could create the destination and the original replace operation would silently overwrite it in either build or restore. Publication now uses atomic no-clobber links from verified staging, publishes the manifest last, and rolls back only links still referring to this operation's staged files when a later write fails. An unsupported filesystem fails rather than falling back to replacement. No actual private archive, application deployment, or cloud resource was touched.

| Project | Evidence and measured scope | Remaining gap |
|---|---|---|
| Audit / source archive | **82 → 87/87** root tests, source archive **10 → 15/15**. Standard pinned Coverage.py 7.10.7, with branches: source archive statements **162/165 (98.18%) → 176/176 (100%)**, branches **71/74 (95.95%) → 72/72 (100%)**; combined **97.49% → 100%**. All audit modules: statements 1002/1102 → 1016/1113, branches 365/442 → 366/440, combined 88.54% → 88.99%. Different denominators reflect the reviewed code change. Concurrent collision, partial-write rollback, independently replaced/removed destination, truncated member and actual module entry point covered. | Remaining history, compact, report and other branches; standard Python function coverage is not measured. Cross-filesystem restoration and abrupt process termination are not an atomic multi-file transaction. |
| Wealth | Fresh exact staged build (pinned minifier and packer), **231/231** Node including eight staged offline tests, **80/80** Python. Loaded 13 modules 87.33/90.07/84.82% line/branch/function, unchanged; initial unstaged offline run failed due to missing release.json and passed after staging. Latest CI 52367821894 and deploy succeeded. | Chart interaction source (12.21% lines), full UI instrumentation and real private device. |
| Ferry | Fresh **56/56** Node, **12/12** Python; loaded six modules 100/97.54/97.96% lines/branches/functions. Official holiday timetable regression passed after the independent correction. Exact preceding CI 52937068786 including real public feed, both browsers, privacy and deploy passed. | App/worker instrumentation, device-level acceptance. |
| RadTrader | Fresh **102/102** JS, loaded modules 100/95.96/98.58%. Prior full CI 52218950599 and protected production acceptance passed; isolated Paper 53010720203 fresh login, three WhatIf sessions and zero writes confirmed. | Historical Python 91% combined, mobile source and device; no live broker writes or gateway changes. |
| Insider | Current exact formatter/parser CI 52846427186 passed. JaCoCo seven classes: 447/686 lines (65.16%), 294/598 branches (49.16%), 53/76 methods (69.74%), 2597/4011 instructions (64.75%). Previous natural daily run 52815069729 exited 3 after sending with incomplete source coverage; not replayed. | Isolated feed failures and complete natural workflow acceptance. |
| VPN / Portfolio | Existing VPN CI 51994759948 and Portfolio 51962817594 passed; VPN deploy skipped, Portfolio published. | Unmeasured UI/native workflows; not newly instrumented. |
| Oracle guards | Existing measured combined 70.21%; no real resource creation. | Isolated apply/waiter failures and fresh branch measurement. |
| Airport SaaS | Documentation only. | No executable coverage metric. |

Reproduce: `python -m coverage run --branch --source=audit -m unittest discover -s tests -v`, then `python -m coverage report -m` (coverage==7.10.7). The overall 100% target remains unmet. Root privacy/audit gate is required before this change is considered accepted; no App deployment is triggered by these paths.

## 2027-01-02 review

Exact master baseline `7722943`. Five additional Oracle guard tests exercise mocked SDK responses, not real OCI operations. A regression exposed that an unexpected paid or missing shape in the MySQL creation response was accepted and queued for readiness verification. The shared inventory/create response check now requires the explicit free shape before reporting or scheduling verification; it does not retry, delete, or perform compensating cloud operations. All cloud clients, credentials and creation calls in the new tests are synthetic.

| Project | Evidence and measured scope | Remaining gap |
|---|---|---|
| Oracle free-resource guards | Pinned OCI SDK 2.193.0 and Coverage.py 7.10.7 locally: **20 → 25/25** tests, statements **237/330 (71.82%) → 257/330 (77.88%)**, branches **93/140 (66.43%) → 105/140 (75.00%)**, combined **70.21% → 77.02%**. MySQL returned-shape regression (verified failure before fix), free capacity/catalogue/config refusals, HeatWave confirmed absence vs lagging attachment, blocked source ingress, service-error redaction and truncation. | Remaining creation/waiter/error branches and function coverage. Provider response validation cannot reverse an external resource creation; no cloud call, credential read, or provisioning was made. |
| Audit / privacy | Latest CI 53024912825 passed 87 root tests; archive 100% statements/branches and all audit modules 88.99% combined in yesterday's measured slice. Eight existing local publication-audit checks passed and the tracked snapshot had no findings. | Whole-repository and function coverage remain unmeasured. |
| Wealth | Prior 231 JS/80 Python, loaded modules 87.33/90.07/84.82% lines/branches/functions; CI 52367821894 passed. | Chart interaction/full UI/native-device coverage; not re-instrumented today. |
| Ferry | Prior 56 JS/12 Python, loaded modules 100/97.54/97.96%; CI 52937068786 passed. | Full UI/service-worker source coverage; not re-instrumented today. |
| RadTrader | Prior 102 JS, loaded modules 100/95.96/98.58%; Python combined 91%; current natural scope check 53173563825 and separate Paper 53182961292 succeeded. | Live securities orders never executed by tests; separate broker/physical-device scenarios remain. |
| Insider | CI 52846427186 JaCoCo 447/686 lines, 294/598 branches, 53/76 methods, 2597/4011 instructions. Natural run 53184229101 built successfully then exited 3 (partial data coverage after notification); no automatic replay. | Isolated feed recovery, new Java metrics and complete natural workflow acceptance. |
| VPN / Portfolio | Prior VPN CI 51994759948 (deploy skipped) and Portfolio 51962817594 passed. | Native/device/browser source coverage; not re-instrumented today. |
| Airport SaaS | Documentation only. | No executable coverage metric. |

Reproduce with `python -m coverage run --branch --source=tools/oracle-free-resources -m unittest discover -s tools/oracle-free-resources/tests -v` and `python -m coverage report --omit='*/tests/*'`. The overall 100% target remains unmet. The guard and publication/privacy CI must pass on this revision; the existing inventory workflow only runs against actual cloud resources on an explicit read-only manual dispatch and is not triggered by this change.
