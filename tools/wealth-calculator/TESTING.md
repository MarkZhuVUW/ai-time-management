# Wealth calculator: product workflow & testing strategy

## Product information architecture
| Area | Job to be done | State and output |
|---|---|---|
| Asset comparison | Configure and compare headline net wealth | Global year/currency/real purchasing power; net wealth chart; compact route snapshots; parameters |
| Sensitivity analysis | Stress assumptions and explain tradeoffs | Automatic single-factor scenarios, joint matrix, A/B attribution; no extra inputs |
| Cash flow (actual) | Inspect actual bank spending | Selected calendar year, monthly spending and category/transaction drill-down, shared currency and purchasing power; online-only private Akahu feed |
| Annual assets | Audit where wealth sits | Selected route, global year, allocation, pensions, assets/liabilities, net-worth projection and a separate tax comparison, monthly CSV (no five-year or annual detail table) |
| Financial independence | Test stopping work | Route, work years, retirement years, spending; liquidity/shortfall |
| Parameters (within comparison) | Configure once | Native base currency, personal assumptions, automatic defaults, backup/import/reset |

## User journey
1. Open online or from offline release; load local settings and cached FX.
2. Set base currency and required personal parameters. Defaults and official tax schedules fill the rest.
3. Compare routes; change global year/currency/purchasing power. These display settings must not mutate financial inputs.
4. Inspect decision drivers and stress assumptions without altering saved inputs. Open the sensitivity tab on demand; cache full scenario trajectories for subsequent display changes.
5. Inspect annual assets, then evaluate retirement liquidity. The cash-flow tab opens actual expenses; the old #cash bookmark redirects there. The historical model cash flow remains a non-menu #model-cash diagnostic for financial regression checks. The legacy #sensitivity deep link retains sensitivity regression coverage without a navigation tab.
6. Export nominal CSV or versioned settings; reopen/reload offline with preserved state.

## Testing pyramid
| Level | Scope | Files | CI |
|---|---|---|---|
| L1 unit/model | Pure formulas, bounds, defaults, tax brackets, currency, contributions, sensitivity levels/patches/ties/cache | calculator.test.mjs (legacy mixed model suite), sensitivity.unit.test.mjs | First |
| L2 integration/contracts | Actual engine across routes, model/view agreement, stress baseline equivalence, FX/real display, immutable release integrity and size, service worker lifecycle | financial.integration.test.mjs, p2.integration.test.mjs, sensitivity.integration.test.mjs, offline.test.mjs; existing model integration cases in calculator.test.mjs retained | Second |
| L3 end-to-end | Real controls and visible results, mobile layout, settings persistence, navigation, offline server shutdown, release upgrade | browser.test.mjs, financial.browser.test.mjs, p2.browser.test.mjs | Last: desktop Chromium + mobile WebKit |

Prefer many inexpensive focused assertions; only cross-component risks need integration tests; exercise a small number of complete real user journeys in browser tests. Do not relocate existing tests merely to change counts, remove assertions or relax release limits. Use synthetic fixtures only. New features must include positive, edge and regression cases at the lowest appropriate layer.

## Coverage matrix
| Feature | L1 | L2 | L3 |
|---|---|---|---|
| A/B/C/D projections, housing, tax, pension | formulas and invariants | monthly ledger/annual balance, A/B bridge | change inputs and route comparison |
| Tax comparison | monthly tax aggregation and zero-year boundary | all routes reconcile investment tax | always-visible charts, no cumulative tax table, and touch scrubbing |
| Chart colours | stable category identity; signed heatmap ranks and ties | distinct cash, assets, routes and tax categories, 3:1 graphics contrast in both Fallout and Wuxia themes (legacy palette contrast retained) | theme controls, ring selection, route keys and line patterns, tax and cash swatches, 4.5:1 heatmap text contrast on every row in all themes |
| Global FX, real display, native currency | conversions/rounding | engine-to-view and CSV | switch currencies, cross-page sync, reload |
| Cash flow & annual charts | existing finance calculations | signed annual income/expense allocation reconciles monthly cash ledgers using independent fictional cases; zero year, tax, mortgage, asset-transfer, FX/CPI boundaries | non-menu model-cash diagnostic: two charts only, route/currency/year/CPI, invalid inputs, chart scrubbing, persistence, offline navigation |
| Sensitivity | bounded levels, immutable patches, ties, cache, matrix orientation | real-engine baseline and stressed matrix, converted display | navigate dedicated tab, inspect, change currency/year, refresh/history/offline, saved-input integrity |
| FI | retirement rules, calendar year/work-years conversion and input bounds | cash shortfall, pension lock, monthly taxable withdrawals | first parameter group, edit retirement year and monthly spending, observe SQLite automatic sync without manual save, verify rendered retirement date and shared display settings |
| Storage/import/export | validation and migrations | roundtrip contracts | invalid import, backup restore, personal defaults |
| Offline/release | routing and manifest logic | cache install/activate/failure, byte budget and privacy | physical origin shutdown, history, reopen, update |

## Commands (from repo root)
```sh
npm install --prefix tools/wealth-calculator --no-save --no-package-lock playwright@1.58.0 terser@5.44.1
python3 -m pip install zopfli==0.4.3  # build-only; use a virtualenv
python3 tools/wealth-calculator/scripts/stage.py dist/wealth-calculator
node --test tools/wealth-calculator/calculator.test.mjs tools/wealth-calculator/sensitivity.unit.test.mjs
node --test tools/wealth-calculator/financial.integration.test.mjs tools/wealth-calculator/p2.integration.test.mjs tools/wealth-calculator/sensitivity.integration.test.mjs tools/wealth-calculator/offline.test.mjs
WEALTH_BROWSER=chromium WEALTH_MOBILE=0 node --test --test-concurrency=1 tools/wealth-calculator/browser.test.mjs tools/wealth-calculator/financial.browser.test.mjs tools/wealth-calculator/p2.browser.test.mjs
WEALTH_BROWSER=webkit WEALTH_MOBILE=1 node --test --test-concurrency=1 tools/wealth-calculator/browser.test.mjs tools/wealth-calculator/financial.browser.test.mjs tools/wealth-calculator/p2.browser.test.mjs
```
Use Node 24 and Playwright 1.58 as pinned in CI. Real iOS device validation remains separate from emulated WebKit.

## Release workflow
Wealth-only changes or manual retry → refresh official tax tables when available → stage immutable assets → L1 → L2 → L3 → upload tested static assets → protected private Oracle deployment only after every required check passes. PRs validate but do not deploy. No private input or test fixture in release artifacts. No external chart dependencies. Keep the compressed worker below the existing byte budget.

The former overview page is retired; its old URL is a compatibility alias for asset comparison, including offline navigation. No navigation tab links to it.

Chart colour encodes identity, not amount: every route and financial category uses a stable hue in charts, cards, legends and inspection readouts. Income, expense and investment flows are separated by zero-axis position and named categories. Signed waterfalls use green/red by direction, and only sensitivity matrices use a magnitude ramp. Neutral plotting surfaces and theme-specific palettes maintain at least 3:1 graphical contrast, with direct labels, thicker solid selected lines, dashed alternatives and segment borders as redundant cues.

Theme regression: exactly two modes (Fallout dark and Wuxia); default Fallout, OS preference ignored, legacy light/system settings and backups migrate to Fallout without changing financial inputs.

Visualization regression: L1 tests signed waterfall running totals, tornado ranges including non-monotonic points and zero/single-point chart domains. L2 renders real-engine stress charts at year zero, checks all series and finite geometry. L3 checks stress lines, winner strips, tornado and waterfall, route sparklines, additional cash/asset charts and FI visuals; currency/year changes and offline history retain inputs. No new chart dependencies.

Joint stress includes stock/house and AU salary/job-gap matrices (C/D relative to A). FI additional work scenarios preserve retirement horizon; each is a full engine rerun. The annual ranking is derived from actual year-end net wealth, ties share rank.

NZ retirement uses only KiwiSaver; AU retirement uses AU Super. Tests reconcile net assets, transfer timing, ignored unknown legacy parameters, and the two retirement balances in the retained asset allocation and model columns. Existing canonical balances and contribution rates are preserved.

Signed percentage regression: a full-text keyboard permits entering a negative NZ property growth rate on mobile; incomplete/out-of-range drafts retain the last valid value. Model tests cover the supported bounds, backup roundtrip, compounded NZ house values and B/C/D sale proceeds, and independence of AU apartment growth. Browser tests exercise typing a minus sign, visible annual property values, validation, and persistence.

AU buy-and-hold regression: working AU paths do not liquidate the portfolio for living expenses or purchases; tax-only disposals cover investment taxes not funded by positive cash flow, including CGT on the disposal. Super pays dividend tax and the associated disposal CGT from the fund, not the household. An apartment is funded only from its earmarked NZ home sale cash; an unfunded purchase is not modeled as completed. Financial independence uses continuous basis through the first of 120 retirement months, covers net spending and taxes, and never sells inaccessible Super principal. A separate fixture verifies the automatic 48-month earliest-citizenship assumption and rebase month.

Retirement cash and pension regression: dividends are carved out of total investment return, spent before principal, and surplus is reinvested after tax. Model tests cover a zero-sale dividend-funded month, a taxable shortfall, age 60 retirement, working routes retain accumulation, taxable excess over the pension transfer cap, and age-based minimum payouts. The first Australian pension transfer cap uses the fiscal year in which the pension starts, including the July 2026 statutory change, with future CPI projections anchored to 2026/27 rather than the plan origin. Historical caps are covered from their 2017 introduction; this is a planning estimate, not a personal transfer balance account. Browser tests cover the age input and outside-tap dismissal with a transparent chart cursor; offline bundle tests still compare exact release bytes and enforce the same byte cap.

Fixed parameters now reject old resident-timing and bonus-ratio overrides; browser verifies absent controls and retained age input. Early retirement sells IBKR only when cash dividends are insufficient, and eligible Super may supply extra cash beyond mandatory pension minimums.

Super dividend override: model and browser regressions cover blank inheritance, explicit zero, independent taxation, pension-phase exemption, validation and saved settings.

Annual assets retain four charts including net/liquid wealth; standalone pension balance, debt/shortfall and home/mortgage/gap charts are intentionally removed. Browser assertions verify the exact remaining charts and retained pension allocations, including offline navigation.

FI chart displays IBKR tax and combined Super investment tax separately; browser points reconcile to the monthly ledger before and after age-60 pension commencement.

FI removes annual housing/living expense and delayed-resignation comparison charts; their unused UI scenario simulations are no longer run. Browser expects the exact two remaining FI analytics charts.

Financial-independence checkpoint table is removed; the remaining plots retain the data and cross-page currency behavior.

The FI four-route net-wealth chart uses four continuous retirement simulations with common work and retirement duration, expenses and currency. Browser compares every plotted year with the model and checks chart placement and pointer/keyboard data.

Liquid wealth includes unlocked AU Super from age 60 with retirement or age 65 unconditionally; unit tests reconcile locked/unlocked snapshots and net wealth, and browser verifies the updated FI liquid series and property allocation after removal of standalone charts.

FI parameters now share the top FX-and-display panel; browser asserts all four inputs are in the panel and above the retirement charts.

The monthly income/sales/tax chart was explicitly removed. Actual accumulation dividend tax, realised gains, June Division 296 charges, retirement spending and withdrawal ledgers remain covered by model and integration tests; browser checks the first-month summary, the remaining asset/gap chart and chart absence.

## Independent synthetic financial integration suite
The fixture is fictional and unrelated to any owner settings, with adversarial and realistic profiles across A–D and each route's continuous FI trajectory. Validate monthly cash/debt/net-worth ledgers, liquid/illiquid balances, funding deficits, age 60/65 retirement access (including the NZ-source transfer restriction), tax and contribution cap boundaries, zero/negative/high returns, sale/move/job-gap order, transfers above NCC, FX/real display, invalid imports, 100-year horizon, and closed-form reference values. IRD confirms ordinary KiwiSaver access at 65 and no withdrawal tax; ATO requires NZ-source KiwiSaver transfers to remain preserved until 65. The engine assumes the input KiwiSaver balance is NZ sourced; accrued AU-host investment growth is Australian sourced. No actual personal values in tests.

See [MANUAL_AUDIT.md](MANUAL_AUDIT.md) for the 20 workflow judgments, seven exact hand-derived cases and visual findings. L3 independently verifies every rendered snapshot field and numeric chart series using the real form, including total and available assets, taxes, and contribution amounts. Synthetic captures can be generated locally; do not publish screenshots.


## Adjustable CPI and streamlined retirement display
- CPI is editable in the investment group; blank uses 2%, explicit zero or negative CPI is accepted. The selected rate drives purchasing power, NZ and AU living-cost escalation (AU maintains the existing 0.5-point working-stage premium), retirement budget and CPI-linked CGT / pension-cap estimates. Wage, rent, housing-price and holding-cost growth keep their existing independent assumptions.
- The optional decision/threshold module was explicitly removed. Retirement calculations and route charts remain.
- Existing chart event marks reuse the same touch/keyboard interface; cumulative investment-tax burden compares actual modeled taxes with pre-tax financial investment returns. No new scenario, retirement-account, or income parameters were added beyond CPI.
- L1 checks blank/zero/5% CPI and validation, L2 checks independent route outcomes and exact offline asset bytes, L3 drives real parameter editing, currency/real conversion, mobile layout and invalidation after edits. The build-only Terser version is pinned to preserve the 90 KB single-worker limit without modifying authored modules or weakening the offline byte-equality test.


### Independent P2 acceptance
The separate P2 suites supplement, not replace, the existing broad financial regression suite. Twenty-seven model integration tests independently calculate monthly balance equations across A–D and FI, 9 CPI cases (blank, negative, zero, fractional and high), CPI-adjusted living costs and purchasing power, four pension-cap and four CGT scenarios including the 48-month residency rebase, positive/negative/zero investment returns, tax quotient, late sale, >50 working years and initial funding gap. The browser suite applies independent fictional profiles through actual upload, year/currency controls, retirement panels, validates all route cards and new results (including retirement asset/gap values and ratios), and checks phone-width table geometry, nonoverlapping labels, grouped events and scrub/restore. The model-independent closed-form references and engine-to-UI mapping assertions play different roles and are both required.

AU route C/D asset charts explain the NCC pause at the applicable prior-year balance threshold (A$2.1m for 2026–27) or when the cap is exhausted; browser tests check the note is attached to the correct chart and does not appear for NZ-only routes.

FI tax charts use the same chart renderer and the full continuous monthly ledger, independently verify the cumulative amount at every year, and default to the specified work-plus-retirement horizon. Changing the shared comparison year updates the breakdown; real amounts discount each actual payment month. Only the two requested plots are shown, not the ratio disclosure.

Chart rendering uses a checked-in, license-bearing D3 subset (regenerate with `bash scripts/vendor-charts.sh` from the project directory); D3 supplies ticks, signed stacks, areas, ring paths and nearest-point/pointer math. Browser checks exercise real taps/clicks on the summary, sparkline, area and ring, moving touch, keyboard, crosshair dots, outside dismissal, exact values and viewport bounds, and the seven-series tax breakdown. All chart assets remain in the exact offline bundle; the 90 KB limit is unchanged.

## Monthly cash flow tab

The #cash view contains exactly two charts for the selected route and simulation year: annual household cash flow and the corresponding monthly average (annual values divided by 12, with no month selector). Each actual simulated month is converted and discounted individually when real display is selected. Both charts use compact proportionally scaled Sankey ribbons from sources to the pool to uses, direct node labels and tap/keyboard inspection, following the cash-flow convention used by PocketSmith and Actual Budget. Zero values have labels but no ribbon, and each side conserves the same total. Both charts show income, pure expenses, their pre-investment difference, and net investment (fresh IBKR/KiwiSaver/Super contributions less withdrawals); Super contributions split net concessional and NCC. Gross salary and employer contributions enter once. Investment withdrawals and newly unfunded expenses are not income; repayments of prior gaps are separate. Taxes include household income, IBKR and retirement contribution taxes, but not internal investment taxes on existing pension assets. Mortgage payments, asset transfers, prefunded house purchase costs and portfolio appreciation are not double-counted. Existing integrated monthly ledger tests retain independent signed cash oracles, while selected-year tests verify exact annual and monthly-average rendered figures, cash conservation, all routes and currencies, zero year, mixed withdrawals and funding gaps. Legacy month selections are ignored on import. Browser tests cover two charts, keyboard and touch inspection, theme contrast, year, route, currency, purchasing power, persistence and navigation.

Selected route regression: each A/B/C/D selection updates the solid line, dashed alternatives and keys across annual net-worth cards, long-term wealth, and cumulative investment tax; card deltas use the selected route's same-year net wealth. FI uses its own selected retirement route. Fixed A/B attribution and sensitivity comparisons retain their explicit analytical baselines.

### Actual expenses (Akahu, online-only)

- IBKR monthly goals cover the current starting year on all routes, December and earlier months, fiscal rates, future moves, mortgage costs, retirement, FX, complete empty months, partial records and unchanged year-end assets. The staged browsers use simulated deposits and withdrawals, other brokers and pension transfers through the real private-service code on loopback. Both verify the compact 320/390px rows, current gap, lazy history, parameter and route changes, currency, legacy target persistence, network failure and recovery. Reopen with the test origin shut down to verify the offline plan without private cash records.
- Named plumbing invoices use synthetic statement, merchant and payee fields, including combined plumbing and gas services/gasfitting business names, abbreviated bank labels, known JG Plumbing phrase inside processor/statement labels (not a generic substring match for all plumbing), negative transfer/loan/refund and unrelated merchant cases, and reclassification of an existing raw archive without a bank fetch. Check initial and archived classification, linked transfers, refunds, investment and mortgage precedence. Refresh the real local handler and verify the repair filter, rows, annual consumption and cash flow agree in both browsers.
- Recovery checks in `expense.browser.test.mjs` cover HTML proxy errors, access denial, invalid JSON and a missing endpoint. Retry retains the selected year, hides stale reports and restores the normal refresh action after success.
- Unit: `expense-model.test.mjs` verifies independently calculated net totals, refunded expenses, shared reference-rate currency conversion, nominal values without simulation inflation, missing exchange rates and unknown dates.
- Component/integration: `python3 -m unittest discover -s tools/wealth-calculator/akahu-service -p 'test_*.py'` verifies merged accounts, source permissions/data status, Auckland calendar boundaries, duplicate and transfer handling, pagination, failure, and a real local HTTP service with no-store and same-origin enforcement.
- E2E: `expense.browser.test.mjs` tests actual nav, category drill-down, changing calendar year/currency, failure handling, mobile layout, and no transaction persistence. Mock data is synthetic; actual Akahu API connectivity is a separate private deployment acceptance.
- Only versioned public static code is packaged. The bank report itself, tokens and account identifiers never enter the tested release artifact or service-worker cache.

- Cash-flow pie: synthetic salaries, rent, consumer refunds, IBKR/Moomoo/Tiger funding and broker withdrawals, known internal transfers, unmatched transfers, loans, taxes and mixed FX; browser tests verify year/selected-month reconciliation, interactive ring and no transaction persistence. Detail rows keep the original statement text (account-like digit runs masked) and only gain a category: broker transfers are 投资, internal transfers and refinance principal are retained only in the private report for reconciliation, excluded from spending details, percentages and income/expense totals; investment details do not enter the spending denominator; unlabelled large drawdowns exactly matching a unique mortgage payout, and duplicate-connected accounts, are deduplicated.

- Private cash-flow reconciliation covers cross-bank and Wise transfers, cross-currency evidence and calendar boundaries; ambiguous and unrelated equal amounts are not guessed. Own non-loan targets override derived mortgage labels; loan-like transfers without a verified loan destination or explicit statement repayment description stay unresolved. Duplicate connections are order-independent and preserve same-account repeated payments. Detail filters/sort never change the pie totals.

### Historical Akahu snapshot regression

Synthetic SQLite tests verify restart persistence, bounded current-month retrieval, cross-month/year transfer reconciliation, delayed-posting grace, unsynced accounts, account-set/credential isolation, explicit full refresh, failed-refresh atomicity and historical reads without upstream access. The private systemd state directory is outside static assets; the browser and CI never store production bank records.

### Compact cashflow and Financial Freedom layout

Known grocery merchant identities override clearly mistaken purchase labels, while refunds, account transfers, financing and ambiguous non-grocery services retain their treatment. Backend regression covers statement and enriched merchant evidence, and browser regressions verify a single existing Groceries detail/filter across synonymous categories with original statement text and conserved cash-flow totals. Browser regressions cover historical/current freshness, disclosure controls, responsive monthly chart and credit-card breakdown, keyboard interaction, filter/sort and shared Financial Freedom chart-card styling. Preserve accessible cash flow totals, route comparisons, and funding warnings.

Actual cashflow isolation regressions verify nominal native amounts, shared global FX/display currency across all three tabs (including page reload and cross-window updates), unchanged simulation assumptions and CPI and the private month-scoped loan ledger review without raw account identities.

Reconciliation regression: fictional revolving credit used as a transaction account, fixed repayment vs mirror, own savings round trips, mismatched bank drawdown label with contribution evidence, net settlement versus actual non-refinance payments, ATM/advance principal vs fee, masked-card payment mirrors, broker prefixes and merchant credit refunds. Month-scoped raw audit uses anonymous aliases on the private endpoint, not test fixtures with actual user data.

Income classification regression: exact private payer fingerprints, accommodation payouts, bond splitting, mislabelled recurring rental receipts, ambiguous periodic external credits, and income detail FX/filter/amount order are verified independently; mocked browser workflow tests income group sorting, item drill-down and preserved expense totals.

Wise funding regression: explicit Wise positive top-up labels are excluded from external income even before the funding debit syncs; a uniquely matched bank debit is reconciled as an internal transfer. Coverage includes unrelated external credits, provider boundaries, fees and paired/unpaired synchronization states with synthetic amounts.

Actual cashflow now mounts as an online-only, persistent in-document panel in both the annual and financial-freedom hosts. Browser regression asserts the same host document and report DOM node survive repeated tab switching, no additional Akahu reads occur, the original global currency control drives every amount, real-purchasing-power controls do not apply to bank records, and cross-window currency edits/history/reload remain coherent. Standalone legacy expense URL and retained prior-version assets are still tested.

## Unified Financial Freedom / private plan (2026-12-25)

The prior separately navigable working-only annual, retirement and auxiliary simulation views are superseded by the same annual composition UI with **continuous Financial Freedom** route projections. Legacy index/overview/retirement URLs resolve the one FI host; no extra tab or theme/startup modal remains. Browser tests retain the parameter import/export, restore, automatic assumptions, signed drafts, input/display currency lock, route and chart data, touch/keyboard, offline physical origin shutdown, app update and actual cashflow workflows, asserting four tabs and FI values instead of obsolete annual-vs-retirement navigation. Independent working-stage reference cases run at the corresponding point of the FI timeline, and the existing full model, sensitivity, and P2 integration suites remain mandatory even though obsolete tabs are no longer exposed. Actual cashflow browser tests retain month/year reconciliation, cross-window currency, same-document switching and no redundant Akahu reads.

- Unit: `plan.test.mjs` verifies calendar-year origin, nominal targets, signed/zero/unknown actuals, exact variance, shifted origin and invalid backup records.
- Component/contract: `test_plan_store.py` uses real temporary SQLite, verifies durable restart, concurrent revisions, idempotent retries, schema/size checks, private same-origin read/write, cache headers and stale conflict.
- Integration: `plan.browser.test.mjs` drives the staged production UI against the real Python HTTP handler and a temporary SQLite database, not a mock storage API. Tests first-device migration, road map input, currency and CPI display without changing stored values, another independent browser's server reload, foreground invalidation, stale-write conflict, explicit server restoration and offline pending draft reconnect. Deployment checks no-store and private route only, reads no real values into logs.
- Browser: existing tests run in Chromium and mobile WebKit with updated four-tab contracts; no startup animation, no duplicate page, actual origin shutdown for offline navigation. Legacy retirement URL is an exact index alias, both network and offline.
- Deployment: one existing service with SQLite (no extra OCI resources), bounded document and disk/memory checks, original owner-only private transport and rollback path unchanged. Local stage/193 Node model/integration/offline tests and 48 Python tests run. Worker-specific regression checks fixed same-origin no-store GET/PUT, challenge handling, invalid method/size, network failure, and no private data in service worker cache. HTTP tests cover missing/invalid challenge, null/missing Origin accepted only with verified same-origin Fetch Metadata and challenge, explicit other Origin denied, ordinary cross-site denial and revision conflicts. Desktop Chromium and the full mobile WebKit/production gates are verified separately.

Roadmap denomination regression: mixed legacy numeric NZD and tagged native currency values, zero/negative records, missing FX, original currency retained on base/global currency change, current-year target/record coverage and explicit previous-record date, SQLite schema and real mobile/desktop two-device persistence. Tab order is Goals (default), Financial Freedom, actual Cash Flow, Parameters; route controls remain synchronized and the roadmap is exclusively on Goals.

Conditional plan regression: a known matching revision returns only revision/unchanged from the indexed single-row revision read; the test prevents reading the full JSON. Mismatch fetches a complete document; malformed revision or cross-origin is rejected. The real browser/SQLite fixture verifies request counts on foreground and changed server versions; cache integrity hint and service worker same-origin/no-store enforcement remain covered.

Calendar rollover regression: staged UI with a temporary SQLite plan and an Auckland browser clock crosses midnight on 31 December without navigation, then repeats the foreground/resume and click-time checks with the same revision. Year, target gap and edit dialog agree, the existing roadmap nodes stay connected, and no plan write or extra full-document download occurs.

Division 296 regression: the statutory first year (2026/27) uses closing total Super balance only; later years use the higher of opening and closing. Both thresholds project the published base in their respective CPI increments, and the attributable percentage is rounded to two decimal percentage points. Relevant earnings remain the pooled investment model estimate, not fund-reported taxable earnings.

- Division 293: actual July–June earned income and eligible contributions, including assessable investment income, with fiscal reset and incremental liability; partial migration/retirement years do not annualise a few months of wages for this threshold. Tax is modeled as accrued from super, not an actual ATO assessment or payment date. Uneven/late investment income, employer-only comparison, and all route/cash-flow invariants remain covered.

- Australian employment tax relief: fiscal-year standard work deduction (2026/27 onwards) and non-refundable WATO (2027/28 onwards), actual accumulated labour income, partial migration year, no passive-income-only claims or post-retirement employment tax credit. The existing withholding model accrues the relief, not a personal ATO assessment.
  Sources: https://www.ato.gov.au/standarddeduction and https://www.ato.gov.au/about-ato/new-legislation/in-detail/individuals/working-australians-tax-offset; independent matrix includes 176 combinations of effective year, labour/passive split, marginal-rate thresholds and low-income Medicare phase-in.

- Device-local diagnostic counters: fixed categories only (no raw error strings, stack frames, financial values, URLs, account data, or network submission); UTC-day retention of 15 calendar dates, per-category count saturation, malformed records, inaccessible storage fallback, and foreground pruning. Synthetic browser events verify error/resource/rejection capture and persistence across reload in both engines. Existing failure paths are categorized separately; no additional API request is made to collect diagnostics. Existing private backend logs are unchanged.

- Named external trade invoices in Westpac bill-payment descriptions: on unambiguous outgoing PAYMENT records, recognize a business payee before the generic channel label, preserve the original statement text, classify previously unclassified trades as home repair consumption (not fixed housing bills), and keep explicit linked-account transfers, generic descriptions, ambiguous personal labels, broker and loan classifications excluded. Tests use fictional merchants and amounts; the actual user record is verified only through the owner-authorized private comparison.

- Cash-flow detail taxonomy: explicitly consolidate synonymous and closely related categories from the public Akahu NZFCC expense list (https://nzfcc.org/explore/, 2026.12.18), including the exact compound supermarket and dining labels. Search accepts original statement and category as well as canonical display names; filters and group totals share one map. Verify native expense amounts, distinct unclassified, tax, mortgage, investment and excluded transactions are unchanged, including existing cached report payloads. Do not use a broad source group to invent a purchase category. Browser regression exercises the actual category selector and canonical group/statement drill-down using fictional transactions, not bank data.
